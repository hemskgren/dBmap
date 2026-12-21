import hashlib
import io
import json
import os
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path

MAX_BUNDLE_BYTES = 128 * 1024 * 1024
MAX_METADATA_BYTES = 64 * 1024
# Dual-slot app partition size (ota_0 / ota_1) shared by Output and Ear partition tables.
ESP_APP_OTA_SLOT_BYTES = 0x1C0000
ESP_OUTPUT_OTA_SLOT_BYTES = ESP_APP_OTA_SLOT_BYTES  # backward-compatible alias
FIRMWARE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FIRMWARE_MAP = json.loads(
    Path(
        os.environ.get(
            "DBMAP_FIRMWARE_MAP",
            Path(__file__).resolve().parents[5] / "docs/firmware-map/targets.json",
        )
    ).read_text(encoding="utf-8")
)
TARGET_FLASH_LAYOUTS = {
    target: {
        name: offset
        for offset, name in FIRMWARE_MAP["products"][selection["product"]][
            "flash_components"
        ].items()
    }
    for target, selection in FIRMWARE_MAP["targets"].items()
}
for alias, canonical in FIRMWARE_MAP["legacy_targets"].items():
    TARGET_FLASH_LAYOUTS[alias] = TARGET_FLASH_LAYOUTS[canonical]


def app_bin_name_for_node_type(node_type: str) -> str:
    product = FIRMWARE_MAP["products"][node_type]
    return f"{product['project']}.bin"


ESP_WEB_TOOLS_CHIP_FAMILIES = {
    "esp32": "ESP32",
    "esp32c2": "ESP32-C2",
    "esp32c3": "ESP32-C3",
    "esp32c5": "ESP32-C5",
    "esp32c6": "ESP32-C6",
    "esp32c61": "ESP32-C61",
    "esp32h2": "ESP32-H2",
    "esp32p4": "ESP32-P4",
    "esp32s2": "ESP32-S2",
    "esp32s3": "ESP32-S3",
}
MAX_COMPONENT_BYTES = 32 * 1024 * 1024
METADATA_FIELDS = {
    "firmware_id",
    "build_date_utc",
    "target",
    "node_type",
    "platform",
    "hardware_revision",
    "firmware_version",
    "esp_idf_version",
    "configuration_version",
    "artifact_sha256",
}
# Optional nested CONFIG_DBMAP_* snapshot from the builder.
# Prefer "config" (config.sp / config.product.dbmap); keep "dbmap_config" for older sidecars.
OPTIONAL_METADATA_FIELDS = {
    "config",
    "dbmap_config",
}


class InvalidFirmwareBundle(ValueError):
    pass


def _validate_reusable_config(config: dict) -> None:
    pending = [config]
    while pending:
        current = pending.pop()
        if isinstance(current, list):
            pending.extend(current)
        elif isinstance(current, dict):
            for key, value in current.items():
                name = key.upper()
                for prefix in ("CONFIG_DBMAP_", "CONFIG_SP_", "DBMAP_", "SP_"):
                    if name.startswith(prefix):
                        name = name[len(prefix) :]
                        break
                if name in {
                    "WIFI_SSID",
                    "WIFI_PASSWORD",
                    "BOOTSTRAP_TOKEN",
                } and value not in ("", None, False):
                    raise InvalidFirmwareBundle(
                        "Firmware configuration contains device provisioning credentials."
                    )
                pending.append(value)


def validate_upload(
    firmware_id: str,
    bundle: bytes,
    metadata_bytes: bytes,
) -> tuple[dict, str]:
    if not FIRMWARE_ID_PATTERN.fullmatch(firmware_id):
        raise InvalidFirmwareBundle(
            "firmware_id must be 1-64 safe filename characters."
        )
    if not bundle or len(bundle) > MAX_BUNDLE_BYTES:
        raise InvalidFirmwareBundle("Firmware ZIP must be between 1 byte and 128 MiB.")
    if not metadata_bytes or len(metadata_bytes) > MAX_METADATA_BYTES:
        raise InvalidFirmwareBundle("Metadata JSON must be between 1 byte and 64 KiB.")
    try:
        metadata = json.loads(metadata_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InvalidFirmwareBundle(
            "Metadata sidecar must contain valid UTF-8 JSON."
        ) from exc
    if not isinstance(metadata, dict):
        raise InvalidFirmwareBundle(
            "Metadata must contain exactly firmware_id, build_date_utc, target, platform, "
            "node_type, hardware_revision, firmware_version, esp_idf_version, configuration_version, "
            "and artifact_sha256."
        )
    metadata_keys = set(metadata)
    if not METADATA_FIELDS.issubset(metadata_keys):
        raise InvalidFirmwareBundle(
            "Metadata must contain exactly firmware_id, build_date_utc, target, platform, "
            "node_type, hardware_revision, firmware_version, esp_idf_version, configuration_version, "
            "and artifact_sha256."
        )
    unexpected = metadata_keys - METADATA_FIELDS - OPTIONAL_METADATA_FIELDS
    if unexpected:
        raise InvalidFirmwareBundle(
            "Metadata contains unsupported fields: "
            + ", ".join(sorted(unexpected))
            + "."
        )
    if "config" in metadata and not isinstance(metadata["config"], dict):
        raise InvalidFirmwareBundle("config must be a JSON object when present.")
    if "dbmap_config" in metadata and not isinstance(metadata["dbmap_config"], dict):
        raise InvalidFirmwareBundle("dbmap_config must be a JSON object when present.")
    for field in OPTIONAL_METADATA_FIELDS:
        if field in metadata:
            _validate_reusable_config(metadata[field])
    if metadata["firmware_id"] != firmware_id:
        raise InvalidFirmwareBundle("Filename ID must match metadata firmware_id.")
    for field in (
        "target",
        "node_type",
        "platform",
        "hardware_revision",
        "firmware_version",
        "esp_idf_version",
    ):
        if (
            not isinstance(metadata[field], str)
            or not metadata[field].strip()
            or len(metadata[field]) > 128
        ):
            raise InvalidFirmwareBundle(
                f"Metadata field {field} must be a non-empty string of at most 128 characters."
            )
    if (
        not isinstance(metadata["configuration_version"], int)
        or isinstance(metadata["configuration_version"], bool)
        or metadata["configuration_version"] < 0
    ):
        raise InvalidFirmwareBundle(
            "configuration_version must be a non-negative integer."
        )
    try:
        build_date = datetime.fromisoformat(metadata["build_date_utc"])
    except (AttributeError, TypeError, ValueError) as exc:
        raise InvalidFirmwareBundle(
            "build_date_utc must be an ISO-8601 timestamp with a timezone."
        ) from exc
    if build_date.tzinfo is None:
        raise InvalidFirmwareBundle("build_date_utc must include a timezone.")
    actual_digest = hashlib.sha256(bundle).hexdigest()
    if metadata["artifact_sha256"] != actual_digest:
        raise InvalidFirmwareBundle(
            "artifact_sha256 does not match the uploaded firmware ZIP."
        )
    try:
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            names = archive.namelist()
            if "manifest.json" not in names or len(names) != len(set(names)):
                raise InvalidFirmwareBundle(
                    "Firmware ZIP must contain one manifest and unique component files."
                )
            if archive.getinfo("manifest.json").file_size > MAX_METADATA_BYTES:
                raise InvalidFirmwareBundle(
                    "Firmware manifest exceeds the 64 KiB limit."
                )
            manifest = json.loads(archive.read("manifest.json"))
            if not isinstance(manifest, dict):
                raise InvalidFirmwareBundle(
                    "Firmware ZIP manifest must be a JSON object."
                )
            target = manifest.get("target")
            target_components = (
                TARGET_FLASH_LAYOUTS.get(target) if isinstance(target, str) else None
            )
            if target_components is None:
                raise InvalidFirmwareBundle(
                    "Firmware target is not supported by the Hub catalog."
                )
            expected_names = set(target_components) | {"manifest.json"}
            if len(names) != len(expected_names) or set(names) != expected_names:
                raise InvalidFirmwareBundle(
                    "Firmware ZIP has files that do not match its supported target."
                )
            if any(
                archive.getinfo(name).file_size > MAX_COMPONENT_BYTES
                for name in target_components
            ):
                raise InvalidFirmwareBundle(
                    "Firmware component exceeds the 32 MiB limit."
                )
            if archive.testzip() is not None:
                raise InvalidFirmwareBundle(
                    "Firmware ZIP failed its CRC integrity check."
                )
            for field in OPTIONAL_METADATA_FIELDS:
                if field in manifest:
                    if not isinstance(manifest[field], dict):
                        raise InvalidFirmwareBundle(
                            "Firmware manifest configuration must be a JSON object."
                        )
                    _validate_reusable_config(manifest[field])
            _validate_manifest(metadata, manifest, archive)
    except (
        OSError,
        zipfile.BadZipFile,
        KeyError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        RuntimeError,
    ) as exc:
        raise InvalidFirmwareBundle(
            "Firmware upload is not a valid firmware ZIP bundle."
        ) from exc
    metadata["build_date_utc"] = (
        build_date.astimezone(UTC).isoformat().replace("+00:00", "Z")
    )
    return metadata, actual_digest


def _validate_series_identity(metadata: dict, app: bytes) -> None:
    target = FIRMWARE_MAP["legacy_targets"].get(metadata["target"], metadata["target"])
    selection = FIRMWARE_MAP["targets"][target]
    version = metadata["firmware_version"]
    series = ".".join(version.split(".")[:2])
    series_toolchain = FIRMWARE_MAP["firmware_series"].get(series)
    sdk_version = re.fullmatch(
        r"v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?", metadata["esp_idf_version"]
    )
    # Preserve historical catalog entries. SDK 6 requires its mapped release series.
    if (
        series_toolchain is None
        and selection.get("accept_legacy_series", False)
        and (sdk_version is None or int(sdk_version[1]) < 6)
    ):
        return
    if (
        series_toolchain is None
        or series != selection["series"]
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", version)
    ):
        raise InvalidFirmwareBundle(
            "Firmware series does not match the catalog target."
        )
    family = FIRMWARE_MAP["toolchains"][series_toolchain]["family"]
    expected_parts = family.split(".")
    if (
        sdk_version is None
        or list(sdk_version.groups()[: len(expected_parts)]) != expected_parts
    ):
        raise InvalidFirmwareBundle(
            "ESP-IDF family does not match the firmware series."
        )
    product = FIRMWARE_MAP["products"][selection["product"]]
    if (
        metadata["node_type"] != selection["product"]
        or metadata["platform"] != product["chip"]
        or metadata["hardware_revision"] != product["hardware_revision"]
    ):
        raise InvalidFirmwareBundle(
            "Firmware product, chip or hardware does not match the target."
        )
    # Image header (24 bytes), first segment header (8 bytes), then esp_app_desc_t.
    if (
        len(app) < 176
        or app[0] != 0xE9
        or int.from_bytes(app[12:14], "little") != product["chip_id"]
        or int.from_bytes(app[28:32], "little") < 144
        or int.from_bytes(app[32:36], "little") != 0xABCD5432
        or app[48:80].partition(b"\0")[0] != version.encode()
        or app[80:112].partition(b"\0")[0] != product["project"].encode()
        or app[144:176].partition(b"\0")[0] != metadata["esp_idf_version"].encode()
    ):
        raise InvalidFirmwareBundle(
            "Application image identity does not match catalog metadata."
        )


def _validate_manifest(
    metadata: dict, manifest: dict, archive: zipfile.ZipFile
) -> None:
    manifest_fields = {
        "target": "target",
        "node_type": "node_type",
        "platform": "chip",
        "hardware_revision": "hardware_revision",
        "firmware_version": "firmware_version",
        "esp_idf_version": "esp_idf_version",
        "configuration_version": "configuration_version",
    }
    for metadata_field, manifest_field in manifest_fields.items():
        if manifest.get(manifest_field) != metadata[metadata_field]:
            raise InvalidFirmwareBundle(
                f"Metadata field {metadata_field} does not match firmware manifest."
            )
    if manifest.get("nvs_preserved") is not True:
        raise InvalidFirmwareBundle(
            "Firmware manifest must confirm that NVS is preserved."
        )
    components = manifest.get("flash_components")
    target_components = TARGET_FLASH_LAYOUTS.get(metadata["target"])
    if target_components is None:
        raise InvalidFirmwareBundle(
            "Firmware target is not supported by the Hub catalog."
        )
    if not isinstance(components, list) or len(components) != len(target_components):
        raise InvalidFirmwareBundle(
            "Firmware manifest has an invalid flash component list."
        )
    target = FIRMWARE_MAP["legacy_targets"].get(metadata["target"], metadata["target"])
    product = FIRMWARE_MAP["products"][FIRMWARE_MAP["targets"][target]["product"]]
    app_name = f"{product['project']}.bin"
    observed = set()
    for component in components:
        if not isinstance(component, dict):
            raise InvalidFirmwareBundle(
                "Firmware manifest contains an invalid flash component."
            )
        name = component.get("name")
        if (
            not isinstance(name, str)
            or name not in target_components
            or name in observed
        ):
            raise InvalidFirmwareBundle(
                "Firmware manifest contains an unsupported or duplicate component."
            )
        observed.add(name)
        if component.get("offset") != target_components[name]:
            raise InvalidFirmwareBundle(f"Unexpected flash offset for {name}.")
        if archive.getinfo(name).file_size > MAX_COMPONENT_BYTES:
            raise InvalidFirmwareBundle(
                f"Firmware component {name} exceeds the 32 MiB limit."
            )
        content = archive.read(name)
        if (
            component.get("size_bytes") != len(content)
            or component.get("sha256") != hashlib.sha256(content).hexdigest()
        ):
            raise InvalidFirmwareBundle(
                f"Firmware component integrity check failed for {name}."
            )
        if name == app_name:
            _validate_series_identity(metadata, content)
    if observed != set(target_components):
        raise InvalidFirmwareBundle(
            "Firmware manifest is missing a supported target component."
        )
