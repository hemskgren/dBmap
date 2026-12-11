import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, Response
from pydantic import AwareDatetime
from sensor_platform.device_management import LifecycleBrokerCompensationError
from sensor_platform.security.instrumentation import note_audit, note_principal
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import (
    deployment_service,
    edge_status,
    firmware_catalog,
    group_service,
    identity_service,
    ownership_service,
    policy,
    regional_environment,
    service,
)
from app.config import settings
from app.db import get_db, lock_device_writes
from app.device_route import resolve_external_device_route
from app.ids import timing_safe_eq, token_hash
from app.models import DesiredState, Group, Node, User
from app.mqtt_listener import get_broker_metrics, is_connected
from app.mqtt_security import MqttSecurityError
from app.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ListOrder,
    PageResult,
)
from app.policy import PolicyUnavailable
from app.schemas import (
    BootstrapTokenResponse,
    CreateGroupBody,
    CreateNodeRequest,
    CreateNodeResponse,
    CreateUserBody,
    DeploymentAttemptCreateBody,
    DeploymentAttemptUpdateBody,
    DesiredStateBody,
    DeviceApiTokenResponse,
    DeviceDesiredFirmware,
    DeviceDetailView,
    DeviceListEnvelope,
    DeviceOwnerBody,
    DeviceOwnershipView,
    DeviceSummaryView,
    FirmwareSelectionBody,
    GroupListEnvelope,
    GroupMemberBody,
    GroupStatusBody,
    GroupView,
    HardwareRevisionBody,
    InstallationMetadataBody,
    LinkExternalIdentityBody,
    ManagementSourceBody,
    NodeLifecycleBody,
    NodeView,
    ObservationCountView,
    ObservationListEnvelope,
    OutputCommandBody,
    OutputCommandView,
    PaginationMeta,
    ProvisionRequest,
    ProvisionResponse,
    RegionalAssignmentImport,
    RegionalOwnerImport,
    RegistrationChipView,
    RegistrationIdentityView,
    UserListEnvelope,
    UserStatusBody,
    UserView,
)
from app.sp_security import record_rotation, security, track, track_configured

router = APIRouter()
FIRMWARE_CATALOG_DIR = Path(settings.firmware_catalog_dir)
MAX_BUNDLE_BYTES = firmware_catalog.MAX_BUNDLE_BYTES
MAX_METADATA_BYTES = firmware_catalog.MAX_METADATA_BYTES


@dataclass(frozen=True)
class Principal:
    subject_id: str
    role: str


_ACTOR_ID = re.compile(r"^[A-Za-z0-9_.:@-]{1,64}$")


def _lifecycle_actor(principal: Principal, originating_actor: str | None) -> str:
    """Keep the Local principal, and the Regional user when that call is proxied."""
    if principal.subject_id != "regional-service":
        return principal.subject_id
    if originating_actor and _ACTOR_ID.fullmatch(originating_actor):
        return f"regional-service:{originating_actor}"
    return "regional-service"


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "hub"}


def _authenticate(authorization: str | None) -> Principal:
    if authorization is not None:
        scheme, separator, token = authorization.partition(" ")
        if separator and scheme.lower() == "bearer":
            if (
                settings.regional_inbound_configured()
                and timing_safe_eq(token, settings.regional_token)
            ):
                return Principal(subject_id="regional-service", role="regional_service")
            if settings.admin_token and timing_safe_eq(token, settings.admin_token):
                return Principal(subject_id="local-admin", role="admin")
            if settings.viewer_token and timing_safe_eq(token, settings.viewer_token):
                return Principal(subject_id="local-viewer", role="viewer")
            note_audit(operation="hub.api", reason="credential_unrecognized", mechanism="bearer")
            raise HTTPException(status_code=401, detail="valid local access token required")
        note_audit(operation="hub.api", reason="credential_missing", mechanism="bearer")
    else:
        note_audit(operation="hub.api", reason="credential_missing", mechanism="bearer")
    raise HTTPException(status_code=401, detail="valid local access token required")


def require_policy(action: str, resource_type: str):
    def dependency(
        request: Request,
        authorization: str | None = Header(default=None),
        db: Session = Depends(get_db),
    ) -> Principal:
        principal = _authenticate(authorization)
        note_principal(principal.subject_id)
        track_configured(principal.subject_id)
        resource = {"type": resource_type}
        resource_id = (
            request.path_params.get("node_id") or request.path_params.get("device_id")
            or request.path_params.get("user_id")
        )
        if resource_id is None:
            resource_id = request.path_params.get("identity_id")
        if resource_id is not None:
            resource["id"] = resource_id
            if resource_type == "nodes":
                owner = ownership_service.get_current_owner(db, resource_id)
                resource["owner_id"] = owner[1] if owner else None
        decision_input = {
            "subject": {
                "id": principal.subject_id,
                "role": principal.role,
                "authenticated": True,
            },
            "action": action,
            "resource": resource,
            "context": {},
        }
        try:
            allowed = policy.evaluate(decision_input)
        except PolicyUnavailable as exc:
            security.note_policy_unavailable()
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not allowed:
            note_audit(operation="hub.api", reason="not_authorized", mechanism="bearer")
            raise HTTPException(status_code=403, detail="access denied by policy")
        return principal

    return dependency


@router.get("/api/v1/session")
def get_session(
    principal: Principal = Depends(require_policy("session.read", "session")),
) -> dict[str, str]:
    return {"role": principal.role}


@router.get("/api/v1/regional/integration")
def get_regional_integration(
    principal: Principal = Depends(require_policy("regional.integration.read", "regional_integration")),
) -> dict:
    return {
        "hub_id": settings.hub_id,
        "principal": principal.subject_id,
        "external_device_route": resolve_external_device_route(settings),
    }


def _pagination_meta(result: PageResult) -> PaginationMeta:
    return PaginationMeta(
        total_count=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
        order=result.order,
        snapshot_id=result.snapshot_id,
    )


def _list_query_page_size(
    page_size: int | None,
    limit: int | None = None,
) -> int:
    if page_size is not None:
        return page_size
    if limit is not None:
        return limit
    return DEFAULT_PAGE_SIZE


@router.get(
    "/api/v1/users",
    response_model=UserListEnvelope,
    dependencies=[Depends(require_policy("users.read", "users"))],
)
def list_users(
    page: int = Query(default=1, ge=1, description="1-based page index"),
    page_size: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Users per page (default 200, max 500)",
    ),
    order: ListOrder = Query(
        default="newest",
        description="newest = created_at DESC; oldest = ASC",
    ),
    snapshot_id: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Optional freeze boundary (SQLite rowid). Reuse pagination.snapshot_id "
            "from a prior page to avoid duplicates when new users are created."
        ),
    ),
    db: Session = Depends(get_db),
) -> UserListEnvelope:
    try:
        result = identity_service.list_users_page(
            db,
            page=page,
            page_size=_list_query_page_size(page_size),
            order=order,
            snapshot_id=snapshot_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return UserListEnvelope(pagination=_pagination_meta(result), items=result.items)


@router.post(
    "/api/v1/users",
    response_model=UserView,
    dependencies=[Depends(require_policy("users.create", "users"))],
)
def create_user(body: CreateUserBody, db: Session = Depends(get_db)) -> UserView:
    return identity_service.create_user(db, body.display_name)


@router.get(
    "/api/v1/users/{user_id}",
    response_model=UserView,
    dependencies=[Depends(require_policy("users.read", "users"))],
)
def get_user(user_id: str, db: Session = Depends(get_db)) -> UserView:
    try:
        return identity_service.get_user(db, user_id)
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="unknown user") from None


def _require_local_identity(identity: User | Group | None) -> None:
    if identity is not None and identity.identity_source == "regional":
        raise HTTPException(status_code=409, detail="Regional-managed identity is read-only")


@router.post(
    "/api/v1/identity-sync/owners",
)
def import_regional_owners(
    body: RegionalOwnerImport,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_policy("identities.import_regional", "users")),
) -> dict:
    if principal.role == "regional_service" and (
        body.clean or len(body.items) != 1 or body.items[0].status != "active"
    ):
        raise HTTPException(status_code=403, detail="Regional registration requires one active owner")
    if body.regional_hub_id != settings.regional_hub_id:
        raise HTTPException(status_code=409, detail="Regional identity source is not configured")
    if not body.dry_run and db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    seen = set()
    if body.clean:
        for item in body.items:
            key = (item.identity_type, str(item.identity_id))
            if item.regional_hub_id != body.regional_hub_id or key in seen:
                raise HTTPException(status_code=422, detail="invalid Regional owner inventory")
            seen.add(key)
        return identity_service.clean_regional_owners(
            db, body.regional_hub_id, seen, dry_run=body.dry_run,
        )
    changes = []
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    for item in body.items:
        if item.regional_hub_id != body.regional_hub_id:
            raise HTTPException(status_code=422, detail="owner source does not match the batch")
        identity_id = str(item.identity_id)
        key = (item.identity_type, identity_id)
        if key in seen:
            raise HTTPException(status_code=422, detail="duplicate owner identity")
        seen.add(key)
        model, name_field = (User, "display_name") if item.identity_type == "user" else (Group, "name")
        existing = db.get(model, identity_id)
        if existing is None:
            changes.append((model(**{
                ("user_id" if model is User else "group_id"): identity_id,
                "identity_source": "regional", "regional_hub_id": body.regional_hub_id,
            }), name_field, item))
            counts["created"] += 1
        elif existing.identity_source != "regional" or existing.regional_hub_id != body.regional_hub_id:
            raise HTTPException(status_code=409, detail=f"Identity conflict for {item.identity_type} {identity_id}")
        elif getattr(existing, name_field) == item.display_name and existing.status == item.status:
            counts["unchanged"] += 1
        else:
            changes.append((existing, name_field, item))
            counts["updated"] += 1
    if not body.dry_run:
        for record, field, item in changes:
            setattr(record, field, item.display_name)
            record.status = item.status
            db.add(record)
        db.commit()
    return {"dry_run": body.dry_run, **counts}


@router.post(
    "/api/v1/identity-sync/assignments",
    dependencies=[Depends(require_policy("ownership.import_regional", "nodes"))],
)
def import_regional_assignments(body: RegionalAssignmentImport, db: Session = Depends(get_db)) -> dict:
    if body.hub_id != settings.hub_id or body.regional_hub_id != settings.regional_hub_id:
        raise HTTPException(status_code=409, detail="Ownership inventory belongs to another Hub.")
    return ownership_service.import_regional_assignments(db, body)


@router.put(
    "/api/v1/users/{user_id}/status",
    response_model=UserView,
    dependencies=[Depends(require_policy("users.update_status", "users"))],
)
def put_user_status(
    user_id: str, body: UserStatusBody, db: Session = Depends(get_db)
) -> UserView:
    _require_local_identity(db.get(User, user_id))
    try:
        return identity_service.set_user_status(db, user_id, body.status)
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="unknown user") from None


@router.post(
    "/api/v1/users/{user_id}/identities",
    response_model=UserView,
    dependencies=[Depends(require_policy("users.identities.link", "users"))],
)
def link_user_identity(
    user_id: str,
    body: LinkExternalIdentityBody,
    db: Session = Depends(get_db),
) -> UserView:
    _require_local_identity(db.get(User, user_id))
    try:
        return identity_service.link_github_identity(db, user_id, body.provider_subject)
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="unknown user") from None
    except identity_service.IdentityConflict:
        raise HTTPException(
            status_code=409, detail="identity is already linked or disabled"
        ) from None


@router.put(
    "/api/v1/users/{user_id}/identities/{identity_id}/status",
    response_model=UserView,
    dependencies=[Depends(require_policy("users.identities.update_status", "users"))],
)
def put_identity_status(
    user_id: str,
    identity_id: str,
    body: UserStatusBody,
    db: Session = Depends(get_db),
) -> UserView:
    _require_local_identity(db.get(User, user_id))
    try:
        return identity_service.set_identity_status(
            db, user_id, identity_id, body.status
        )
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="unknown user identity") from None


@router.get(
    "/api/v1/groups",
    response_model=GroupListEnvelope,
    dependencies=[Depends(require_policy("groups.read", "groups"))],
)
def list_groups(
    page: int = Query(default=1, ge=1, description="1-based page index"),
    page_size: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Groups per page (default 200, max 500)",
    ),
    order: ListOrder = Query(
        default="newest",
        description="newest = created_at DESC; oldest = ASC",
    ),
    snapshot_id: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Optional freeze boundary (SQLite rowid). Reuse pagination.snapshot_id "
            "from a prior page to avoid duplicates when new groups are created."
        ),
    ),
    db: Session = Depends(get_db),
) -> GroupListEnvelope:
    try:
        result = group_service.list_groups_page(
            db,
            page=page,
            page_size=_list_query_page_size(page_size),
            order=order,
            snapshot_id=snapshot_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return GroupListEnvelope(pagination=_pagination_meta(result), items=result.items)


@router.post(
    "/api/v1/groups",
    response_model=GroupView,
    dependencies=[Depends(require_policy("groups.create", "groups"))],
)
def create_group(body: CreateGroupBody, db: Session = Depends(get_db)) -> GroupView:
    if body.owner_user_id is None:
        raise HTTPException(status_code=422, detail="owner_user_id is required")
    try:
        return group_service.create_group(
            db,
            body.name,
            body.owner_user_id,
            settings.group_creation_limit_per_user,
        )
    except group_service.InvalidGroupMember:
        raise HTTPException(
            status_code=404, detail="unknown or disabled owner user"
        ) from None
    except group_service.GroupCreationLimit:
        raise HTTPException(
            status_code=409, detail="group creation limit reached"
        ) from None


@router.put(
    "/api/v1/groups/{group_id}/members/{user_id}",
    response_model=GroupView,
    dependencies=[Depends(require_policy("groups.update", "groups"))],
)
def put_group_member(
    group_id: str,
    user_id: str,
    body: GroupMemberBody,
    db: Session = Depends(get_db),
) -> GroupView:
    _require_local_identity(db.get(Group, group_id))
    try:
        return group_service.set_member_role(db, group_id, user_id, body.role)
    except group_service.GroupNotFound:
        raise HTTPException(status_code=404, detail="unknown group") from None
    except group_service.InvalidGroupMember:
        raise HTTPException(
            status_code=404, detail="unknown or disabled user"
        ) from None
    except group_service.LastGroupOwner:
        raise HTTPException(
            status_code=409, detail="a group must have at least one owner"
        ) from None


@router.delete(
    "/api/v1/groups/{group_id}/members/{user_id}",
    response_model=GroupView,
    dependencies=[Depends(require_policy("groups.update", "groups"))],
)
def delete_group_member(
    group_id: str, user_id: str, db: Session = Depends(get_db)
) -> GroupView:
    _require_local_identity(db.get(Group, group_id))
    try:
        return group_service.remove_member(db, group_id, user_id)
    except group_service.GroupNotFound:
        raise HTTPException(status_code=404, detail="unknown group") from None
    except group_service.LastGroupOwner:
        raise HTTPException(
            status_code=409, detail="a group must have at least one owner"
        ) from None


@router.put(
    "/api/v1/groups/{group_id}/status",
    response_model=GroupView,
    dependencies=[Depends(require_policy("groups.update", "groups"))],
)
def put_group_status(
    group_id: str,
    body: GroupStatusBody,
    db: Session = Depends(get_db),
) -> GroupView:
    _require_local_identity(db.get(Group, group_id))
    try:
        return group_service.set_group_status(db, group_id, body.status)
    except group_service.GroupNotFound:
        raise HTTPException(status_code=404, detail="unknown group") from None


@router.get(
    "/api/v1/devices/",
    response_model=DeviceListEnvelope,
    dependencies=[Depends(require_policy("devices.list_summary", "device_summaries"))],
)
def list_devices(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, max_length=128),
    node_type: Literal["ear", "output"] | None = None,
    status: Literal["online", "offline", "unknown"] | None = None,
    lifecycle_state: Literal["active", "deactivated", "unknown"] | None = None,
    hub_id: str | None = Query(default=None, max_length=64),
    owner_id: UUID | None = None,
    db: Session = Depends(get_db),
) -> DeviceListEnvelope:
    result = service.list_devices_page(
        db, page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
        search=search, node_type=node_type, status=status, lifecycle_state=lifecycle_state,
        hub_id=hub_id, owner_id=str(owner_id) if owner_id is not None else None,
    )
    return DeviceListEnvelope(
        pagination=_pagination_meta(result),
        items=[
            DeviceSummaryView(
                device_id=node.node_id, hub_id=settings.hub_id,
                **node.model_dump(exclude={"node_id"}),
            )
            for node in result.items
        ],
    )


def _device_detail(node: NodeView) -> DeviceDetailView:
    return DeviceDetailView(
        device_id=node.node_id, hub_id=settings.hub_id, **node.model_dump(exclude={"node_id"}),
    )


@router.get("/api/v1/firmware/catalog")
def list_firmware_catalog(
    principal: Principal = Depends(
        require_policy("firmware.catalog.read", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> list[dict]:
    return firmware_catalog.list_entries(
        db,
        FIRMWARE_CATALOG_DIR,
        include_candidates=True,
    )


@router.get("/api/v1/firmware/catalog/{firmware_id}")
def get_firmware_metadata(
    firmware_id: str,
    principal: Principal = Depends(
        require_policy("firmware.catalog.read", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> dict:
    try:
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            firmware_id,
            include_candidate=True,
        )
        return firmware_catalog.public_entry(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="registered firmware not found"
        ) from None


@router.get("/api/v1/firmware/catalog/{firmware_id}/artifact")
def download_firmware_artifact(
    firmware_id: str,
    principal: Principal = Depends(
        require_policy("firmware.catalog.read", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> FileResponse:
    try:
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            firmware_id,
            include_candidate=True,
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="registered firmware not found"
        ) from None
    try:
        firmware_catalog.verify_artifact_integrity(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareArtifactIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return FileResponse(
        FIRMWARE_CATALOG_DIR / f"{entry.firmware_id}.zip",
        media_type="application/zip",
        filename=f"{entry.firmware_id}.zip",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/v1/firmware/catalog/{firmware_id}/flash-manifest")
def get_firmware_flash_manifest(
    firmware_id: str,
    allow_candidate: bool = Query(default=False),
    _: Principal = Depends(
        require_policy("firmware.deploy.flash.read", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> dict:
    try:
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            firmware_id,
            include_candidate=allow_candidate,
        )
        return firmware_catalog.get_flash_manifest(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="registered firmware not found"
        ) from None
    except firmware_catalog.FirmwareArtifactIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except firmware_catalog.FirmwarePlatformUnsupported as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/api/v1/firmware/catalog/{firmware_id}/flash-images/{component_name}")
def download_firmware_flash_image(
    firmware_id: str,
    component_name: str,
    allow_candidate: bool = Query(default=False),
    _: Principal = Depends(
        require_policy("firmware.deploy.flash.read", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> Response:
    try:
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            firmware_id,
            include_candidate=allow_candidate,
        )
        image, digest = firmware_catalog.get_flash_image(
            entry,
            FIRMWARE_CATALOG_DIR,
            component_name,
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="registered firmware image not found"
        ) from None
    except firmware_catalog.FirmwareArtifactIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return Response(
        content=image,
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Content-SHA256": digest,
        },
    )


@router.post("/api/v1/firmware/catalog", status_code=201)
async def upload_firmware_candidate(
    firmware: UploadFile = File(),
    metadata: UploadFile = File(),
    _: Principal = Depends(
        require_policy("firmware.catalog.upload", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> dict:
    bundle = await firmware.read(MAX_BUNDLE_BYTES + 1)
    metadata_bytes = await metadata.read(MAX_METADATA_BYTES + 1)
    if len(bundle) > MAX_BUNDLE_BYTES or len(metadata_bytes) > MAX_METADATA_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Firmware ZIP or metadata JSON exceeds the upload size limit.",
        )
    try:
        parsed_metadata = json.loads(metadata_bytes)
        firmware_id = (
            parsed_metadata.get("firmware_id")
            if isinstance(parsed_metadata, dict)
            else None
        )
        if not isinstance(firmware_id, str):
            raise firmware_catalog.InvalidFirmwareBundle(
                "Metadata must include a string firmware_id."
            )
        if (
            firmware.filename != f"{firmware_id}.zip"
            or metadata.filename != f"{firmware_id}.json"
        ):
            raise firmware_catalog.InvalidFirmwareBundle(
                "Firmware and metadata filenames must match metadata firmware_id."
            )
        entry = firmware_catalog.create_candidate(
            db,
            FIRMWARE_CATALOG_DIR,
            firmware_id,
            bundle,
            metadata_bytes,
        )
        return firmware_catalog.public_entry(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareAlreadyExists as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except firmware_catalog.InvalidFirmwareBundle as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(
            status_code=422, detail="Metadata sidecar must contain valid UTF-8 JSON."
        ) from None


@router.post("/api/v1/firmware/catalog/{firmware_id}/promote")
def promote_firmware_candidate(
    firmware_id: str,
    _: Principal = Depends(
        require_policy("firmware.catalog.promote", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return firmware_catalog.promote_entry(db, FIRMWARE_CATALOG_DIR, firmware_id)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="firmware candidate not found"
        ) from None


@router.post("/api/v1/firmware/catalog/{firmware_id}/unregister")
def return_firmware_to_candidate(
    firmware_id: str,
    _: Principal = Depends(
        require_policy("firmware.catalog.unpromote", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return firmware_catalog.return_to_candidate(
            db, FIRMWARE_CATALOG_DIR, firmware_id
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="firmware entry not found"
        ) from None
    except firmware_catalog.FirmwareDeploymentInProgress as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.delete("/api/v1/firmware/catalog/{firmware_id}", status_code=204)
def delete_firmware_entry(
    firmware_id: str,
    _: Principal = Depends(
        require_policy("firmware.catalog.delete", "firmware_catalog")
    ),
    db: Session = Depends(get_db),
) -> None:
    try:
        firmware_catalog.delete_entry(db, FIRMWARE_CATALOG_DIR, firmware_id)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="firmware entry not found"
        ) from None


@router.get("/api/v1/nodes/{node_id}/compatible-firmware")
def list_compatible_firmware(
    node_id: str,
    include_candidates: bool = Query(default=False),
    _: Principal = Depends(require_policy("firmware.deploy.select", "nodes")),
    db: Session = Depends(get_db),
) -> list[dict]:
    node = db.get(Node, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="unknown device") from None
    if node.lifecycle_state != "active":
        raise HTTPException(
            status_code=409, detail="firmware cannot be selected for an inactive device"
        )
    return firmware_catalog.list_compatible_entries(
        db,
        FIRMWARE_CATALOG_DIR,
        node.node_type,
        node.hardware_revision,
        include_candidates=include_candidates,
    )


@router.post("/api/v1/nodes/{node_id}/firmware-selection")
def validate_firmware_selection(
    node_id: str,
    body: FirmwareSelectionBody,
    _: Principal = Depends(require_policy("firmware.deploy.select", "nodes")),
    db: Session = Depends(get_db),
) -> dict:
    node = db.get(Node, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="unknown device") from None
    if node.lifecycle_state != "active":
        raise HTTPException(
            status_code=409, detail="firmware cannot be selected for an inactive device"
        )
    try:
        selection = firmware_catalog.validate_selection(
            db,
            FIRMWARE_CATALOG_DIR,
            node_id,
            body.firmware_id,
            node.node_type,
            node.hardware_revision,
            body.acknowledge_unverified_platform,
            allow_candidate=body.allow_candidate,
        )
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            body.firmware_id,
            include_candidate=body.allow_candidate,
        )
        metadata = json.loads(entry.metadata_json)
        service.set_desired_firmware(
            db,
            node_id,
            entry.firmware_id,
            str(metadata.get("firmware_version") or ""),
        )
        db.commit()
        return selection
    except firmware_catalog.FirmwareNotRegistered:
        raise HTTPException(
            status_code=404,
            detail=(
                "firmware is still a candidate; promote it first, or pass "
                "allow_candidate=true for an admin test selection"
            ),
        ) from None
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="registered firmware not found"
        ) from None
    except firmware_catalog.FirmwareNotCompatible as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except firmware_catalog.FirmwarePlatformUnverified as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/api/v1/nodes/{node_id}/deployment-attempts", status_code=201)
def start_deployment_attempt(
    node_id: str,
    body: DeploymentAttemptCreateBody,
    principal: Principal = Depends(
        require_policy("firmware.deploy.attempt.start", "nodes")
    ),
    db: Session = Depends(get_db),
) -> dict:
    node = db.get(Node, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="unknown device") from None
    if node.lifecycle_state != "active":
        raise HTTPException(
            status_code=409, detail="firmware cannot be deployed to an inactive device"
        )
    try:
        firmware_catalog.validate_selection(
            db,
            FIRMWARE_CATALOG_DIR,
            node_id,
            body.firmware_id,
            node.node_type,
            node.hardware_revision,
            body.acknowledge_unverified_platform,
            allow_candidate=body.allow_candidate,
        )
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            body.firmware_id,
            include_candidate=body.allow_candidate,
        )
        firmware_catalog.verify_artifact_integrity(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="registered firmware not found"
        ) from None
    except firmware_catalog.FirmwareNotCompatible as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except (
        firmware_catalog.FirmwareArtifactIntegrityError,
        firmware_catalog.FirmwarePlatformUnverified,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    metadata = json.loads(entry.metadata_json)
    try:
        service.set_desired_firmware(
            db,
            node_id,
            entry.firmware_id,
            str(metadata.get("firmware_version") or ""),
        )
        attempt = deployment_service.create_attempt(
            db=db,
            node_id=node_id,
            firmware_id=entry.firmware_id,
            firmware_version=metadata["firmware_version"],
            artifact_sha256=entry.artifact_sha256,
            initiated_by=principal.subject_id,
            flasher_version=body.flasher_version,
        )
    except deployment_service.AttemptAlreadyInProgress:
        raise HTTPException(
            status_code=409, detail="a deployment attempt is already in progress"
        ) from None
    return deployment_service.public_attempt(db, attempt)


@router.get("/api/v1/nodes/{node_id}/deployment-attempts")
def list_deployment_attempts(
    node_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    _: Principal = Depends(require_policy("firmware.deploy.attempt.read", "nodes")),
    db: Session = Depends(get_db),
) -> list[dict]:
    if db.get(Node, node_id) is None:
        raise HTTPException(status_code=404, detail="unknown device") from None
    attempts = deployment_service.list_attempts(db, node_id, limit)
    return [deployment_service.public_attempt(db, attempt) for attempt in attempts]


@router.get("/api/v1/nodes/{node_id}/deployment-attempts/{attempt_id}")
def get_deployment_attempt(
    node_id: str,
    attempt_id: str,
    _: Principal = Depends(require_policy("firmware.deploy.attempt.read", "nodes")),
    db: Session = Depends(get_db),
) -> dict:
    if db.get(Node, node_id) is None:
        raise HTTPException(status_code=404, detail="unknown device") from None
    try:
        attempt = deployment_service.get_attempt(db, node_id, attempt_id)
    except deployment_service.AttemptNotFound:
        raise HTTPException(
            status_code=404, detail="deployment attempt not found"
        ) from None
    return deployment_service.public_attempt(db, attempt)


@router.patch("/api/v1/nodes/{node_id}/deployment-attempts/{attempt_id}")
def update_deployment_attempt(
    node_id: str,
    attempt_id: str,
    body: DeploymentAttemptUpdateBody,
    _: Principal = Depends(require_policy("firmware.deploy.attempt.update", "nodes")),
    db: Session = Depends(get_db),
) -> dict:
    if db.get(Node, node_id) is None:
        raise HTTPException(status_code=404, detail="unknown device") from None
    try:
        attempt = deployment_service.update_attempt(
            db,
            node_id,
            attempt_id,
            body.status,
            body.stage,
            body.progress_percent,
            body.failure_code,
        )
    except deployment_service.AttemptNotFound:
        raise HTTPException(
            status_code=404, detail="deployment attempt not found"
        ) from None
    except deployment_service.AttemptAlreadyFinished:
        raise HTTPException(
            status_code=409, detail="deployment attempt is already complete"
        ) from None
    except deployment_service.AttemptProgressRegressed:
        raise HTTPException(
            status_code=409, detail="deployment progress cannot move backwards"
        ) from None
    return deployment_service.public_attempt(db, attempt)


def _hub_addresses() -> dict:
    external = resolve_external_device_route(settings)
    return {
        "local_hub_url": settings.local_hub_url(),
        "external_hub_url": None if external is None else external["https_url"],
        "local_mqtt": {
            "host": settings.local_mqtt_host,
            "port": settings.local_mqtt_port,
            "use_tls": True,
        },
        "external_mqtt": (
            None
            if external is None
            else {
                "host": external["mqtt_host"],
                "port": external["mqtt_port"],
                "use_tls": external["mqtt_use_tls"],
            }
        ),
    }


@router.get(
    "/api/v1/hub/status",
    dependencies=[Depends(require_policy("hub.status.read", "hub"))],
)
def get_hub_status(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    nodes = service.list_nodes(db)
    if settings.observations_owns_reports:
        from app import observations_client

        obs_summary = observations_client.summary()
        observation_count = obs_summary.get("observation_count")
        latest_observation_at = obs_summary.get("latest_observation_at")
    else:
        observation_count = service.count_observations(db)
        latest = service.latest_observation_received_at(db)
        latest_observation_at = latest.isoformat() if latest is not None else None
    if not settings.mqtt_enabled:
        mqtt_status = "disabled"
    else:
        mqtt_status = "online" if is_connected() else "offline"
    installation_completed_count = sum(node.installation is not None for node in nodes)
    return {
        "mode": "Local Hub",
        "hub_id": settings.hub_id,
        "regional_hub_id": settings.regional_hub_id or None,
        "regional_integration": settings.regional_integration_status(),
        "addresses": _hub_addresses(),
        "components": _hub_components(mqtt_status, edge_status.statuses()),
        "summary": {
            "device_count": len(nodes),
            "devices_by_type": dict(
                sorted(Counter(node.node_type for node in nodes).items())
            ),
            "devices_by_lifecycle": dict(
                sorted(Counter(node.lifecycle_state for node in nodes).items())
            ),
            "devices_by_availability": dict(
                sorted(Counter(node.availability for node in nodes).items())
            ),
            "online_device_count": sum(node.status == "online" for node in nodes),
            "installation_completed_count": installation_completed_count,
            "installation_incomplete_count": len(nodes) - installation_completed_count,
            "observation_count": observation_count,
            "latest_observation_at": latest_observation_at,
        },
    }


@router.get(
    "/api/v1/hub/environmental-context",
    dependencies=[Depends(require_policy("hub.status.read", "hub"))],
)
def get_hub_environmental_context(
    at: str | None = Query(
        default=None,
        description="Observation/event time (ISO-8601). Defaults to Hub now.",
    ),
    ensure: bool = Query(
        default=False,
        description="When true, refresh from Open-Meteo if the cache is missing or stale.",
    ),
    db: Session = Depends(get_db),
) -> dict:
    """Regional weather snapshot for analysis (informational; not association input)."""
    event_time = None
    if at is not None:
        try:
            event_time = datetime.fromisoformat(at)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="at must be an ISO-8601 timestamp"
            ) from exc
        if event_time.tzinfo is None or event_time.utcoffset() is None:
            raise HTTPException(
                status_code=422, detail="at must include a timezone"
            )
    return regional_environment.get_context_for_analysis(
        db, event_time, ensure=ensure
    )

@router.get(
    "/api/v1/hub/components/{component}/details",
    dependencies=[Depends(require_policy("hub.status.read", "hub"))],
)
def get_hub_component_details(component: str, db: Session = Depends(get_db)) -> dict:
    probed = edge_status.detail(component)
    if probed is not None:
        return probed
    if component == "hub-api":
        return {
            "service": "Hub API",
            "status": "online",
            "api_version": "v1",
            "listener": "HTTPS on port 8443 inside the Compose network",
            "browser_route": "HTTPS through Nginx",
        }
    if component == "opa":
        return policy.health_summary()
    if component == "mosquitto":
        return {
            "service": "Mosquitto broker",
            "status": "disabled"
            if not settings.mqtt_enabled
            else "online"
            if is_connected()
            else "offline",
            "connected": is_connected(),
            **get_broker_metrics(),
        }
    if component != "database":
        raise HTTPException(status_code=404, detail="unknown Hub component")

    bind = db.get_bind()
    details: dict = {
        "service": "Database",
        "status": "online",
        "engine": bind.dialect.name,
        "driver": bind.dialect.driver,
        "tables": [],
    }
    if bind.dialect.name == "sqlite":
        details["version"] = db.execute(text("SELECT sqlite_version()")).scalar_one()
        page_count = db.execute(text("PRAGMA page_count")).scalar_one()
        page_size = db.execute(text("PRAGMA page_size")).scalar_one()
        free_pages = db.execute(text("PRAGMA freelist_count")).scalar_one()
        details["allocated_size_bytes"] = page_count * page_size
        details["free_size_bytes"] = free_pages * page_size
        database_path = bind.url.database
        if database_path and database_path != ":memory:":
            try:
                details["file_size_bytes"] = Path(database_path).stat().st_size
            except OSError:
                details["file_size_bytes"] = None

    inspector = inspect(bind)
    for table_name in sorted(inspector.get_table_names()):
        quoted_name = bind.dialect.identifier_preparer.quote(table_name)
        row_count = db.execute(text(f"SELECT COUNT(*) FROM {quoted_name}")).scalar_one()
        details["tables"].append({"name": table_name, "rows": row_count})
    return details


def _hub_components(mqtt_status: str, edge: dict[str, str]) -> list[dict]:
    return [
        {
            "id": "nginx",
            "name": "Nginx",
            "status": edge["nginx"],
        },
        {
            "id": "web",
            "name": "Web",
            "status": edge["web"],
        },
        {
            "id": "hub-api",
            "name": "Hub API",
            "status": "online",
        },
        {
            "id": "database",
            "name": "Database",
            "status": "online",
        },
        {
            "id": "opa",
            "name": "Policy engine",
            "status": "online",
        },
        {
            "id": "mosquitto",
            "name": "MQTT broker",
            "status": mqtt_status,
        },
        {
            "id": "firmware-builder",
            "name": "Firmware builder",
            "status": edge["firmware-builder"],
        },
    ]


@router.post(
    "/api/v1/nodes",
    response_model=CreateNodeResponse,
)
def create_node(
    body: CreateNodeRequest,
    response: Response,
    idempotency_key: UUID | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_policy("nodes.create", "nodes")),
) -> CreateNodeResponse:
    response.headers["Cache-Control"] = "no-store"
    regional_hub_id = None
    registration_key = str(idempotency_key) if idempotency_key else None
    if principal.role == "regional_service":
        if (
            not settings.regional_hub_id or idempotency_key is None or not body.chip_mac
            or body.simulated or body.management_source != "regional" or not body.owner_type
            or body.replace_existing_chip_mac != bool(body.replaces_node_id)
        ):
            raise HTTPException(status_code=422, detail="invalid Regional device registration")
        regional_hub_id = settings.regional_hub_id
        registration_key = str(uuid5(NAMESPACE_URL, f"dbmap:{regional_hub_id}:{idempotency_key}"))
        if db.get_bind().dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        owner = db.get(User if body.owner_type == "user" else Group, body.owner_id)
        if (
            owner is None or owner.identity_source != "regional" or owner.status != "active"
            or owner.regional_hub_id != regional_hub_id
        ):
            raise HTTPException(status_code=409, detail="active Regional owner required")
    elif body.management_source != "local" or body.replaces_node_id is not None:
        raise HTTPException(status_code=422, detail="standalone registration creates Local-managed devices")
    try:
        if body.firmware_id:
            entry = firmware_catalog.get_entry(
                db,
                FIRMWARE_CATALOG_DIR,
                body.firmware_id,
                include_candidate=False,
            )
            metadata = firmware_catalog.public_entry(entry, FIRMWARE_CATALOG_DIR)
            if metadata["status"] != "registered":
                raise HTTPException(
                    status_code=422, detail="Select an approved firmware release."
                )
            if metadata["node_type"] != body.node_type:
                raise HTTPException(
                    status_code=422,
                    detail="Firmware is not supported for the selected device type.",
                )
            if (
                metadata["hardware_revision"] != "generic"
                and metadata["hardware_revision"] != body.hardware_revision
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Firmware is not supported for the selected hardware revision.",
                )
            body.desired_firmware_version = metadata["firmware_version"]
        return service.create_node(
            db, body, registration_key, regional_hub_id=regional_hub_id,
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=422,
            detail="Selected firmware is no longer available or approved.",
        ) from None
    except ownership_service.OwnershipTargetNotFound:
        db.rollback()
        raise HTTPException(
            status_code=404, detail="unknown or disabled owner"
        ) from None
    except ownership_service.InactiveOwner:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="disabled owners cannot own devices"
        ) from None
    except service.DuplicateRegistration as exc:
        if regional_hub_id:
            node = db.get(Node, exc.node_id)
            owner = ownership_service.get_current_owner(db, exc.node_id)
            if (
                node is None or node.regional_hub_id != regional_hub_id or node.management_source != "regional"
                or node.lifecycle_state != "active" or node.node_type != body.node_type
                or node.chip_mac != body.chip_mac or not owner or owner[:2] != (body.owner_type, body.owner_id)
            ):
                raise HTTPException(status_code=409, detail="Regional registration no longer matches this attempt") from None
            try:
                token = service.rotate_pending_bootstrap_token(db, exc.node_id)
            except service.BootstrapTokenRotationUnavailable as error:
                raise HTTPException(status_code=409, detail=str(error)) from None
            return CreateNodeResponse(node_id=exc.node_id, bootstrap_token=token, provisioning_state="pending")
        raise HTTPException(
            status_code=409,
            detail=f"registration already completed for this attempt as {exc.node_id}; bootstrap token cannot be recovered",
        ) from None
    except service.DuplicateChipMac as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"chip MAC {exc.chip_mac} is already registered as {exc.node_id}; "
                "use that device or confirm an intentional replacement"
            ),
        ) from None
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "Could not create the device because related Hub records still "
                "reference that identity. Retry registration or clear leftover "
                "ownership/registration rows for deleted nodes."
            ),
        ) from exc


@router.get(
    "/api/v1/nodes/by-chip-mac/{chip_mac}",
    response_model=NodeView | RegistrationChipView | RegistrationIdentityView,
)
def get_node_by_chip_mac(
    chip_mac: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_policy("nodes.lookup_chip", "nodes")),
    reported_node_id: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$"),
) -> NodeView | RegistrationChipView | RegistrationIdentityView:
    if reported_node_id is not None:
        if principal.role not in {"admin", "regional_service"}:
            raise HTTPException(status_code=403, detail="access denied by policy")
        try:
            return service.lookup_registration_identity(db, chip_mac, reported_node_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
    try:
        device = service.get_node_by_chip_mac(db, chip_mac)
        if principal.role == "regional_service":
            return RegistrationChipView.model_validate(device, from_attributes=True)
        return device
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown chip MAC") from None


@router.get(
    "/api/v1/devices/{device_id}",
    response_model=DeviceDetailView,
    dependencies=[Depends(require_policy("nodes.read_detail", "nodes"))],
)
def get_device(device_id: str, db: Session = Depends(get_db)) -> DeviceDetailView:
    try:
        return _device_detail(service.get_node(db, device_id))
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None


@router.delete(
    "/api/v1/nodes/{node_id}",
    status_code=204,
    dependencies=[Depends(require_policy("nodes.delete", "nodes"))],
)
def delete_node(node_id: str, db: Session = Depends(get_db)) -> Response:
    try:
        service.delete_node(db, node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.DeviceMustBeDeactivated:
        raise HTTPException(status_code=409, detail={
            "code": "device_must_be_deactivated",
            "message": "Deactivate the device before deleting it.",
        }) from None
    except MqttSecurityError as exc:
        raise HTTPException(status_code=503, detail="Could not remove device broker credentials. Retry deletion.") from exc
    return Response(status_code=204)


@router.post(
    "/api/v1/nodes/{node_id}/bootstrap-token",
    response_model=BootstrapTokenResponse,
    dependencies=[Depends(require_policy("nodes.bootstrap_token.rotate", "nodes"))],
)
def rotate_node_bootstrap_token(
    node_id: str,
    response: Response,
    db: Session = Depends(get_db),
) -> BootstrapTokenResponse:
    try:
        token = service.rotate_pending_bootstrap_token(db, node_id)
        record_rotation("bootstrap", token_hash(token))
        node = service.get_node(db, node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.BootstrapTokenRotationUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    response.headers["Cache-Control"] = "no-store"
    return BootstrapTokenResponse(
        node_id=node.node_id,
        bootstrap_token=token,
        provisioning_state=node.provisioning_state,
    )


@router.get(
    "/api/v1/nodes/{node_id}/ownership",
    response_model=DeviceOwnershipView,
    dependencies=[Depends(require_policy("nodes.read_ownership", "nodes"))],
)
def get_node_ownership(
    node_id: str, db: Session = Depends(get_db)
) -> DeviceOwnershipView:
    try:
        return ownership_service.get_ownership(db, node_id)
    except ownership_service.OwnershipTargetNotFound:
        raise HTTPException(status_code=404, detail="unknown node") from None


@router.put(
    "/api/v1/nodes/{node_id}/ownership",
    response_model=DeviceOwnershipView,
    dependencies=[Depends(require_policy("nodes.update_ownership", "nodes"))],
)
def put_node_ownership(
    node_id: str,
    body: DeviceOwnerBody,
    db: Session = Depends(get_db),
) -> DeviceOwnershipView:
    try:
        return ownership_service.set_owner(db, node_id, body.owner_type, body.owner_id)
    except ownership_service.RegionalOwnershipConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except ownership_service.OwnershipTargetNotFound:
        raise HTTPException(status_code=404, detail="unknown node or owner") from None
    except ownership_service.InactiveOwner:
        raise HTTPException(
            status_code=409, detail="disabled owners cannot own devices"
        ) from None


@router.put(
    "/api/v1/nodes/{node_id}/desired",
    response_model=NodeView,
    dependencies=[Depends(require_policy("nodes.update_desired", "nodes"))],
)
def put_desired(
    node_id: str, body: DesiredStateBody, db: Session = Depends(get_db)
) -> NodeView:
    try:
        return service.set_desired(db, node_id, body)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.DesiredFirmwareInconsistent as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.put(
    "/api/v1/nodes/{node_id}/management-source",
    response_model=NodeView,
    dependencies=[Depends(require_policy("nodes.update_management_source", "nodes"))],
)
def put_node_management_source(
    node_id: str, body: ManagementSourceBody, db: Session = Depends(get_db),
) -> NodeView:
    lock_device_writes(db)
    node = db.get(Node, node_id.upper())
    if node is None:
        raise HTTPException(status_code=404, detail="unknown node")
    if body.management_source == "regional" and not settings.regional_hub_id:
        raise HTTPException(status_code=409, detail="Regional Hub identity is not configured")
    if (body.management_source == "regional" and node.regional_hub_id
            and node.regional_hub_id != settings.regional_hub_id):
        raise HTTPException(status_code=409, detail="Device is associated with another Regional Hub")
    node.management_source = body.management_source
    node.regional_hub_id = settings.regional_hub_id if body.management_source == "regional" else None
    db.commit()
    return service.get_node(db, node_id)


@router.put(
    "/api/v1/devices/{device_id}/lifecycle",
    response_model=DeviceDetailView,
)
def put_node_lifecycle(
    device_id: str,
    body: NodeLifecycleBody,
    principal: Principal = Depends(require_policy("nodes.update_lifecycle", "nodes")),
    originating_actor: str | None = Header(default=None, alias="X-Dbmap-Actor"),
    db: Session = Depends(get_db),
) -> DeviceDetailView:
    try:
        node = service.set_node_lifecycle(
            db,
            device_id,
            body,
            actor=_lifecycle_actor(principal, originating_actor),
        )
        return _device_detail(node)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except LifecycleBrokerCompensationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MqttSecurityError as exc:
        if body.lifecycle_state == "active":
            detail = (
                "MQTT ACL restore failed; the node is active in Hub state but broker "
                "access remains suspended. Retry reactivation."
            )
        else:
            detail = "MQTT ACL suspension failed; the node remains active in Hub state."
        raise HTTPException(status_code=503, detail=detail) from exc


@router.put(
    "/api/v1/nodes/{node_id}/hardware-revision",
    response_model=NodeView,
    dependencies=[Depends(require_policy("nodes.update_hardware", "nodes"))],
)
def put_node_hardware_revision(
    node_id: str,
    body: HardwareRevisionBody,
    db: Session = Depends(get_db),
) -> NodeView:
    try:
        return service.set_hardware_revision(db, node_id, body.hardware_revision)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None


@router.put(
    "/api/v1/devices/{device_id}/installation",
    response_model=DeviceDetailView,
    dependencies=[Depends(require_policy("nodes.update_installation", "nodes"))],
)
def put_installation(
    device_id: str,
    body: InstallationMetadataBody,
    db: Session = Depends(get_db),
) -> DeviceDetailView:
    try:
        return _device_detail(service.set_installation(db, device_id, body))
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None


@router.post(
    "/api/v1/nodes/{node_id}/commands",
    response_model=OutputCommandView,
    dependencies=[Depends(require_policy("nodes.send_command", "nodes"))],
)
def post_node_command(
    node_id: str,
    body: OutputCommandBody,
    db: Session = Depends(get_db),
) -> OutputCommandView:
    try:
        return service.send_output_command(db, node_id, body)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.OutputCommandUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get(
    "/api/v1/observations/count",
    response_model=ObservationCountView,
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def count_observations(
    node_id: str | None = None,
    observation_id: str | None = None,
    db: Session = Depends(get_db),
) -> ObservationCountView:
    if settings.observations_owns_reports:
        raise HTTPException(status_code=404, detail="report API is owned by Observations")
    return ObservationCountView(
        total=service.count_observations(
            db, node_id, observation_id=observation_id
        ),
        unique_observations=service.count_unique_observations(
            db, node_id, observation_id=observation_id
        ),
    )


@router.get(
    "/api/v1/observations",
    response_model=ObservationListEnvelope,
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def list_observations(
    node_id: str | None = None,
    observation_id: str | None = None,
    page: int = Query(default=1, ge=1, description="1-based page index"),
    page_size: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Reports per page (default 200, max 500)",
    ),
    limit: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Deprecated alias for page_size",
    ),
    order: ListOrder = Query(
        default="newest",
        description="newest = received_time_utc DESC; oldest = ASC",
    ),
    snapshot_id: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Optional freeze boundary (Observation.id). Reuse pagination.snapshot_id "
            "from a prior page to avoid duplicates when new reports arrive."
        ),
    ),
    received_from: AwareDatetime | None = None,
    received_before: AwareDatetime | None = None,
    db: Session = Depends(get_db),
) -> ObservationListEnvelope:
    """List observation reports with a JSON pagination envelope."""
    if settings.observations_owns_reports:
        raise HTTPException(status_code=404, detail="report API is owned by Observations")
    try:
        result = service.list_observations_page(
            db,
            node_id,
            observation_id=observation_id,
            page=page,
            page_size=_list_query_page_size(page_size, limit),
            order=order,
            snapshot_id=snapshot_id,
            received_from=received_from,
            received_before=received_before,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ObservationListEnvelope(
        pagination=_pagination_meta(result),
        reports=result.items,
    )


def _device_api_token(authorization: str | None, operation: str) -> str:
    if authorization is None or not authorization.lower().startswith("bearer "):
        note_audit(operation=operation, reason="credential_missing", mechanism="bearer")
        raise HTTPException(status_code=401, detail="device API token required")
    token = authorization[7:].strip()
    if not token:
        note_audit(operation=operation, reason="credential_missing", mechanism="bearer")
        raise HTTPException(status_code=401, detail="device API token required")
    return token


@router.get("/api/v1/device/desired-firmware", response_model=DeviceDesiredFirmware)
def get_device_desired_firmware(
    response: Response,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> DeviceDesiredFirmware:
    """Device-scoped read. Identity comes from the device API token, not a path id or OPA role."""
    operation = "device.desired_firmware.read"
    token = _device_api_token(authorization, operation)
    try:
        node = service.node_for_device_api_token(db, token)
        track("device", token_hash(token))
    except service.DeviceAuthError as exc:
        note_audit(operation=operation, reason="credential_unrecognized", mechanism="bearer")
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except service.DeviceForbidden as exc:
        note_principal(getattr(exc, "node_id", None))
        note_audit(operation=operation, reason="not_authorized", mechanism="bearer")
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return service.device_desired_firmware(db, node)


@router.get("/api/v1/device/ota-image")
def get_device_ota_image(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Serve the Desired app binary (esp-output.bin or esp-ear.bin) for this node only."""
    operation = "device.ota_image.read"
    token = _device_api_token(authorization, operation)
    try:
        node = service.node_for_device_api_token(db, token)
        track("device", token_hash(token))
    except service.DeviceAuthError as exc:
        note_audit(
            operation=operation, reason="credential_unrecognized", mechanism="bearer"
        )
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except service.DeviceForbidden as exc:
        note_principal(getattr(exc, "node_id", None))
        note_audit(operation=operation, reason="not_authorized", mechanism="bearer")
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    desired = db.get(DesiredState, node.node_id)
    if desired is None or not desired.firmware_id:
        raise HTTPException(status_code=404, detail="desired firmware not set")

    app_bin = firmware_catalog.app_bin_name_for_node_type(node.node_type)
    try:
        entry = firmware_catalog.get_entry(
            db,
            FIRMWARE_CATALOG_DIR,
            desired.firmware_id,
            include_candidate=True,
        )
        firmware_catalog.require_device_compatibility(
            json.loads(entry.metadata_json), node.node_type, node.hardware_revision
        )
        catalog_version = service.catalog_entry_firmware_version(entry)
        if (
            desired.firmware_version
            and catalog_version
            and catalog_version != desired.firmware_version
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "desired firmware_version does not match the catalog entry for "
                    "firmware_id; select a catalog release before OTA"
                ),
            )
        image, digest = firmware_catalog.get_flash_image(
            entry,
            FIRMWARE_CATALOG_DIR,
            app_bin,
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(
            status_code=404, detail="desired firmware image not found"
        ) from None
    except (
        firmware_catalog.FirmwareArtifactIntegrityError,
        firmware_catalog.FirmwareNotCompatible,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    if len(image) > firmware_catalog.ESP_APP_OTA_SLOT_BYTES:
        raise HTTPException(
            status_code=409,
            detail=f"desired firmware image exceeds the {node.node_type} OTA slot",
        )

    return Response(
        content=image,
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Content-SHA256": digest,
        },
    )


@router.post(
    "/api/v1/nodes/{node_id}/device-api-token",
    response_model=DeviceApiTokenResponse,
    dependencies=[Depends(require_policy("nodes.device_api_token.rotate", "nodes"))],
)
def rotate_device_api_token(
    node_id: str, response: Response, db: Session = Depends(get_db)
) -> DeviceApiTokenResponse:
    try:
        body = service.rotate_device_api_token(db, node_id)
        record_rotation("device", token_hash(body.device_api_token))
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.DeviceCredentialUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    response.headers["Cache-Control"] = "no-store"
    return body


@router.post(
    "/api/v1/nodes/{node_id}/device-api-token/revoke",
    status_code=204,
    dependencies=[Depends(require_policy("nodes.device_api_token.revoke", "nodes"))],
)
def revoke_device_api_token(node_id: str, db: Session = Depends(get_db)) -> Response:
    try:
        service.revoke_device_api_token(db, node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.DeviceCredentialUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return Response(status_code=204)


@router.post(
    "/api/v1/nodes/{node_id}/recovery-provision",
    response_model=BootstrapTokenResponse,
    dependencies=[Depends(require_policy("nodes.recovery_provision.open", "nodes"))],
)
def open_recovery_provision(
    node_id: str, response: Response, db: Session = Depends(get_db)
) -> BootstrapTokenResponse:
    try:
        token = service.open_recovery_provision(db, node_id)
        node = service.get_node(db, node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown node") from None
    except service.DeviceCredentialUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    response.headers["Cache-Control"] = "no-store"
    return BootstrapTokenResponse(
        node_id=node.node_id,
        bootstrap_token=token,
        provisioning_state=node.provisioning_state,
    )


@router.post("/api/v1/provision", response_model=ProvisionResponse)
def provision(
    body: ProvisionRequest, response: Response, db: Session = Depends(get_db)
) -> ProvisionResponse:
    try:
        result = service.provision(db, body)
        track("bootstrap", token_hash(body.bootstrap_token))
    except service.AlreadyProvisioned as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MqttSecurityError as exc:
        raise HTTPException(
            status_code=503, detail="MQTT credential provisioning failed"
        ) from exc
    response.headers["Cache-Control"] = "no-store"
    return result
