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

    hub_module = Path(__file__).parents[2] / "packages" / "sp-hub-web" / "src" / "hub.js"
    result = subprocess.run(
        [node, "--input-type=module", "--check", "-"],
        input=hub_module.read_text(encoding="utf-8"),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_hub_web_module_keeps_local_integration_status_in_its_subtab():
    root = Path(__file__).parents[2]
    module = (root / "packages/sp-hub-web/src/hub.js").read_text(encoding="utf-8")
    styles = (root / "packages/sp-hub-web/src/hub.css").read_text(encoding="utf-8")
    shell = (root / "web/index.html").read_text(encoding="utf-8")
    dockerfile = (root / "web/Dockerfile").read_text(encoding="utf-8")

    assert "request('/api/v1/hub/status')" in module
    assert 'aria-label="Hub"' in module
    assert '>Overview</button>' in module
    assert '>Integration</button>' in module
    assert 'id="hub-integration-content"' in module
    assert module.index('class="sp-hub-subtabs"') < module.index('class="sp-hub-identity"')
    assert "onHubStatus?.(status, integrationContent)" in module
    assert "Regional Hub integration" not in module
    assert "Regional Hub integration" in shell
    assert "Configuration status only. Live connectivity is checked separately." in shell
    assert "Outbound synchronization" in shell
    assert "Inbound Regional API" in shell
    assert "const integrationSection = el('section')" not in shell
    assert "integrationContent.append(el('h3', 'Regional Hub integration'))" in shell
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in styles
    assert "padding: 0.4rem 0.65rem" in styles
    assert "import(`${publicBasePath}/sp-hub.js`)" in shell
    assert '<section id="tab-hub" role="tabpanel" aria-labelledby="tab-button-hub"></section>' in shell
    assert "id=\"regional-integration\"" not in shell
    assert "sp-hub-web/src/hub.js /app/sp-hub.js" in dockerfile
    assert "sp-hub-web/src/hub.css /app/sp-hub.css" in dockerfile


def test_regional_hub_web_reuses_shared_hub_view_and_keeps_hub_management():
    root = Path(__file__).parents[2]
    regional = (root / "regional/web/index.html").read_text(encoding="utf-8")
    dockerfile = (root / "regional/web/Dockerfile").read_text(encoding="utf-8")
    compose = (root / "regional/compose.yaml").read_text(encoding="utf-8")

    assert '<section id="tab-hub"></section>' in regional
    assert "import('/sp-hub.js')" in regional
    assert "request: api" in regional
    assert "heading.textContent = 'Device call-home addresses'" in regional
    assert "window.DBMAP_REGIONAL_HUB_ID || 'Not set'" in regional
    assert "httpsAddress(window.DBMAP_LAN_IP)" in regional
    assert "httpsAddress(window.DBMAP_INSTALLATION_HOSTNAME)" in regional
    assert "['MQTT', 'Not configured']" in regional
    assert "heading.textContent = 'Regional overview'" not in regional
    assert "body:has(#tab-firmware:not([hidden]), #tab-hub:not([hidden])) header" in regional
    assert "#tab-hub { color: #17243b; background: #fff" in (root / "packages/sp-hub-web/src/hub.css").read_text(encoding="utf-8")
    assert "Registered Local Hubs" in regional
    assert "target.replaceChildren(integrationContent)" in regional
    assert "refreshHubStatus()" in regional
    assert "sp-hub-web/src/hub.js /web/sp-hub.js" in dockerfile
    assert "sp-hub-web/src/hub.css /web/sp-hub.css" in dockerfile
    for key in ("REGIONAL_HUB_ID", "DBMAP_LAN_IP", "DBMAP_HTTPS_PORT", "DBMAP_INSTALLATION_HOSTNAME"):
        assert f"{key}: ${{{key}:" in compose


def test_regional_local_hub_list_uses_detail_box_for_management():
    root = Path(__file__).parents[2]
    regional = (root / "regional/web/index.html").read_text(encoding="utf-8")
    list_renderer = regional.split("function renderLocalHubs()", 1)[1].split(
        "function element(", 1,
    )[0]
    detail_renderer = regional.split("function renderLocalHubDetail(", 1)[1].split(
        "async function deleteLocalHub(", 1,
    )[0]

    assert regional.index('id="enroll-hub"') < regional.index('id="hubs"')
    assert "'MQTT profile'" not in list_renderer
    assert "'MQTT TLS'" not in list_renderer
    assert "'Configuration source'" not in list_renderer
    assert "element('button', 'Show'" in list_renderer
    assert "element('button', 'Edit'" in list_renderer
    assert "element('button', 'Delete'" not in list_renderer
    assert "['MQTT profile', hub.mqtt_profile || 'external']" in detail_renderer
    assert "['MQTT TLS', formatHubTls(hub)]" in detail_renderer
    assert "['Configuration source'" in detail_renderer
    assert "element('button', 'Delete Local Hub', 'danger')" in detail_renderer
    assert "method: 'PUT'" in detail_renderer
