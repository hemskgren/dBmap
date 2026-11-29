import hashlib
import io
import json
import zipfile
from uuid import uuid4

from app import api
from conftest import _auth, _login


def _firmware_bundle() -> tuple[str, bytes, bytes, bytes]:
    firmware_id = f"regional-output-{uuid4().hex[:12]}"
    components = {
        "bootloader.bin": ("0x1000", b"bootloader"),
        "partition-table.bin": ("0x8000", b"partition-table"),
        "ota_data_initial.bin": ("0x10000", b"otadata"),
        "esp-output.bin": ("0x20000", b"application"),
    }
    manifest = {
        "target": "output-esp32",
        "node_type": "output",
        "chip": "esp32",
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "1.2.3",
        "esp_idf_version": "v5.4.2",
        "configuration_version": 0,
        "nvs_preserved": True,
        "flash_components": [
            {
                "name": name,
                "offset": offset,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for name, (offset, data) in components.items()
        ],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, (_, data) in components.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", json.dumps(manifest))
    bundle = buffer.getvalue()
    metadata = {
        "firmware_id": firmware_id,
        "build_date_utc": "2026-10-13T08:00:00Z",
        "target": "output-esp32",
        "node_type": "output",
        "platform": "esp32",
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "1.2.3",
        "esp_idf_version": "v5.4.2",
        "configuration_version": 0,
        "artifact_sha256": hashlib.sha256(bundle).hexdigest(),
    }
    return (
        firmware_id,
        bundle,
        json.dumps(metadata).encode(),
        components["esp-output.bin"][1],
    )


def test_firmware_candidate_promotion_and_member_flash_access(client, tmp_path, monkeypatch):
    monkeypatch.setattr(api, "FIRMWARE_CATALOG_DIR", tmp_path / "firmware")
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    member_token, _ = _login(client, "member-one", "secure-test-member-one-password")
    firmware_id, bundle, metadata, image = _firmware_bundle()
    base = f"/api/v1/firmware/catalog/{firmware_id}"

    upload = client.post(
        "/api/v1/firmware/catalog",
        headers=_auth(admin_token),
        files={
            "firmware": (f"{firmware_id}.zip", bundle, "application/zip"),
            "metadata": (f"{firmware_id}.json", metadata, "application/json"),
        },
    )
    assert upload.status_code == 201, upload.text
    assert upload.json()["firmware_version"] == "1.2.3"
    assert upload.json()["target"] == "output-esp32"
    assert "metadata" not in upload.json()
    assert client.get("/api/v1/firmware/catalog", headers=_auth(member_token)).json()[0][
        "status"
    ] == "candidate"
    assert client.get(
        f"{base}/flash-manifest?allow_candidate=true", headers=_auth(member_token)
    ).status_code == 403
    assert client.get(
        f"{base}/flash-manifest?allow_candidate=true", headers=_auth(admin_token)
    ).status_code == 200
    assert client.post(f"{base}/promote", headers=_auth(admin_token)).status_code == 200

    manifest = client.get(f"{base}/flash-manifest", headers=_auth(member_token))
    assert manifest.status_code == 200
    image_response = client.get(
        f"{base}/flash-images/esp-output.bin", headers=_auth(member_token)
    )
    assert image_response.content == image
    assert image_response.headers["X-Content-SHA256"] == hashlib.sha256(image).hexdigest()


def test_firmware_catalog_download_admin_transitions_and_delete(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(api, "FIRMWARE_CATALOG_DIR", tmp_path / "firmware")
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    member_token, _ = _login(client, "member-one", "secure-test-member-one-password")
    firmware_id, bundle, metadata, _ = _firmware_bundle()
    base = f"/api/v1/firmware/catalog/{firmware_id}"

    upload = client.post(
        "/api/v1/firmware/catalog",
        headers=_auth(admin_token),
        files={
            "firmware": (f"{firmware_id}.zip", bundle, "application/zip"),
            "metadata": (f"{firmware_id}.json", metadata, "application/json"),
        },
    )
    assert upload.status_code == 201, upload.text

    download = client.get(f"{base}/artifact", headers=_auth(member_token))
    assert download.status_code == 200
    assert download.content == bundle
    assert f'{firmware_id}.zip' in download.headers["content-disposition"]

    assert client.post(f"{base}/promote", headers=_auth(member_token)).status_code == 403
    assert client.post(f"{base}/unregister", headers=_auth(member_token)).status_code == 403
    assert client.delete(base, headers=_auth(member_token)).status_code == 403

    promote = client.post(f"{base}/promote", headers=_auth(admin_token))
    assert promote.status_code == 200, promote.text
    assert promote.json()["status"] == "registered"
    unregister = client.post(f"{base}/unregister", headers=_auth(admin_token))
    assert unregister.status_code == 200, unregister.text
    assert unregister.json()["status"] == "candidate"

    delete = client.delete(base, headers=_auth(admin_token))
    assert delete.status_code == 204
    assert client.get(base, headers=_auth(admin_token)).status_code == 404
    assert client.get("/api/v1/firmware/catalog", headers=_auth(admin_token)).json() == []
