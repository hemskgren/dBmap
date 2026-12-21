"""Reusable synthetic firmware ZIP and sidecar, including ESP application identity."""

import hashlib
import io
import json
import zipfile
from uuid import uuid4


def make_ear_firmware_pair(
    target="ear-esp32-s3",
    version="0.5.0",
    idf="v5.4.4",
    app_identity=None,
) -> tuple[str, bytes, bytes]:
    firmware_id = f"esp-ear-{uuid4().hex[:12]}"
    app = b"ear-application"
    if app_identity:
        app_version, app_idf = (value.encode() for value in app_identity)
        image = bytearray(288)
        image[0] = 0xE9
        image[12:14] = (9).to_bytes(2, "little")
        image[28:32] = (256).to_bytes(4, "little")
        image[32:36] = (0xABCD5432).to_bytes(4, "little")
        image[48 : 48 + len(app_version)] = app_version
        image[80:87] = b"esp-ear"
        image[144 : 144 + len(app_idf)] = app_idf
        app = bytes(image)
    components = {
        "bootloader.bin": ("0x0", b"bootloader"),
        "partition-table.bin": ("0x8000", b"partition-table"),
        "ota_data_initial.bin": ("0x10000", b"otadata"),
        "esp-ear.bin": ("0x20000", app),
    }
    component_manifest = [
        {
            "name": name,
            "offset": offset,
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        for name, (offset, content) in components.items()
    ]
    manifest = {
        "target": target,
        "node_type": "ear",
        "chip": "esp32s3",
        "hardware_revision": "esp32-s3-n16r8",
        "firmware_version": version,
        "esp_idf_version": idf,
        "configuration_version": 0,
        "nvs_preserved": True,
        "flash_components": component_manifest,
    }
    bundle_buffer = io.BytesIO()
    with zipfile.ZipFile(
        bundle_buffer, "w", compression=zipfile.ZIP_DEFLATED
    ) as archive:
        for name, (_, content) in components.items():
            archive.writestr(name, content)
        archive.writestr("manifest.json", json.dumps(manifest))
    bundle = bundle_buffer.getvalue()
    metadata = {
        "firmware_id": firmware_id,
        "build_date_utc": "2026-10-29T08:00:00Z",
        "target": target,
        "node_type": "ear",
        "platform": "esp32s3",
        "hardware_revision": "esp32-s3-n16r8",
        "firmware_version": version,
        "esp_idf_version": idf,
        "configuration_version": 0,
        "artifact_sha256": hashlib.sha256(bundle).hexdigest(),
    }
    return firmware_id, bundle, json.dumps(metadata).encode()
