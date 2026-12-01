from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1]
INDEX = WEB_DIR / "index.html"


def test_regional_web_reuses_the_local_favicon() -> None:
    html = INDEX.read_text(encoding="utf-8")
    dockerfile = (WEB_DIR / "Dockerfile").read_text(encoding="utf-8")
    for name in ("favicon.ico", "favicon-16x16.png", "favicon-32x32.png"):
        assert (WEB_DIR / name).is_file()
        assert name in dockerfile
        assert name in html


def test_device_lifecycle_uses_the_owning_local_hub() -> None:
    html = INDEX.read_text(encoding="utf-8")
    assert "pending Local Hub integration" not in html
    assert "/lifecycle" in html
    assert "/installation" in html
    assert "Administratively disabled" in html
    assert "formatRegionalAvailability" in html
    assert "summary.explanation" in html
    assert "Deactivate" in html and "Reactivate" in html


def test_installation_section_is_collapsed_and_uses_registered_local_hub() -> None:
    html = INDEX.read_text(encoding="utf-8")
    assert '<details id="device-provisioning">' in html
    assert '<details id="device-provisioning" open>' not in html
    assert "mqtt_profile: 'external'" in html
    assert "mqtt_host: route.mqtt_host" in html
    assert "mqtt_port: route.mqtt_port" in html
    assert "hub_url: route.hub_url" in html
    assert "route?.hub_id === registration.hub_id" in html
    assert "route.hub_id !== draft.fields.hub_id" in html
    enroll = html.split('id="enroll-hub"', 1)[1].split("</form>", 1)[0]
    assert 'name="hub_id"' in enroll
    assert 'name="name"' in enroll
    assert 'name="https_url"' not in enroll
    assert 'name="mqtt_host"' not in enroll
    assert 'name="mqtt_port"' not in enroll
    assert "Refresh route" in html
    assert "formatRouteState" in html
    assert "registration.hub_id !== draft.fields.hub_id" in html
    assert "bootstrap_token: registration.bootstrap_token" in html
    assert 'id="bootstrap-token"' not in html
    assert 'id="manual-registration" class="admin-only" hidden' in html
    assert '<details id="manual-registration" open>' not in html
    assert 'installer.port = port' in html
    assert "event.target.port !== draft.port" in html
    assert "SP_PROVISION_READY" in html
    assert "SP_PROVISION_RESULT" in html


def test_regional_web_reuses_local_firmware_flasher_without_local_api_routes() -> None:
    html = INDEX.read_text(encoding="utf-8")
    dockerfile = (WEB_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "/esp-web-tools/install-button.js" in html
    assert "web/esp-web-tools" in dockerfile
    assert "usb-chip-inspect.js" in dockerfile
    assert "web/esptool-js" in dockerfile
    assert "/api/v1/devices/" in html
    assert "/api/v1/nodes/" not in html


def test_firmware_tab_labels_upload_and_catalog_list() -> None:
    html = INDEX.read_text(encoding="utf-8")
    assert "<h3>Upload firmware candidate</h3>" in html
    assert 'id="firmware-catalog-list-title">Firmware images in catalog</h3>' in html
    assert 'id="upload-firmware" class="admin-only"' in html
    assert 'class="toolbar"' in html
    assert 'id="refresh-firmware-catalog"' in html
    assert 'id="firmware-catalog-list" aria-live="polite"' in html
    assert "renderFirmwareCatalog();" in html
    assert "entry.firmware_id" in html
    assert "entry.firmware_version" in html
    assert "Inspect build metadata and digest" in html
    assert "Download ZIP" in html
    assert "Promote to registered" in html
    assert "Return to candidate" in html
    assert "Delete" in html
    assert "Build reusable firmware (administrator)" not in html
    assert "Browser flashing (administrator)" not in html
    assert "f.metadata.firmware_version" not in html


def test_users_and_groups_tabs_expose_lifted_role_specific_controls() -> None:
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="create-user-panel" class="admin-only"' in html
    internal_user_form = html.split('id="create-user-panel"', 1)[1].split("</form>", 1)[0]
    assert 'name="display_name"' in internal_user_form
    assert 'name="username"' not in internal_user_form
    assert 'name="password"' not in internal_user_form
    assert "<th>Account status</th>" in html
    assert "<th>Login capability</th>" in html
    assert "user.login_capability" in html
    assert 'id="member-user-profile"' in html
    assert 'id="member-user-id"' in html
    assert 'id="copy-member-user-id"' in html
    assert 'id="user-list" aria-live="polite"' in html
    assert 'id="create-group-panel"' in html
    assert 'id="new-group-owner"' in html
    assert 'id="group-list" aria-live="polite"' in html
    assert "fetchListPage('/api/v1/users'" in html
    assert "fetchListPage('/api/v1/groups'" in html
    assert "fetchAllListItems" not in html
    assert "ownerLabel.hidden = !isAdmin" in html
    assert "navigator.clipboard.writeText" in html
    assert "/api/v1/users/${encodeURIComponent(user.user_id)}/identities" in html
    assert "/api/v1/groups/${encodeURIComponent(group.group_id)}/members" in html
    assert "exclude_group_id: excludeGroupId" in html
    assert 'id="users-previous"' in html
    assert 'id="groups-next"' in html
    assert "group.status === 'active' ? 'disabled' : 'active'" in html


def test_devices_use_paginated_view_and_inline_detail() -> None:
    html = INDEX.read_text(encoding="utf-8")
    assert "fetchListPage('/api/v1/devices/'" in html
    assert "devicesPage.pagination?.snapshot_id" in html
    assert 'id="devices-next"' in html
    assert "pageSize: 500" not in html
    assert "Show device" in html
    assert "detail-grid" in html
    assert "Assignment history" in html
    assert "Transfer ownership" in html
    assert "Owner tags" in html
    assert 'class="admin-only" hidden>Admin reference URL' in html
    assert 'id="edit-device"' not in html
    assert "editable_only: editableOnly" in html


def test_usb_console_reuses_local_serial_tools() -> None:
    html = INDEX.read_text(encoding="utf-8")
    console = html.split('<dialog id="usb-console-dialog"', 1)[1].split("</dialog>", 1)[0]
    assert "USB: Console &amp; Logs" in console
    assert "Download logs" in console
    assert "Highlight 3" in console
    assert "USB_CONSOLE_LOG_KEEP_CHARS = 460 * 1024" in html
    assert "openUsbConsole(inspectedSerialPort)" in html
