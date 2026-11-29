import shutil
import subprocess
from pathlib import Path

import pytest


def test_local_devices_display_owner_type_separately_from_management_source():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to run the device rendering test")

    html = (Path(__file__).parents[2] / "web" / "index.html").read_text(encoding="utf-8")
    formatter = html.split("      function sourceLabel(", 1)[1].split("      function renderUsers(", 1)[0]
    rendering = html.split("      let allDevices = [];", 1)[1].split("      // Latitude/longitude", 1)[0]
    checks = """
      const assert = require('node:assert/strict');
      const controls = new Map();
      function el(tag, textContent) {
        return {
          textContent, value: '', children: [],
          append(...items) { this.children.push(...items); },
          replaceChildren(...items) { this.children = items; },
          addEventListener() {},
        };
      }
      const document = {
        getElementById(id) {
          if (!controls.has(id)) controls.set(id, el('control'));
          return controls.get(id);
        },
      };
      class Option { constructor(text, value) { Object.assign(this, {text, value}); } }
      const currentRole = 'viewer';
      const selectedDeviceId = '';
      const device = {node_type: 'ear', status: 'online', lifecycle_state: 'active'};
      renderDevices([
        {...device, node_id: 'EAR-001', owner_id: 'user', owner_type: 'user',
          owner_display_name: 'Alice', management_source: 'regional', identity_source: 'local'},
        {...device, node_id: 'EAR-002', owner_id: 'group', owner_type: 'group',
          owner_display_name: 'Field Team', management_source: 'local', identity_source: 'regional'},
        {...device, node_id: 'EAR-003', management_source: 'local'},
      ]);
      const rows = controls.get('device-list').children;
      assert.deepEqual(rows.map((row) => row.children.slice(5, 7).map((cell) => cell.textContent)), [
        ['Regional', 'Alice (U)'], ['Local', 'Field Team (G)'], ['Local', 'Unassigned'],
      ]);
      const ownerFilter = controls.get('device-filter-owner');
      assert.deepEqual(ownerFilter.children.map(({text}) => text), [
        'All owners', 'Alice (U)', 'Field Team (G)', 'Unassigned',
      ]);
    """
    subprocess.run(
        [node, "-"],
        input=f"function sourceLabel({formatter}\nlet allDevices = [];\n{rendering}\n{checks}",
        text=True,
        check=True,
        timeout=10,
    )
