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
const longPrincipal = 'principal-' + 'abcdefghij'.repeat(8);
window.fetch = async (path) => {{
  if (path.endsWith('/overview')) return Response.json({{
    collection_status: 'collecting',
    last_flush: '2026-11-29T19:06:28.779835+00:00',
    credential_count: 2,
    principal_count: 3,
  }});
  if (path.includes('/principals?')) return Response.json({{
    items: [
      {{label: 'Community Admin', kind: 'human', status: 'active'}},
      {{label: longPrincipal, kind: 'hub', status: 'active'}},
    ],
    pagination: {{total_pages: 1, snapshot_id: 'principals'}},
  }});
  if (path.includes('/credentials?')) return Response.json({{
    items: [{{id: 'fixture-id', purpose: 'Peer access', method: 'bearer', direction: 'inbound', status: 'active', tracking: 'unavailable'}}],
    pagination: {{total_pages: 1, snapshot_id: 'fixture'}},
  }});
  if (path.endsWith('/credentials/fixture-id')) return Response.json({{
    purpose: 'Peer access', method: 'bearer', direction: 'inbound', status: 'active',
    created_at: '2026-07-01T10:00:00+00:00', expires_at: null, tracking: 'unavailable',
    usage_state: 'unavailable', recent_source_ips: [{{
      address: '203.0.113.4', first_seen: null, last_used: 'not-a-date', request_count: 2,
    }}],
  }});
  if (path.endsWith('/policy-revision')) return Response.json({{
    policy_description_status: 'active revision unavailable',
    active_policy_revision: null,
    described_policy_revision: null,
  }});
  return Response.json({{items: [], pagination: {{total_pages: 0, snapshot_id: null}}}});
}};
{open_security}
async function until(selector, label) {{
  const match = typeof label === 'function' ? label : (node) => node.textContent === label;
  for (let n = 0; n < 100; n++) {{
    const item = [...document.querySelectorAll(selector)].find(match);
    if (item) return item;
    await new Promise(resolve => setTimeout(resolve, 25));
  }}
  throw Error(typeof label === 'string' ? label : selector);
}}
function textIncludes(selector, text) {{
  return [...document.querySelectorAll(selector)].some((node) => node.textContent.includes(text));
}}
(async () => {{
  await until('#tab-security time', (node) => node.textContent.includes('Updated') && !node.hidden);
  if (!textIncludes('#tab-security strong', '2026-11-29 20:06:28')) throw Error('winter timestamp');
  (await until('#tab-security button', 'Principals')).click();
  await until('#tab-security th', 'Label');
  if (document.querySelectorAll('#tab-security dt').length) throw Error('repeated labels');
  if (!textIncludes('#tab-security td', longPrincipal)) throw Error('long principal');
  (await until('#tab-security button', 'Credentials')).click();
  (await until('#tab-security button', 'View credential')).click();
  await until('#tab-security td', '203.0.113.4');
  if (!textIncludes('#tab-security dd', '2026-07-01 12:00:00')) throw Error('summer timestamp');
  if (!textIncludes('#tab-security dd', 'Unknown')) throw Error('unknown timestamp');
  if (!textIncludes('#tab-security dd', 'unavailable')) throw Error('unavailable state');
  (await until('#tab-security button', 'Active policy source')).click();
  await until('#tab-security dd', 'active revision unavailable');
  const heading = document.querySelector('#tab-security time');
  const refreshedAt = Date.parse(heading.dateTime);
  if (!heading.textContent.includes('Updated') || Number.isNaN(refreshedAt)) throw Error('refresh timestamp');
  if (Math.abs(Date.now() - refreshedAt) > 60_000) throw Error('refresh timestamp is not the data load');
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


def test_services_tab_keeps_partial_participants(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    source = os.getenv("SP_SECURITY_WEB_ARTIFACT") or str(
        ROOT / "packages/sp-security-web/src/security.js"
    )
    shutil.copyfile(source, tmp_path / "sp-security.js")
    (tmp_path / "index.html").write_text("""
<!doctype html>
<div id="tab-security"></div>
<script type="module">
import {createSecurityView} from './sp-security.js';
const calls = [];
const request = async (path) => {
  calls.push(path);
  if (path.endsWith('/overview') && calls.filter((item) => item.endsWith('/overview')).length === 1) {
    return {
      collection_status: 'collecting', contract_version: 1, configuration_status: 'ready',
      participants: [
        {service: 'hub', base_path: '/api/v1/security'},
        {service: 'reference', base_path: '/api/v1/reference/security'},
      ],
    };
  }
  if (path === '/api/v1/security/overview') {
    return {collection_status: 'collecting', contract_version: 1, configuration_status: 'ready', last_flush: null, policy_unavailable_since_start: 0};
  }
  if (path === '/api/v1/reference/security/overview') {
    const error = new Error('denied');
    error.status = 403;
    throw error;
  }
  if (path === '/api/v1/security/telemetry?page=1&page_size=20') {
    return {items: [{credential_id: 'local.admin', generation: 1, epoch: 'epoch-1', binding_state: 'initialized', correlation: 'unverified', last_success: null}], pagination: {total_pages: 1}};
  }
  return {items: [], pagination: {total_pages: 0}};
};
const view = createSecurityView({root: document.getElementById('tab-security'), request});
await view.open();
if (!document.body.textContent.includes('reference')) throw Error('missing participant');
if (!document.body.textContent.includes('unauthorized')) throw Error('missing denial');
if (!document.body.textContent.includes('Secret alignment is unverified')) throw Error('missing correlation limit');
document.body.dataset.spSecurityBrowser = 'passed';
</script>
""")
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
