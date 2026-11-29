import os
import shutil
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("shell", "open_security"),
    (
        ("web", "currentRole = 'admin'; setActiveTab('security', false);"),
        ("regional/web", "state.user = {role: 'admin'}; setTab('security');"),
    ),
)
def test_built_module_in_hub_shell(tmp_path, shell, open_security):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    asset = os.getenv("SP_SECURITY_WEB_ARTIFACT")
    if not asset:
        pytest.skip("set SP_SECURITY_WEB_ARTIFACT to the built Security module")
    shutil.copyfile(asset, tmp_path / "sp-security.js")
    for name in ("display-time.js", "observation-lifecycle.js"):
        shutil.copyfile(ROOT / "web" / name, tmp_path / name)
    (tmp_path / "display-config.js").write_text("")
    html = (ROOT / shell / "index.html").read_text()
    fixture = f"""
<script>
window.fetch = async (path) => {{
  if (path.endsWith('/overview')) return Response.json({{collection_status: 'browser fixture'}});
  if (path.includes('/credentials?')) return Response.json({{
    items: [{{id: 'fixture-id', purpose: 'Peer access'}}],
    pagination: {{total_pages: 1, snapshot_id: 'fixture'}},
  }});
  if (path.endsWith('/credentials/fixture-id')) return Response.json({{
    purpose: 'Peer access', method: 'bearer', recent_source_ips: [{{address: '203.0.113.4'}}],
  }});
  return Response.json({{}});
}};
{open_security}
async function until(selector, label) {{
  for (let n = 0; n < 100; n++) {{
    const item = [...document.querySelectorAll(selector)].find(node => node.textContent === label);
    if (item) return item;
    await new Promise(resolve => setTimeout(resolve, 25));
  }}
  throw Error(label);
}}
(async () => {{
  (await until('#tab-security button', 'Credentials')).click();
  (await until('#tab-security button', 'View credential')).click();
  await until('#tab-security dd', '203.0.113.4');
  document.body.dataset.spSecurityBrowser = 'passed';
}})();
</script>
"""
    (tmp_path / "index.html").write_text(html.replace("</body>", f"{fixture}</body>"))
    handler = partial(SimpleHTTPRequestHandler, directory=tmp_path)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            completed = subprocess.run(
                [
                    chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                    f"--user-data-dir={tmp_path / 'chrome'}", "--virtual-time-budget=6000", "--dump-dom",
                    f"http://127.0.0.1:{server.server_port}/",
                ],
                capture_output=True, text=True, check=True, timeout=30,
            )
        finally:
            server.shutdown()
            server_thread.join()
    assert 'data-sp-security-browser="passed"' in completed.stdout
