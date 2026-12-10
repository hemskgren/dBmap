import shutil
import subprocess
from pathlib import Path

import pytest


def test_local_web_keeps_regional_ownership_history_read_only():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for ownership rendering checks")
    html = (Path(__file__).resolve().parents[2] / "web/index.html").read_text()
    start = html.index("        const ownership = el('section');")
    end = html.index("        grid.append(ownership);", start)
    javascript = """
      const assert = require('node:assert/strict');
      const calls = [];
      function el(tag, textContent) {
        return {tag, textContent, children: [],
          append(...children) { this.children.push(...children); },
          addEventListener() {},
          replaceChildren(...children) { this.children = children; },
        };
      }
      function Option(label, value) { Object.assign(this, {label, value}); }
      const document = {createElement: (tag) => el(tag)};
      const addDetailField = (metadata, label, value) => metadata.append(el('dt', label), el('dd', value));
      const formatSeen = (value) => value;
      const fetchAllListItems = async (path) => { calls.push(path); return []; };
      const api = async (path) => {
        calls.push(path);
        return {
          assignments: [{owner_display_name: 'member-1g', valid_from: '2026-11-29T11:45:22.820345Z'}],
          superseded_assignments: [{owner_display_name: 'Community Member 1', valid_from: '2026-11-29T11:42:20Z'}],
        };
      };
      function render(device, currentRole) {
        const grid = el('div');
    """ + html[start:end] + """
        return ownership;
      }
      async function main() {
        const device = {device_id: 'EAR-006', management_source: 'regional', owner_display_name: 'member-1g'};
        const regional = render(device, 'admin');
        await new Promise(setImmediate);
        assert.equal(regional.children.some(({tag}) => tag === 'form'), false);
        assert.equal(regional.children.some(({textContent}) => textContent === 'Ownership is managed by Regional Hub.'), true);
        assert.deepEqual(regional.children.filter(({tag}) => tag === 'details')
          .map((item) => item.children[0].textContent), ['Assignment history', 'Original assignment records']);
        assert.deepEqual(calls, ['/api/v1/nodes/EAR-006/ownership']);
        const local = render({...device, management_source: 'local'}, 'admin');
        await new Promise(setImmediate);
        assert.equal(local.children.some(({tag}) => tag === 'form'), true);
        assert.equal(calls.includes('/api/v1/users') && calls.includes('/api/v1/groups'), true);
      }
      main().catch((error) => { console.error(error); process.exitCode = 1; });
    """
    subprocess.run([node, "-"], input=javascript, text=True, check=True, timeout=10)
