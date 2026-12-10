import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def run_js(source):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for Web rendering checks")
    subprocess.run([node, "-"], input=source, text=True, check=True, timeout=10)


def test_local_admin_deletion_requires_deactivation_and_confirmation():
    html = (ROOT / "web/index.html").read_text()
    actions = html[html.index("function deviceLifecycleButton("):html.index("function renderDeviceDetail(")]
    run_js(actions + """
      const assert = require('node:assert/strict');
      function el(tag, text) {
        return {tag, text, children: [], listeners: {},
          addEventListener(event, handler) { this.listeners[event] = handler; },
          append(...children) { this.children.push(...children); },
          replaceChildren() { this.children = []; }
        };
      }
      let currentRole = 'viewer';
      let selectedDeviceId = 'EAR-004';
      const pendingBootstrapTokens = new Map([['EAR-004', 'pending']]);
      const device = {device_id: 'EAR-004', lifecycle_state: 'active', status: 'offline'};
      const requests = [];
      const api = async (path, options) => requests.push([path, options.method]);
      const refreshDevices = async () => {};
      const refreshHubStatus = async () => {};
      const showStatus = () => {};
      let confirmed = false;
      let prompts = 0;
      const window = {confirm(message) {
        prompts++;
        assert.match(message, /Permanently delete EAR-004/);
        assert.match(message, /observations remain attributed to the original device ID/);
        return confirmed;
      }};
      async function main() {
        const detail = el('div');
        renderDeviceLifecycleActions(detail, device);
        assert.equal(detail.children.length, 0);
        currentRole = 'admin';
        renderDeviceLifecycleActions(detail, device);
        const [, deactivate, disabled, note] = detail.children[0].children;
        assert.equal(deactivate.text, 'Deactivate device');
        assert.equal(disabled.text, 'Delete device');
        assert.equal(disabled.disabled, true);
        assert.equal(note.text, 'Deactivate the device before deleting it.');
        await disabled.listeners.click();
        assert.equal(prompts, 0);
        detail.replaceChildren();
        renderDeviceLifecycleActions(detail, {...device, lifecycle_state: 'deactivated'});
        const [, reactivate, enabled] = detail.children[0].children;
        assert.equal(reactivate.text, 'Reactivate device');
        assert.equal(enabled.disabled, false);
        await enabled.listeners.click();
        assert.deepEqual(requests, []);
        confirmed = true;
        await enabled.listeners.click();
        assert.deepEqual(requests, [['/api/v1/nodes/EAR-004', 'DELETE']]);
        assert.equal(detail.hidden, true);
        assert.equal(pendingBootstrapTokens.has('EAR-004'), false);
      }
      main().catch((error) => { console.error(error); process.exitCode = 1; });
    """)
