import hashlib
import io
import json
import os
import uuid
import zipfile
from pathlib import Path

from sensor_platform.firmware.validation import (
    ESP_APP_OTA_SLOT_BYTES,
    ESP_OUTPUT_OTA_SLOT_BYTES,
    ESP_WEB_TOOLS_CHIP_FAMILIES,
    FIRMWARE_ID_PATTERN,
    MAX_BUNDLE_BYTES,
    MAX_METADATA_BYTES,
    InvalidFirmwareBundle,
    app_bin_name_for_node_type,
    validate_upload,
)
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import DeploymentAttempt, FirmwareCatalogEntry, utcnow
from app.pagination import (
    SQLITE_ROWID,
    compute_total_pages,
    max_sqlite_rowid,
    page_offset,
    resolve_snapshot_id,
)

__all__ = [
    "ESP_APP_OTA_SLOT_BYTES",
    "ESP_OUTPUT_OTA_SLOT_BYTES",
    "ESP_WEB_TOOLS_CHIP_FAMILIES",
    "FIRMWARE_ID_PATTERN",
    "MAX_BUNDLE_BYTES",
    "MAX_METADATA_BYTES",
    "InvalidFirmwareBundle",
    "app_bin_name_for_node_type",
    "validate_upload",
]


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


def list_entries_page(
    db: Session,
    catalog_dir: Path,
    *,
    page: int,
    page_size: int,
    order: str,
    snapshot_id: int | None,
    status: str | None,
    compatible_device: tuple[str, str] | None = None,
) -> dict:
    query = db.query(FirmwareCatalogEntry)
    snapshot = resolve_snapshot_id(
        snapshot_id, max_sqlite_rowid(db, FirmwareCatalogEntry)
    )
    if snapshot is not None:
        query = query.filter(SQLITE_ROWID <= snapshot)
    if compatible_device is not None:
        node_type, hardware_revision = compatible_device
        node_type_field = func.json_extract(FirmwareCatalogEntry.metadata_json, "$.node_type")
        hardware_field = func.json_extract(FirmwareCatalogEntry.metadata_json, "$.hardware_revision")
        supported_hardware = ["generic"]
        if hardware_revision and hardware_revision != "unknown":
            supported_hardware.append(hardware_revision)
        query = query.filter(
            node_type_field == node_type if node_type and node_type != "unknown" else False,
            hardware_field.in_(supported_hardware),
        )
    counts = {
        value: query.filter(FirmwareCatalogEntry.status == value).count()
        for value in ("registered", "candidate")
    }
    if status:
        query = query.filter(FirmwareCatalogEntry.status == status)
    total = query.count()
    columns = (FirmwareCatalogEntry.created_at, FirmwareCatalogEntry.firmware_id)
    ordering = [
        column.desc() if order == "newest" else column.asc() for column in columns
    ]
    rows = (
        query.order_by(*ordering)
        .offset(page_offset(page, page_size))
        .limit(page_size)
        .all()
    )
    return {
        "items": [public_entry(row, catalog_dir) for row in rows],
        "counts": counts,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "order": order,
            "snapshot_id": snapshot,
            "total_count": total,
            "total_pages": compute_total_pages(total, page_size),
        },
    }


def list_compatible_entries(
    db: Session, catalog_dir: Path, node_type: str, hardware_revision: str,
    include_candidates: bool = False, *, page: int, page_size: int,
    order: str, snapshot_id: int | None,
) -> dict:
    result = list_entries_page(
        db, catalog_dir, page=page, page_size=page_size, order=order,
        snapshot_id=snapshot_id, status=None if include_candidates else "registered",
        compatible_device=(node_type, hardware_revision),
    )
    for entry in result["items"]:
        generic = entry["hardware_revision"] == "generic"
        entry["compatibility"] = {
            "node_type": "matched",
            "hardware_revision": "generic" if generic else "matched",
            "hardware_reference": "firmware_declared_generic" if generic else "registered_device_record",
            "platform": "unknown",
        }
        entry["requires_platform_review"] = True
    return result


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
