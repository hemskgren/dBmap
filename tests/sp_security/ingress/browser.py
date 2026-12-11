"""Mount actual Web shells and relay browser API requests to disposable Hubs."""

import os
import shutil
import ssl
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
CONTEXT = ssl.create_default_context(cafile=os.environ["SP_BROWSER_CA"])
ARTIFACT = os.environ["SP_BROWSER_ASSET"]

ACTION = """
async function until(selector, predicate) {
  for (let i = 0; i < 200; i++) {
    const el = [...document.querySelectorAll(selector)].find(predicate);
    if (el) return el;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw Error('missing ' + selector);
}
(async () => {
  AUTH
  (await until(BUTTON, el => !el.hidden)).click();
  (await until('#tab-security button', el => el.textContent === 'Credentials')).click();
  (await until('#tab-security button', el => el.textContent === 'View credential')).click();
  await until('#tab-security h3', el => el.textContent === 'Credential details');
  document.body.dataset.spSecurityLive = 'passed';
})();
"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, origin, **kwargs):
        self.origin = origin
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path.startswith("/api/v1/"):
            self._relay()
        else:
            super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/v1/"):
            self._relay()
        else:
            self.send_error(404)

    def _relay(self):
        headers = {
            key: self.headers[key] for key in ("Authorization", "Content-Type") if key in self.headers
        }
        length = int(self.headers.get("Content-Length", "0"))
        data = self.rfile.read(length) if length else None
        request = Request(self.origin + self.path, headers=headers, data=data, method=self.command)
        try:
            response = urlopen(request, context=CONTEXT, timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            body = response.read()
            self.send_response(response.code)
            self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *_args):
        pass


def verify(kind, origin):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    assert chrome, "Chrome or Chromium is required"
    shell = ROOT / ("web" if kind == "local" else "regional/web")
    if kind == "local":
        button = "'#tab-button-security'"
        auth = '''
        document.getElementById('access-token').value = 'fixture-administrator-credential-only';
        document.getElementById('login-form').requestSubmit();
        '''
    else:
        button = "'#security-tab-button'"
        auth = '''
        const form = document.getElementById('login');
        form.elements.username.value = 'fixture-admin';
        form.elements.password.value = 'fixture-admin-password';
        form.requestSubmit();
        '''
    with TemporaryDirectory(prefix="sp-browser-") as directory:
        content = Path(directory)
        html = (shell / "index.html").read_text()
        script = ACTION.replace("AUTH", auth).replace("BUTTON", button)
        (content / "index.html").write_text(html.replace("</body>", f"<script>{script}</script></body>"))
        shutil.copyfile(ARTIFACT, content / "sp-security.js")
        if kind == "local":
            (content / "display-config.js").write_text("")
            shutil.copyfile(shell / "display-time.js", content / "display-time.js")
            shutil.copyfile(
                ROOT / "packages/sp-device-monitor/web/counter-stats.js",
                content / "sp-device-counter-stats.js",
            )
            shutil.copyfile(
                ROOT / "packages/sp-observation-web/src/admission.js",
                content / "sp-observation-admission.js",
            )
            shutil.copyfile(
                shell / "device-observation-statistics.js",
                content / "device-observation-statistics.js",
            )
            (content / "observation-lifecycle.js").write_bytes(
                (ROOT / "packages/sp-observation-web/src/lifecycle.js").read_bytes()
                + (ROOT / "packages/sp-observation-web/src/tab.js").read_bytes()
                + (shell / "observation-lifecycle.js").read_bytes()
            )
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=content, origin=origin)) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                result = subprocess.run([
                    chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                    f"--user-data-dir={content / 'chrome'}", "--virtual-time-budget=15000", "--dump-dom",
                    f"http://127.0.0.1:{server.server_port}/",
                ], capture_output=True, text=True, timeout=40, check=True)
            finally:
                server.shutdown()
                worker.join()
        assert 'data-sp-security-live="passed"' in result.stdout, f"{kind} live API browser check failed"
    print(kind, "Chrome signed in and rendered credential detail from the actual Hub API")


if __name__ == "__main__":
    verify("local", os.environ["SP_BROWSER_LOCAL"])
    verify("regional", os.environ["SP_BROWSER_REGIONAL"])
