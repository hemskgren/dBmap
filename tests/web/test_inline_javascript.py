import re
import shutil
import subprocess
from pathlib import Path

import pytest


def test_local_web_inline_scripts_parse_as_served():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the Web script syntax check")
    html = (Path(__file__).parents[2] / "web" / "index.html").read_text(encoding="utf-8")
    scripts = [
        script for script in re.findall(r"<script\b[^>]*>(.*?)</script>", html, flags=re.DOTALL)
        if script.strip()
    ]
    device_component = (
        Path(__file__).parents[2] / "packages" / "sp-device-web" / "src" / "device.js"
    )
    scripts.append(device_component.read_text(encoding="utf-8"))
    assert scripts
    for script in scripts:
        result = subprocess.run(
            [node, "--check", "-"], input=script, text=True, capture_output=True, timeout=10, check=False,
        )
        assert result.returncode == 0, result.stderr


def test_regional_hub_status_is_configuration_only():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the Web rendering check")
    html = (Path(__file__).parents[2] / "web" / "index.html").read_text(encoding="utf-8")
    renderer = html.split("function renderRegionalIntegration(", 1)[1].split(
        "function renderHubStatus(", 1,
    )[0]
    checks = """
        const assert = require('node:assert/strict');
        const section = {};
        const fields = {entries: [], replaceChildren() { this.entries = []; }};
        const document = {getElementById(id) {
          return id === 'regional-integration' ? section : fields;
        }};
        const addDetailField = (list, label, value) => list.entries.push([label, value]);
        renderRegionalIntegration(undefined);
        assert(section.hidden);
        renderRegionalIntegration({
          configured: true, url: 'https://regional.example',
          outbound_configured: true, inbound_configured: false, token: 'fixture-token',
        });
        assert(!section.hidden);
        assert.deepEqual(fields.entries, [
          ['Regional Hub URL', 'https://regional.example'],
          ['Outbound synchronization', 'Configured'],
          ['Inbound Regional API', 'Not configured'],
        ]);
    """
    subprocess.run(
        [node, "-"], input=f"function renderRegionalIntegration({renderer}\n{checks}",
        text=True, check=True, timeout=10,
    )
