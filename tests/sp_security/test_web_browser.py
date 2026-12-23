import os
import re
import shutil
import subprocess
from functools import partial
from html.parser import HTMLParser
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
    for name in ("display-time.js",):
        shutil.copyfile(ROOT / "web" / name, tmp_path / name)
    if shell == "web":
        shutil.copyfile(
            ROOT / "packages/sp-device-web/src/device.js", tmp_path / "sp-device.js"
        )
        shutil.copyfile(
            ROOT / "packages/sp-device-web/src/device.css", tmp_path / "sp-device.css"
        )
        shutil.copyfile(
            ROOT / "packages/sp-device-monitor/web/counter-stats.js",
            tmp_path / "sp-device-counter-stats.js",
        )
        shutil.copyfile(
            ROOT / "packages/sp-observation-web/src/admission.js",
            tmp_path / "sp-observation-admission.js",
        )
        shutil.copyfile(
            ROOT / "web/device-observation-statistics.js",
            tmp_path / "device-observation-statistics.js",
        )
    (tmp_path / "observation-lifecycle.js").write_bytes(
        (ROOT / "packages/sp-observation-web/src/lifecycle.js").read_bytes()
        + (ROOT / "packages/sp-observation-web/src/tab.js").read_bytes()
        + (ROOT / "web/observation-lifecycle.js").read_bytes()
    )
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
    created_at: '2026-07-01T10:00:00+00:00', established_at: '2026-12-01T08:15:00+00:00',
    expires_at: null, tracking: 'unavailable',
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
  if (!textIncludes('#tab-security dt', 'Established')) throw Error('established label');
  if (!textIncludes('#tab-security dd', '2026-12-01 09:15:00')) throw Error('established timestamp');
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


def _browser_dom(tmp_path, html):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    (tmp_path / "index.html").write_text(html)
    handler = partial(SimpleHTTPRequestHandler, directory=tmp_path)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            completed = subprocess.run(
                [
                    chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                    f"--user-data-dir={tmp_path / 'chrome'}", "--virtual-time-budget=20000", "--dump-dom",
                    f"http://127.0.0.1:{server.server_port}/",
                ],
                capture_output=True, text=True, check=True, timeout=40,
            )
        finally:
            server.shutdown()
            server_thread.join()
    return completed.stdout


@pytest.mark.parametrize(
    ("shell", "open_security"),
    (
        ("web", "currentRole = 'admin'; setActiveTab('security', false);"),
        ("regional/web", "state.user = {role: 'admin'}; setTab('security');"),
    ),
)
def test_audit_tab_in_hub_shell(tmp_path, shell, open_security):
    """The built module renders Audit inside both product shells."""
    asset = os.getenv("SP_SECURITY_WEB_ARTIFACT")
    if not asset:
        pytest.skip("set SP_SECURITY_WEB_ARTIFACT to the built Security module")
    shutil.copyfile(asset, tmp_path / "sp-security.js")
    for name in ("display-time.js",):
        shutil.copyfile(ROOT / "web" / name, tmp_path / name)
    if shell == "web":
        shutil.copyfile(
            ROOT / "packages/sp-device-web/src/device.js", tmp_path / "sp-device.js"
        )
        shutil.copyfile(
            ROOT / "packages/sp-device-web/src/device.css", tmp_path / "sp-device.css"
        )
        shutil.copyfile(
            ROOT / "packages/sp-device-monitor/web/counter-stats.js",
            tmp_path / "sp-device-counter-stats.js",
        )
        shutil.copyfile(
            ROOT / "packages/sp-observation-web/src/admission.js",
            tmp_path / "sp-observation-admission.js",
        )
        shutil.copyfile(
            ROOT / "web/device-observation-statistics.js",
            tmp_path / "device-observation-statistics.js",
        )
    (tmp_path / "observation-lifecycle.js").write_bytes(
        (ROOT / "packages/sp-observation-web/src/lifecycle.js").read_bytes()
        + (ROOT / "packages/sp-observation-web/src/tab.js").read_bytes()
        + (ROOT / "web/observation-lifecycle.js").read_bytes()
    )
    (tmp_path / "display-config.js").write_text("")
    html = (ROOT / shell / "index.html").read_text()
    fixture = f"""
<script>
const calls = [];
const auth = {{
  service_id: 'local-hub', protocol: 'https', kind: 'authentication', outcome: 'denied',
  operation: 'device.desired_firmware.read', reason: 'credential_missing', source: null,
  source_state: 'unavailable', context: 'recorded', count: 4, mechanism: 'bearer',
  principal_id: null, credential_id: null,
  first_seen: '2026-12-01T20:00:00+00:00', last_seen: '2026-12-01T20:04:00+00:00',
}};
const authz = {{
  service_id: 'local-hub', protocol: 'https', kind: 'authorization', outcome: 'denied',
  operation: 'hub.api', reason: 'not_authorized', source: '203.0.113.8',
  source_state: 'recorded', context: 'recorded', count: 2, mechanism: 'bearer',
  principal_id: 'local-viewer', credential_id: 'viewer-credential',
  first_seen: '2026-12-01T20:01:00+00:00', last_seen: '2026-12-01T20:03:00+00:00',
}};
const legacy = {{
  service_id: null, protocol: null, kind: 'authentication', outcome: 'denied',
  operation: null, reason: null, source: null, source_state: 'unavailable',
  context: 'legacy', count: 10, mechanism: null, principal_id: null, credential_id: null,
  first_seen: '2026-11-30T20:09:38+00:00', last_seen: '2026-11-30T20:09:38+00:00',
}};
const suppressed = {{
  service_id: 'local-hub', protocol: 'https', kind: 'authentication', outcome: 'denied',
  operation: 'hub.api', reason: 'credential_unrecognized', source: null,
  source_state: 'suppressed', context: 'recorded', count: 160, mechanism: 'bearer',
  principal_id: null, credential_id: null,
  first_seen: '2026-12-01T20:10:00+00:00', last_seen: '2026-12-01T20:12:00+00:00',
}};
window.fetch = async (path) => {{
  calls.push(String(path));
  const value = String(path);
  if (value.endsWith('/overview')) return Response.json({{
    collection_status: 'collecting', last_flush: '2026-11-29T19:06:28.779835+00:00',
    credential_count: 1, principal_count: 1,
  }});
  if (value.includes('/audit')) {{
    const query = new URL(value, 'http://fixture.local').searchParams;
    if (query.get('reason') === 'credential_revoked') {{
      return Response.json({{detail: 'unavailable'}}, {{status: 503}});
    }}
    if (query.get('context') === 'legacy' && query.get('kind') === 'credential') {{
      return Response.json({{items: [], pagination: {{total_pages: 0, snapshot_id: null, page: 1}}}});
    }}
    if (query.get('kind') === 'authentication') {{
      return Response.json({{items: [auth], pagination: {{total_pages: 1, snapshot_id: 'filtered', page: 1}}}});
    }}
    if (query.get('page') === '2') {{
      if (query.get('snapshot_id') !== 'audit-snap') throw Error('page two dropped the snapshot');
      return Response.json({{
        items: [legacy, suppressed],
        pagination: {{total_pages: 2, snapshot_id: 'audit-snap', page: 2}},
      }});
    }}
    return Response.json({{
      items: [auth, authz],
      pagination: {{total_pages: 2, snapshot_id: 'audit-snap', page: 1}},
    }});
  }}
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
function selectNamed(name) {{
  return document.querySelector(`#tab-security select[name="${{name}}"]`);
}}
async function choose(name, value) {{
  const select = selectNamed(name);
  if (!select) throw Error(name);
  select.value = value;
  select.dispatchEvent(new Event('change'));
  await new Promise(resolve => setTimeout(resolve, 30));
}}
(async () => {{
  await until('#tab-security button', 'Audit');
  (await until('#tab-security button', 'Audit')).click();
  for (const heading of ['Service', 'Protocol', 'Kind', 'Outcome', 'Operation', 'Reason', 'Source', 'Count']) {{
    await until('#tab-security th', heading);
  }}
  await until('#tab-security td', 'device.desired_firmware.read');
  if (!textIncludes('#tab-security td', 'authentication')) throw Error('authentication row');
  if (!textIncludes('#tab-security td', 'authorization')) throw Error('authorization row');
  if (!textIncludes('#tab-security td', 'https')) throw Error('protocol');
  if (!textIncludes('#tab-security td', 'credential_missing')) throw Error('reason');
  if (!textIncludes('#tab-security td', 'Unavailable')) throw Error('unavailable source');
  if (!textIncludes('#tab-security td', '203.0.113.8')) throw Error('recorded source');
  if (!textIncludes('#tab-security td', '4')) throw Error('count');
  const details = [...document.querySelectorAll('#tab-security button')].filter((node) => node.textContent === 'Details');
  if (details.length < 2) throw Error('details');
  details[0].click();
  await until('#tab-security dt', 'First seen');
  if (!textIncludes('#tab-security dd', 'bearer')) throw Error('mechanism');
  if (!textIncludes('#tab-security dd', 'Unknown')) throw Error('authentication identity');
  details[1].click();
  await until('#tab-security dd', 'local-viewer');
  (await until('#tab-security button', 'Next')).click();
  await until('#tab-security span', 'Page 2 of 2');
  await until('#tab-security td', 'Historical');
  await until('#tab-security td', 'Additional sources');
  const legacyRow = [...document.querySelectorAll('#tab-security tr')].find((node) => node.textContent.includes('Historical'));
  if (!legacyRow || !legacyRow.classList.contains('sp-security-legacy')) throw Error('legacy row');
  legacyRow.querySelector('button').click();
  await until('#tab-security dd', 'legacy');
  await until('#tab-security dd', 'unavailable');
  await choose('kind', 'authentication');
  await until('#tab-security td', 'device.desired_firmware.read');
  if (textIncludes('#tab-security td', 'not_authorized')) throw Error('filter kept authorization');
  if (!calls.some((path) => path.includes('kind=authentication') && path.includes('page=1'))) throw Error('filter query');
  await choose('kind', 'credential');
  await choose('context', 'legacy');
  await until('#tab-security p', 'No entries.');
  await choose('reason', 'credential_revoked');
  await until('#tab-security p', 'Security information is unavailable.');
  if (!calls.some((path) => path.includes('page=2') && path.includes('snapshot_id=audit-snap'))) throw Error('snapshot page');
  document.body.dataset.spSecurityBrowser = 'passed';
}})();
</script>
"""
    rendered = _browser_dom(tmp_path, html.replace("</body>", f"{fixture}</body>"))
    assert 'data-sp-security-browser="passed"' in rendered


class _PanelText(HTMLParser):
    """Visible text and selected tab inside #tab-security, ignoring nested scripts."""

    def __init__(self):
        super().__init__()
        self.capture = 0
        self.ignore = 0
        self.parts: list[str] = []
        self.selected = None
        self._button = False
        self._button_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "div" and attributes.get("id") == "tab-security" and self.capture == 0:
            self.capture = 1
        elif self.capture:
            self.capture += 1
        if self.capture and tag in {"script", "style"}:
            self.ignore += 1
        if (
            self.capture and not self.ignore and tag == "button"
            and attributes.get("role") == "tab" and attributes.get("aria-selected") == "true"
        ):
            self._button = True
            self._button_text = []

    def handle_endtag(self, tag):
        if self._button and tag == "button":
            self.selected = "".join(self._button_text).strip()
            self._button = False
        if self.capture and tag in {"script", "style"} and self.ignore:
            self.ignore -= 1
        if self.capture:
            self.capture -= 1

    def handle_data(self, data):
        if self._button:
            self._button_text.append(data)
        if self.capture and not self.ignore:
            self.parts.append(data)


def _panel(html: str) -> tuple[str, str | None]:
    parser = _PanelText()
    parser.feed(html)
    return "".join(parser.parts), parser.selected


def _security_module(tmp_path, web_revision: str | None = None) -> None:
    source = os.getenv("SP_SECURITY_WEB_ARTIFACT") or str(
        ROOT / "packages/sp-security-web/src/security.js"
    )
    text = Path(source).read_text(encoding="utf-8")
    if web_revision is not None:
        text, count = re.subn(
            r'export const SP_SECURITY_WEB_REVISION = "[0-9a-f]*";',
            f'export const SP_SECURITY_WEB_REVISION = "{web_revision}";',
            text,
            count=1,
        )
        if count != 1:
            raise AssertionError("security.js did not declare a Web revision")
    (tmp_path / "sp-security.js").write_text(text, encoding="utf-8")


def _dump_browser(tmp_path, html: str) -> str:
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=tmp_path)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            completed = subprocess.run(
                [
                    chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                    f"--user-data-dir={tmp_path / 'chrome'}", "--virtual-time-budget=8000", "--dump-dom",
                    f"http://127.0.0.1:{server.server_port}/",
                ],
                capture_output=True, text=True, check=True, timeout=30,
            )
        finally:
            server.shutdown()
            server_thread.join()
    return completed.stdout


def test_single_participant_overview_is_the_initial_panel(tmp_path):
    _security_module(tmp_path)
    rendered = _dump_browser(tmp_path, """
<!doctype html>
<div id="tab-security"></div>
<script type="module">
import {createSecurityView} from './sp-security.js';
const calls = [];
const request = async (path) => {
  calls.push(path);
  if (path === '/api/v1/security/overview') {
    if (calls.filter((item) => item === path).length > 1) throw Error('duplicate overview');
    return {
      domain: 'fixture-domain', service_id: 'solo', contract_version: 1,
      configuration_status: 'ready', collection_status: 'collecting',
      last_flush: '2026-05-06T07:08:09Z', principal_count: 1, credential_count: 1,
      sp_security_version: '0.4.2',
      sp_security_revision: 'dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd',
      application_revision: 'dddddddddddddddddddddddddddddddddddddddd',
      participants: [{service: 'solo', base_path: '/api/v1/security'}],
    };
  }
  return {items: [], pagination: {total_pages: 0}};
};
const view = createSecurityView({root: document.getElementById('tab-security'), request});
await view.open();
const panel = document.getElementById('tab-security');
async function untilHeading(label) {
  for (let n = 0; n < 50; n++) {
    if (panel.querySelector('h3')?.textContent === label) return;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  throw Error(label);
}
const selected = panel.querySelector('button[role="tab"][aria-selected="true"]');
if (selected?.textContent !== 'Overview') throw Error('initial tab');
if ([...panel.querySelectorAll('button')].some((node) => node.textContent === 'Services')) throw Error('extra services tab');
const section = panel.querySelector('[data-sp-participant="solo"]');
if (section?.querySelector('h4')?.textContent !== 'solo') throw Error('service');
const version = [...section.querySelectorAll('dt')].find((node) => node.textContent === 'SP Security version');
if (version?.nextElementSibling?.textContent !== '0.4.2') throw Error('version');
[...panel.querySelectorAll('button')].find((node) => node.textContent === 'Credentials').click();
await untilHeading('Credentials');
const credentials = panel.querySelector('button[role="tab"][aria-selected="true"]');
if (credentials?.textContent !== 'Credentials') throw Error('credentials tab');
[...panel.querySelectorAll('button')].find((node) => node.textContent === 'Overview').click();
await untilHeading('Overview');
if (calls.filter((item) => item === '/api/v1/security/overview').length !== 1) throw Error('overview requests');
document.body.dataset.spSecurityBrowser = 'passed';
</script>
""")
    assert 'data-sp-security-browser="passed"' in rendered
    visible, selected = _panel(rendered)
    assert selected == "Overview"
    assert "0.4.2" in visible
    assert "solo" in visible


def test_overview_shows_each_participant_from_its_own_response(tmp_path):
    web_revision = "c" * 64
    _security_module(tmp_path, web_revision)
    alpha = "a" * 64
    beta = "b" * 64
    rendered = _dump_browser(tmp_path, f"""
<!doctype html>
<div id="tab-security"></div>
<script type="module">
import {{createSecurityView}} from './sp-security.js';
const calls = [];
const fail = (status) => {{
  const error = new Error('participant');
  error.status = status;
  throw error;
}};
const request = async (path) => {{
  calls.push(path);
  if (path === '/api/v1/security/overview') {{
    if (calls.filter((item) => item === path).length > 1) throw Error('duplicate discovery');
    return {{
      domain: 'fixture-domain', service_id: 'alpha', contract_version: 1,
      configuration_status: 'ready', collection_status: 'collecting',
      last_flush: '2026-03-01T01:02:03Z', principal_count: 2, credential_count: 3,
      sp_security_version: '1.2.3', sp_security_revision: '{alpha}',
      application_revision: '{"a" * 40}', broker_tracking: 'measuring',
      broker_instance_id: 'alpha-broker',
      participants: [
        {{service: 'alpha', base_path: '/api/v1/security'}},
        {{service: 'beta', base_path: '/api/v1/beta/security'}},
        {{service: 'gamma', base_path: '/api/v1/gamma/security'}},
        {{service: 'delta', base_path: '/api/v1/delta/security'}},
        {{service: 'epsilon', base_path: '/api/v1/epsilon/security'}},
        {{service: 'zeta', base_path: '/api/v1/zeta/security'}},
      ],
    }};
  }}
  if (path === '/api/v1/beta/security/overview') return {{
    domain: 'other-domain', service_id: 'beta', contract_version: 1,
    configuration_status: 'ready', collection_status: 'degraded',
    last_flush: '2026-04-05T06:07:08Z', principal_count: 4, credential_count: 5,
    sp_security_version: '9.8.7', sp_security_revision: '{beta}',
    application_revision: '{"b" * 40}',
  }};
  if (path === '/api/v1/gamma/security/overview') return {{
    service_id: 'gamma', contract_version: 1, configuration_status: 'ready',
    collection_status: 'collecting', last_flush: null, principal_count: 0, credential_count: 0,
    sp_security_version: null, sp_security_revision: null, application_revision: null,
  }};
  if (path === '/api/v1/delta/security/overview') throw new Error('down');
  if (path === '/api/v1/epsilon/security/overview') fail(403);
  if (path === '/api/v1/zeta/security/overview') fail(501);
  if (path === '/api/v1/security/telemetry?page=1&page_size=20') {{
    return {{items: [{{credential_id: 'alpha.usage', generation: 1, epoch: 'epoch-a', binding_state: 'established', correlation: 'unverified', last_success: null}}]}};
  }}
  if (path.endsWith('/telemetry?page=1&page_size=20')) return {{items: []}};
  if (path === '/api/v1/security/policies?page=1') return {{items: [{{action: 'alpha.read'}}]}};
  if (path === '/api/v1/beta/security/policies?page=1') return {{
    items: [{{action: 'beta.read'}}], pagination: {{total_pages: 2, snapshot_id: 'beta-snapshot'}},
  }};
  if (path === '/api/v1/beta/security/policies?page=2&snapshot_id=beta-snapshot') return {{
    items: [{{action: 'beta.write'}}], pagination: {{total_pages: 2, snapshot_id: 'beta-snapshot'}},
  }};
  if (path === '/api/v1/gamma/security/policies?page=1') fail(403);
  return {{items: [], pagination: {{total_pages: 0}}}};
}};
const view = createSecurityView({{root: document.getElementById('tab-security'), request}});
await view.open();
const panel = document.getElementById('tab-security');
const selected = () => panel.querySelector('button[role="tab"][aria-selected="true"]')?.textContent;
const section = (name) => panel.querySelector(`[data-sp-participant="${{name}}"]`);
const field = (name, label) => {{
  const term = [...section(name).querySelectorAll('dt')].find((node) => node.textContent === label);
  return term?.nextElementSibling?.textContent;
}};
if (selected() !== 'Overview') throw Error('initial tab');
if (panel.querySelector('h3')?.textContent !== 'Overview') throw Error('initial panel');
const header = panel.querySelector(':scope > .sp-security-panel > .sp-security-meta, .sp-security-panel > .sp-security-meta');
const webTerm = [...header.querySelectorAll('dt')].find((node) => node.textContent === 'SP Security Web revision');
if (webTerm?.nextElementSibling?.textContent?.length !== 64) throw Error('web revision');
if (panel.querySelectorAll('.sp-security-participant dt').length
    && [...panel.querySelectorAll('.sp-security-participant dt')].some((node) => node.textContent === 'SP Security Web revision')) {{
  throw Error('web revision repeated on a participant');
}}
if (field('alpha', 'SP Security version') !== '1.2.3') throw Error('alpha version');
if (field('beta', 'SP Security version') !== '9.8.7') throw Error('beta version');
if (field('alpha', 'SP Security revision') === field('beta', 'SP Security revision')) throw Error('shared revision');
if (field('alpha', 'Application revision') === field('beta', 'Application revision')) throw Error('shared application');
if (field('gamma', 'SP Security version') !== 'Unavailable') throw Error('missing metadata');
if (field('gamma', 'Application revision') !== 'Unavailable') throw Error('missing application');
if (!section('alpha').textContent.includes('collecting') || !section('alpha').textContent.includes('2026-03-01')) throw Error('alpha status');
if (!section('beta').textContent.includes('degraded') || !section('beta').textContent.includes('2026-04-05')) throw Error('beta status');
if (section('alpha').textContent.includes('measuring') && section('beta').textContent.includes('Broker tracking')) throw Error('broker copied');
if (!section('alpha').textContent.includes('Broker tracking')) throw Error('alpha broker');
if (section('beta').textContent.includes('Broker tracking')) throw Error('beta broker');
if (section('delta').dataset.spState !== 'unavailable') throw Error('delta');
if (section('epsilon').dataset.spState !== 'unauthorized') throw Error('epsilon');
if (section('zeta').dataset.spState !== 'unsupported') throw Error('zeta');
if (field('alpha', 'SP Security version') !== '1.2.3') throw Error('alpha hidden by failures');
const services = [...panel.querySelectorAll('button')].find((node) => node.textContent === 'Services');
services.click();
await new Promise((resolve) => setTimeout(resolve, 50));
if (selected() !== 'Services') throw Error('services tab');
if (panel.querySelector('h3')?.textContent !== 'Services') throw Error('services panel');
if (!section('alpha').textContent.includes('alpha.usage')) throw Error('alpha usage');
if (section('beta').textContent.includes('alpha.usage')) throw Error('usage copied');
const policies = [...panel.querySelectorAll('button')].find((node) => node.textContent === 'Policies');
policies.click();
await new Promise((resolve) => setTimeout(resolve, 50));
if (!section('alpha').textContent.includes('alpha.read')) throw Error('alpha policy');
if (!section('beta').textContent.includes('beta.read')) throw Error('beta policy');
if (section('alpha').textContent.includes('beta.read')) throw Error('beta policy copied');
if (section('gamma').dataset.spState !== 'unauthorized') throw Error('gamma policy status');
if (calls.some((path) => path.startsWith('/api/v1/delta/security/policies'))) throw Error('unavailable policy request');
section('beta').querySelector('button').click();
await new Promise((resolve) => setTimeout(resolve, 50));
if (!section('beta').textContent.includes('beta.write')) throw Error('beta policy pagination');
if (!section('alpha').textContent.includes('alpha.read')) throw Error('alpha policy changed');
const audit = [...panel.querySelectorAll('button')].find((node) => node.textContent === 'Audit');
audit.click();
await new Promise((resolve) => setTimeout(resolve, 50));
if (selected() !== 'Audit') throw Error('audit tab');
if (panel.querySelector('h3')?.textContent !== 'Audit') throw Error('audit panel');
[...panel.querySelectorAll('button')].find((node) => node.textContent === 'Overview').click();
await new Promise((resolve) => setTimeout(resolve, 50));
if (selected() !== 'Overview') throw Error('overview return');
if (calls.filter((item) => item === '/api/v1/security/overview').length !== 1) throw Error('discovery requests');
if (calls.filter((item) => item === '/api/v1/beta/security/overview').length !== 1) throw Error('beta requests');
document.body.dataset.spSecurityBrowser = 'passed';
</script>
""")
    assert 'data-sp-security-browser="passed"' in rendered
    visible, selected = _panel(rendered)
    assert selected == "Overview"
    assert visible.count(web_revision) == 1
    assert "fixture-domain" in visible
    assert "other-domain" not in visible
    assert "1.2.3" in visible and "9.8.7" in visible
    assert alpha in visible and beta in visible
    assert "unavailable" in visible and "unauthorized" in visible and "unsupported" in visible
    assert "alpha-broker" in visible
