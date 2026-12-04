import hashlib
import io
import json
import os
import re
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import DeploymentAttempt, FirmwareCatalogEntry, utcnow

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
            Path(__file__).resolve().parents[2] / "docs/firmware-map/targets.json",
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
    if node_type == "ear":
        return "esp-ear.bin"
    return "esp-output.bin"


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


class FirmwareAlreadyExists(Exception):
    pass


class FirmwareNotFound(Exception):
    pass


class FirmwareNotRegistered(FirmwareNotFound):
    """Catalog entry exists as a candidate but the caller did not allow candidates."""


class FirmwareNotCompatible(Exception):
    pass


class FirmwareArtifactIntegrityError(Exception):
    pass


class FirmwarePlatformUnsupported(Exception):
    pass


class FirmwarePlatformUnverified(Exception):
    pass


class FirmwareDeploymentInProgress(Exception):
    pass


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
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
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
            if archive.testzip() is not None:
                raise InvalidFirmwareBundle(
                    "Firmware ZIP failed its CRC integrity check."
                )
            manifest = json.loads(archive.read("manifest.json"))
            if not isinstance(manifest, dict):
                raise InvalidFirmwareBundle(
                    "Firmware ZIP manifest must be a JSON object."
                )
            target_components = TARGET_FLASH_LAYOUTS.get(manifest.get("target"))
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
            _validate_manifest(metadata, manifest, archive)
    except (OSError, zipfile.BadZipFile, KeyError, json.JSONDecodeError) as exc:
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
        if name not in target_components or name in observed:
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


def create_candidate(
    db: Session,
    catalog_dir: Path,
    firmware_id: str,
    bundle: bytes,
    metadata_bytes: bytes,
) -> FirmwareCatalogEntry:
    metadata, digest = validate_upload(firmware_id, bundle, metadata_bytes)
    if db.get(FirmwareCatalogEntry, firmware_id) is not None:
        raise FirmwareAlreadyExists(
            f"Firmware ID {firmware_id} already exists in the catalog."
        )
    catalog_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = catalog_dir / f"{firmware_id}.zip"
    temporary = catalog_dir / f".{firmware_id}.{uuid.uuid4().hex}.upload"
    artifact_linked = False
    try:
        if destination.exists():
            raise FirmwareAlreadyExists(
                f"Firmware ID {firmware_id} already has a stored artifact."
            )
        descriptor = temporary.open("xb")
        with descriptor:
            descriptor.write(bundle)
        temporary.chmod(0o600)
        try:
            os.link(temporary, destination)
        except FileExistsError as exc:
            raise FirmwareAlreadyExists(
                f"Firmware ID {firmware_id} already has a stored artifact."
            ) from exc
        artifact_linked = True
        temporary.unlink()
        entry = FirmwareCatalogEntry(
            firmware_id=firmware_id,
            status="candidate",
            metadata_json=json.dumps(metadata, sort_keys=True),
            artifact_sha256=digest,
        )
        db.add(entry)
        db.commit()
        artifact_linked = False
        db.refresh(entry)
        return entry
    except Exception:
        db.rollback()
        if artifact_linked:
            destination.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
        raise


def list_entries(
    db: Session, catalog_dir: Path, include_candidates: bool
) -> list[dict]:
    query = db.query(FirmwareCatalogEntry)
    if not include_candidates:
        query = query.filter(FirmwareCatalogEntry.status == "registered")
    entries = query.order_by(FirmwareCatalogEntry.created_at.desc()).all()
    return [public_entry(entry, catalog_dir) for entry in entries]


def list_compatible_entries(
    db: Session,
    catalog_dir: Path,
    node_type: str,
    hardware_revision: str,
    include_candidates: bool = False,
) -> list[dict]:
    if not node_type or node_type == "unknown":
        return []
    registered = list_entries(db, catalog_dir, include_candidates=include_candidates)
    matches = [
        entry
        for entry in registered
        if entry["node_type"] == node_type
        and (
            entry["hardware_revision"] == "generic"
            or (
                hardware_revision
                and hardware_revision != "unknown"
                and entry["hardware_revision"] == hardware_revision
            )
        )
    ]
    return [
        {
            **entry,
            "compatibility": {
                "node_type": "matched",
                "hardware_revision": (
                    "generic" if entry["hardware_revision"] == "generic" else "matched"
                ),
                "hardware_reference": (
                    "firmware_declared_generic"
                    if entry["hardware_revision"] == "generic"
                    else "registered_device_record"
                ),
                "platform": "unknown",
            },
            "requires_platform_review": True,
        }
        for entry in matches
    ]


def require_device_compatibility(
    metadata: dict, node_type: str, hardware_revision: str
) -> None:
    if not node_type or node_type == "unknown":
        raise FirmwareNotCompatible(
            "The registered device is missing a known node type."
        )
    if metadata["node_type"] != node_type:
        raise FirmwareNotCompatible(
            "Firmware node_type does not match the registered device."
        )
    if metadata["hardware_revision"] != "generic" and (
        not hardware_revision
        or hardware_revision == "unknown"
        or metadata["hardware_revision"] != hardware_revision
    ):
        raise FirmwareNotCompatible(
            "Firmware hardware_revision does not match the registered device."
        )


def validate_selection(
    db: Session,
    catalog_dir: Path,
    device_id: str,
    firmware_id: str,
    node_type: str,
    hardware_revision: str,
    acknowledge_unverified_platform: bool,
    allow_candidate: bool = False,
) -> dict:
    entry = get_entry(db, catalog_dir, firmware_id, include_candidate=allow_candidate)
    metadata = json.loads(entry.metadata_json)
    require_device_compatibility(metadata, node_type, hardware_revision)
    if not acknowledge_unverified_platform:
        raise FirmwarePlatformUnverified(
            "The registered device has no verified chip platform; an administrator must "
            "explicitly acknowledge this compatibility limitation."
        )
    return {
        **public_entry(entry, catalog_dir),
        "device_id": device_id,
        "compatibility": {
            "node_type": "matched",
            "hardware_revision": (
                "generic" if metadata["hardware_revision"] == "generic" else "matched"
            ),
            "hardware_reference": (
                "firmware_declared_generic"
                if metadata["hardware_revision"] == "generic"
                else "registered_device_record"
            ),
            "platform": "unknown",
        },
        "acknowledged_unverified_platform": True,
        "selection_persisted": False,
        "flashing_started": False,
    }


def get_entry(
    db: Session,
    catalog_dir: Path,
    firmware_id: str,
    include_candidate: bool,
) -> FirmwareCatalogEntry:
    if not FIRMWARE_ID_PATTERN.fullmatch(firmware_id):
        raise FirmwareNotFound
    entry = db.get(FirmwareCatalogEntry, firmware_id)
    if entry is None:
        raise FirmwareNotFound
    if entry.status != "registered" and not include_candidate:
        raise FirmwareNotRegistered
    artifact = catalog_dir / f"{firmware_id}.zip"
    if not artifact.is_file():
        raise FirmwareNotFound
    return entry


def verify_artifact_integrity(entry: FirmwareCatalogEntry, catalog_dir: Path) -> None:
    artifact = catalog_dir / f"{entry.firmware_id}.zip"
    if not artifact.is_file():
        raise FirmwareNotFound
    with artifact.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != entry.artifact_sha256:
        raise FirmwareArtifactIntegrityError(
            f"Stored firmware artifact {entry.firmware_id} failed its SHA-256 integrity check."
        )


def get_flash_manifest(entry: FirmwareCatalogEntry, catalog_dir: Path) -> dict:
    metadata, manifest, _ = _read_validated_bundle(entry, catalog_dir)
    platform_key = metadata["platform"].lower().replace("-", "")
    chip_family = ESP_WEB_TOOLS_CHIP_FAMILIES.get(platform_key)
    if chip_family is None:
        raise FirmwarePlatformUnsupported(
            f"ESP Web Tools does not support firmware platform {metadata['platform']}."
        )
    return {
        "name": f"dBmap {metadata['node_type']}",
        "version": metadata["firmware_version"],
        "new_install_prompt_erase": True,
        "new_install_improv_wait_time": 0,
        "builds": [
            {
                "chipFamily": chip_family,
                "parts": [
                    {"path": component["name"], "offset": int(component["offset"], 16)}
                    for component in manifest["flash_components"]
                ],
            }
        ],
    }


def get_flash_image(
    entry: FirmwareCatalogEntry,
    catalog_dir: Path,
    component_name: str,
) -> tuple[bytes, str]:
    if not isinstance(component_name, str):
        raise FirmwareNotFound
    _, manifest, images = _read_validated_bundle(entry, catalog_dir)
    component = next(
        (
            item
            for item in manifest["flash_components"]
            if item["name"] == component_name
        ),
        None,
    )
    if component is None or component_name not in images:
        raise FirmwareNotFound
    return images[component_name], component["sha256"]


def _read_validated_bundle(
    entry: FirmwareCatalogEntry,
    catalog_dir: Path,
) -> tuple[dict, dict, dict[str, bytes]]:
    artifact = catalog_dir / f"{entry.firmware_id}.zip"
    if not artifact.is_file():
        raise FirmwareNotFound
    if artifact.stat().st_size > MAX_BUNDLE_BYTES:
        raise FirmwareArtifactIntegrityError(
            f"Stored firmware artifact {entry.firmware_id} exceeds the maximum bundle size."
        )
    bundle = artifact.read_bytes()
    try:
        metadata, digest = validate_upload(
            entry.firmware_id,
            bundle,
            entry.metadata_json.encode("utf-8"),
        )
    except InvalidFirmwareBundle as exc:
        raise FirmwareArtifactIntegrityError(
            f"Stored firmware artifact {entry.firmware_id} failed validation."
        ) from exc
    if digest != entry.artifact_sha256:
        raise FirmwareArtifactIntegrityError(
            f"Stored firmware artifact {entry.firmware_id} does not match its catalog checksum."
        )
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        images = {
            component["name"]: archive.read(component["name"])
            for component in manifest["flash_components"]
        }
    return metadata, manifest, images


def promote_entry(db: Session, catalog_dir: Path, firmware_id: str) -> dict:
    entry = get_entry(db, catalog_dir, firmware_id, include_candidate=True)
    entry.status = "registered"
    entry.registered_at = utcnow()
    db.commit()
    db.refresh(entry)
    return public_entry(entry, catalog_dir)


def return_to_candidate(db: Session, catalog_dir: Path, firmware_id: str) -> dict:
    entry = get_entry(db, catalog_dir, firmware_id, include_candidate=True)
    active_attempt = (
        db.query(DeploymentAttempt)
        .filter(
            DeploymentAttempt.firmware_id == firmware_id,
            DeploymentAttempt.status == "in_progress",
        )
        .first()
    )
    if active_attempt is not None:
        raise FirmwareDeploymentInProgress(
            "Firmware cannot be returned to candidate while a deployment attempt is in progress."
        )
    entry.status = "candidate"
    entry.registered_at = None
    db.commit()
    db.refresh(entry)
    return public_entry(entry, catalog_dir)


def delete_entry(db: Session, catalog_dir: Path, firmware_id: str) -> None:
    entry = get_entry(db, catalog_dir, firmware_id, include_candidate=True)
    artifact = catalog_dir / f"{firmware_id}.zip"
    entry.metadata_json = ""
    db.delete(entry)
    db.commit()
    artifact.unlink(missing_ok=True)


def public_entry(entry: FirmwareCatalogEntry, catalog_dir: Path) -> dict:
    artifact = catalog_dir / f"{entry.firmware_id}.zip"
    try:
        metadata = json.loads(entry.metadata_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Stored metadata for firmware {entry.firmware_id} is invalid."
        ) from exc
    return {
        **metadata,
        "status": entry.status,
        "uploaded_at": entry.created_at.isoformat(),
        "registered_at": entry.registered_at.isoformat()
        if entry.registered_at
        else None,
        "artifact_size_bytes": artifact.stat().st_size if artifact.is_file() else None,
    }
