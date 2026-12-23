import hashlib
import hmac
import json
import logging
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)
from sensor_platform.device_management import InstallationMetadataBody
from sensor_platform.device_pool import (
    DeviceIdPoolCreate,
    DeviceIdPoolUpdate,
    PoolRange,
    pool_range_overlaps,
)
from sensor_platform.security.instrumentation import note_audit, note_principal
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import firmware_catalog, group_service, identity_service
from app.config import settings
from app.db import get_db
from app.local_hub_client import (
    LocalHubClient,
    LocalHubConnectionError,
    validate_external_device_route,
)
from app.local_hub_endpoint import mqtt_endpoint_text
from app.models import (
    DeploymentAttempt,
    Device,
    DeviceIdPool,
    DeviceOwnership,
    Group,
    GroupMembership,
    LocalHub,
    RegistrationRequest,
    SyncBatch,
    USBRegistrationAttempt,
    User,
    utcnow,
)
from app.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ListOrder,
    list_rows_page,
    search_filter,
)
from app.security import (
    authenticate_password,
    create_session,
    enrollment_identity,
    issue_hub_credential,
    resolve_session,
    revoke_session,
    token_digest,
)
from app.sp_security import record_peer_generation, security, track, track_enrollment

log = logging.getLogger(__name__)
router = APIRouter()
FIRMWARE_CATALOG_DIR = Path(settings.firmware_catalog_dir)
MAX_BUNDLE_BYTES = firmware_catalog.MAX_BUNDLE_BYTES
MAX_METADATA_BYTES = firmware_catalog.MAX_METADATA_BYTES


@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str | None
    role: str
    group_ids: tuple[str, ...]
    editable_group_ids: tuple[str, ...]


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class CreateUserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=128)

    @field_validator("display_name")
    @classmethod
    def normalize_user_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("display_name must not be blank")
        return normalized


class UserStatusBody(BaseModel):
    status: Literal["active", "disabled"]


class LinkIdentityBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["github"]
    provider_subject: str = Field(pattern=r"^[0-9]{1,32}$")


class LocalHubCreate(BaseModel):
    """Identity of a Local Hub. Public device connectivity is discovered later."""

    model_config = ConfigDict(extra="forbid")

    hub_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must not be blank")
        return normalized


class LocalHubUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must not be blank")
        return normalized


class GroupCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    owner_user_id: str | None = Field(default=None, min_length=1, max_length=36)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must not be blank")
        return normalized


class MembershipBody(BaseModel):
    role: Literal["owner", "member", "viewer"]


class GroupStatusBody(BaseModel):
    status: Literal["active", "disabled"]


class DeviceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    chip_mac: str | None = Field(default=None, pattern=r"^[0-9a-f]{12}$")

    node_type: Literal["ear", "output"]
    hub_id: str = Field(min_length=1, max_length=64)
    owner_type: Literal["user", "group"]
    owner_id: str = Field(min_length=1, max_length=36)
    regional_labels: list[str] = Field(default_factory=list, max_length=32)
    member_reference_url: HttpUrl | None = None
    admin_reference_url: HttpUrl | None = None


class USBDeviceRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: UUID
    hub_id: str = Field(min_length=1, max_length=64)
    node_type: Literal["ear", "output"]
    owner_type: Literal["user", "group"]
    owner_id: UUID
    chip_mac: str = Field(pattern=r"^[0-9a-f]{12}$")
    chip_variant: str = Field(min_length=1, max_length=128)
    chip_family: str = Field(min_length=1, max_length=32)
    firmware_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    replaces_node_id: str | None = Field(default=None, min_length=1, max_length=64)
    reported_node_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    reported_hub_id: str | None = Field(default=None, max_length=64)
    confirm_missing_identity: bool = False
    confirm_unknown_hub: bool = False


class DeviceMetadataBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hub_id: str | None = Field(default=None, min_length=1, max_length=64)
    owner_type: Literal["user", "group"] | None = None
    owner_id: str | None = None
    regional_labels: list[str] | None = Field(default=None, max_length=32)
    member_reference_url: HttpUrl | None = None
    admin_reference_url: HttpUrl | None = None

    @model_validator(mode="after")
    def owner_pair(self):
        if (self.owner_type is None) != (self.owner_id is None):
            raise ValueError("owner_type and owner_id must be provided together")
        return self


class DeviceLifecycleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lifecycle_state: Literal["active", "deactivated"]


class DeviceInstallationBody(InstallationMetadataBody):
    model_config = ConfigDict(extra="forbid")

    height_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    height_accuracy_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class InstallationInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    floor: int | None = None
    height_m: float | None = Field(default=None, ge=-1000, le=10000)
    height_accuracy_m: float | None = Field(default=None, ge=0, le=10000)
    mount_type: str | None = Field(default=None, max_length=64)
    environment: str | None = Field(default=None, max_length=64)
    orientation_deg: float | None = Field(default=None, ge=0, lt=360)


class AvailabilityWindowSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    percent: float | None = Field(ge=0, le=100)
    state_summary: Literal["unknown", "available", "degraded", "unavailable"]
    score_ready: bool
    excluded_seconds: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=64)
    explanation: str | None = Field(default=None, max_length=400)


AvailabilityWindow = Literal["24h", "7d", "30d"]


class DeviceSync(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=128)

    management_source: Literal["regional"] = "regional"
    regional_hub_id: str | None = Field(default=None, min_length=1, max_length=64)
    local_device_id: str = Field(min_length=1, max_length=64)
    source_revision: int = Field(ge=1)
    source_updated_at: AwareDatetime
    node_type: Literal["ear", "output"]
    local_status: Literal["online", "offline", "unknown"]
    health: Literal["healthy", "degraded", "unhealthy", "unknown"]
    availability: Literal["available", "degraded", "unavailable", "unobserved"]
    lifecycle_state: Literal["active", "deactivated", "unknown"]
    provisioning_state: str = Field(max_length=32)
    firmware_version: str | None = Field(default=None, max_length=64)
    last_seen_at: AwareDatetime | None = None
    installation: InstallationInfo | None = None
    availability_windows: dict[AvailabilityWindow, AvailabilityWindowSummary] | None = None


class DeviceConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_device_id: str = Field(min_length=1, max_length=64)
    source_revision: int = Field(ge=1)
    confirmed_at: AwareDatetime


class RegistrationAcknowledgment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    outcome: Literal["accepted", "rejected"]
    local_device_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def accepted_has_device(self):
        if self.outcome == "accepted" and not self.local_device_id:
            raise ValueError("accepted registration acknowledgment requires local_device_id")
        return self


class SyncBatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol_version: Literal[1] = 1
    batch_id: UUID
    full_snapshot: bool = False
    devices: list[DeviceSync] = Field(default_factory=list, max_length=500)
    confirmations: list[DeviceConfirmation] = Field(default_factory=list, max_length=500)
    acknowledgments: list[RegistrationAcknowledgment] = Field(
        default_factory=list, max_length=500
    )


def _group_ids(db: Session, user_id: str, *, editable: bool = False) -> tuple[str, ...]:
    statement = select(GroupMembership.group_id).where(
        GroupMembership.user_id == user_id,
        GroupMembership.valid_to.is_(None),
    )
    if editable:
        statement = statement.where(GroupMembership.role.in_(("owner", "member")))
    return tuple(db.scalars(statement).all())


def _same_secret(presented: str, configured: str) -> bool:
    if not configured or len(presented) != len(configured):
        return False
    return hmac.compare_digest(presented, configured)


def _api_credential_principal(token: str) -> Principal | None:
    """Static API bearer tokens. They are not Regional login sessions."""
    if _same_secret(token, settings.admin_token):
        return Principal(
            user_id="regional-admin",
            username=None,
            role="admin",
            group_ids=(),
            editable_group_ids=(),
        )
    if _same_secret(token, settings.viewer_token):
        return Principal(
            user_id="regional-viewer",
            username=None,
            role="viewer",
            group_ids=(),
            editable_group_ids=(),
        )
    return None


def require_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        note_audit(operation="session.access", reason="credential_missing", mechanism="session")
        raise HTTPException(status_code=401, detail="Regional access token required")
    token = authorization[7:].strip()
    api_principal = _api_credential_principal(token)
    if api_principal is not None:
        note_principal(api_principal.user_id)
        track("api", hashlib.sha256(token.encode()).hexdigest())
        return api_principal
    user = resolve_session(db, token)
    if user is None:
        note_audit(operation="session.access", reason="credential_unrecognized", mechanism="session")
        raise HTTPException(status_code=401, detail="invalid or expired Regional session")
    note_principal(user.user_id)
    track("session", token_digest(token))
    return Principal(
        user_id=user.user_id,
        username=user.username,
        role=user.role,
        group_ids=_group_ids(db, user.user_id),
        editable_group_ids=_group_ids(db, user.user_id, editable=True),
    )


def _policy_decision(
    principal: Principal, action: str, resource: dict, context: dict | None = None
) -> bool:
    endpoint = urlsplit(settings.opa_decision_url)
    if endpoint.scheme != "https" or not endpoint.hostname:
        raise HTTPException(status_code=503, detail="Regional OPA endpoint must use HTTPS")
    payload = {
        "input": {
            "subject": {
                "id": principal.user_id,
                "role": principal.role,
                "groups": list(principal.group_ids),
                "editable_groups": list(principal.editable_group_ids),
                "authenticated": True,
            },
            "action": action,
            "resource": resource,
            "context": context or {},
        }
    }
    request = urllib.request.Request(
        settings.opa_decision_url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request,
            context=ssl.create_default_context(cafile=settings.opa_ca_file),
            timeout=settings.opa_timeout_s,
        ) as response:
            body = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, ValueError) as exc:
        log.error("Regional OPA decision unavailable", exc_info=exc)
        security.note_policy_unavailable()
        raise HTTPException(status_code=503, detail="Regional authorization unavailable") from exc
    decision = body.get("result") if isinstance(body, dict) else None
    if not isinstance(decision, bool):
        security.note_policy_unavailable()
        raise HTTPException(status_code=503, detail="Regional OPA returned no decision")
    return decision


def _require_action(
    principal: Principal,
    action: str,
    resource: dict,
    context: dict | None = None,
) -> None:
    if not _policy_decision(principal, action, resource, context):
        note_audit(operation="regional.api", reason="not_authorized", mechanism="session")
        raise HTTPException(status_code=403, detail="access denied by policy")


def _owner(db: Session, device_id: str) -> tuple[str, str] | None:
    assignment = db.scalar(
        select(DeviceOwnership).where(
            DeviceOwnership.device_id == device_id,
            DeviceOwnership.valid_to.is_(None),
        )
    )
    if assignment is None:
        return None
    return (
        ("user", assignment.owner_user_id)
        if assignment.owner_type == "user"
        else ("group", assignment.owner_group_id)
    )


def _device_resource(db: Session, device: Device) -> dict:
    owner = _owner(db, device.device_id)
    return {
        "type": "device",
        "id": device.device_id,
        "owner_type": owner[0] if owner else None,
        "owner_id": owner[1] if owner else None,
    }


def _owner_name(db: Session, owner_type: str | None, owner_id: str | None) -> str | None:
    if owner_id is None:
        return None
    if owner_type == "user":
        user = db.get(User, owner_id)
        return user.display_name if user else None
    group = db.get(Group, owner_id)
    return group.name if group else None


def _device_view(
    db: Session, device: Device, principal: Principal, *, include_history: bool = False
) -> dict:
    resource = _device_resource(db, device)
    _require_action(principal, "device.read", resource)
    hub = db.get(LocalHub, device.hub_id)
    result = {
        "device_id": device.device_id,
        "management_source": device.management_source,
        "regional_hub_id": device.regional_hub_id,
        "local_device_id": device.local_device_id,
        "display_name": device.display_name or device.local_device_id,
        "node_type": device.node_type,
        "hub_id": device.hub_id,
        "hub_name": hub.name if hub else None,
        "registration_state": device.registration_state,
        "regional_labels": json.loads(device.regional_labels_json),
        "source_revision": device.source_revision,
        "sync_state": _sync_state(device),
        "source_updated_at": _iso(device.source_updated_at),
        "last_confirmed_at": _iso(device.last_confirmed_at),
        "sync_received_at": _iso(device.sync_received_at),
        "status": device.local_status,
        "health": device.health,
        "availability": device.availability,
        "lifecycle_state": device.lifecycle_state,
        "provisioning_state": device.provisioning_state,
        "firmware_version": device.firmware_version,
        "last_seen_at": _iso(device.last_seen_at),
        "installation": json.loads(device.installation_json)
        if device.installation_json
        else None,
        "owner_type": resource["owner_type"],
        "owner_id": resource["owner_id"],
        "owner_name": _owner_name(db, resource["owner_type"], resource["owner_id"]),
        "member_reference_url": None,
    }
    if _policy_decision(principal, "device.member_reference.read", resource):
        result["member_reference_url"] = device.member_reference_url
    if _policy_decision(principal, "device.admin_reference.read", resource):
        result["admin_reference_url"] = device.admin_reference_url
    if include_history:
        result["availability_windows"] = json.loads(device.availability_windows_json or "{}")
        result["can_manage"] = _policy_decision(principal, "device.metadata.update", resource)
        result["assignment_history"] = []
        assignments = db.scalars(
            select(DeviceOwnership)
            .where(DeviceOwnership.device_id == device.device_id)
            .order_by(DeviceOwnership.valid_from.desc(), DeviceOwnership.assignment_id.desc())
        )
        for assignment in assignments:
            owner_id = assignment.owner_user_id or assignment.owner_group_id
            result["assignment_history"].append({
                "owner_type": assignment.owner_type,
                "owner_id": owner_id,
                "owner_name": _owner_name(db, assignment.owner_type, owner_id),
                "valid_from": _iso(assignment.valid_from),
                "valid_to": _iso(assignment.valid_to),
            })
    return result


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _sync_state(device: Device) -> str:
    if device.last_confirmed_at is None:
        return "unobserved"
    age = (datetime.now(UTC) - (
        device.last_confirmed_at
        if device.last_confirmed_at.tzinfo
        else device.last_confirmed_at.replace(tzinfo=UTC)
    )).total_seconds()
    return "stale" if age > settings.sync_stale_after_s else "confirmed"


def _user_view(user: User) -> dict:
    identities = sorted(
        user.external_identities,
        key=lambda identity: (identity.provider, identity.identity_id),
    )
    return {
        "user_id": user.user_id,
        "identity_source": user.identity_source,
        "regional_hub_id": user.regional_hub_id,
        "username": user.username,
        "login_capability": "username_password" if user.login_enabled else "none",
        "display_name": user.display_name,
        "role": user.role,
        "status": user.status,
        "created_at": _iso(user.created_at),
        "updated_at": _iso(user.updated_at),
        "external_identities": [
            {
                "identity_id": identity.identity_id,
                "provider": identity.provider,
                "provider_subject": identity.provider_subject,
                "status": identity.status,
                "created_at": _iso(identity.created_at),
                "last_authenticated_at": _iso(identity.last_authenticated_at),
            }
            for identity in identities
        ],
    }


def _group_view(
    db: Session,
    group: Group,
    member_count: int | None = None,
    members: list[dict] | None = None,
) -> dict:
    if member_count is None:
        member_count = db.scalar(
            select(func.count())
            .select_from(GroupMembership)
            .where(
                GroupMembership.group_id == group.group_id,
                GroupMembership.valid_to.is_(None),
            )
        )
    return {
        "group_id": group.group_id,
        "identity_source": group.identity_source,
        "regional_hub_id": group.regional_hub_id,
        "name": group.name,
        "status": group.status,
        "created_by_user_id": group.created_by_user_id,
        "created_at": _iso(group.created_at),
        "updated_at": _iso(group.updated_at),
        "member_count": member_count or 0,
        "members": members or [],
    }


def _route_state(hub: LocalHub) -> str:
    has_cache = bool(hub.https_url or hub.mqtt_host or hub.mqtt_port is not None)
    if hub.route_verified_at is not None and hub.route_last_error:
        return "stale"
    if hub.route_verified_at is not None:
        return "verified"
    if has_cache:
        return "unverified"
    return "not_configured"


def _hub_view(hub: LocalHub) -> dict:
    return {
        "hub_id": hub.hub_id,
        "name": hub.name,
        "https_url": hub.https_url,
        "mqtt_host": hub.mqtt_host,
        "mqtt_port": hub.mqtt_port,
        "mqtt_endpoint": mqtt_endpoint_text(hub.mqtt_host, hub.mqtt_port),
        "mqtt_profile": "external",
        "mqtt_use_tls": None if hub.mqtt_use_tls is None else bool(hub.mqtt_use_tls),
        "configuration_source": "Local Hub",
        "route_state": _route_state(hub),
        "route_verified_at": _iso(hub.route_verified_at),
        "route_last_checked_at": _iso(hub.route_last_checked_at),
        "route_last_error": hub.route_last_error,
        "status": hub.status,
        "last_sync_at": _iso(hub.last_sync_at),
    }


_ROUTE_MESSAGES = {
    "not_configured": (
        "This Local Hub has no public device route. Set its public HTTPS URL, "
        "MQTT hostname, MQTT port, and MQTT TLS, then refresh the route."
    ),
    "invalid_https": "The Local Hub public Device HTTPS URL is missing or invalid.",
    "embedded_port": "The Local Hub MQTT hostname must not include a port.",
    "lan_host": "The Local Hub public route cannot use the .local namespace.",
    "invalid_port": "The Local Hub MQTT port is missing or invalid.",
    "tls_disabled": "The Local Hub public MQTT route must use TLS.",
    "invalid": "The Local Hub returned an invalid public device route.",
    "identity": "The Local Hub identity could not be verified.",
    "unreachable": "The Local Hub could not be reached. Check the Hub-to-Hub API connection and try again.",
}
_ROUTE_VALIDATION = {
    "not_configured",
    "invalid_https",
    "embedded_port",
    "lan_host",
    "invalid_port",
    "tls_disabled",
    "invalid",
}


def _route_message(exc: LocalHubConnectionError) -> str:
    if exc.code == "http" and exc.status:
        return f"The Local Hub rejected the public device route request (HTTP {exc.status})."
    return _ROUTE_MESSAGES.get(exc.code, _ROUTE_MESSAGES["unreachable"])


def _community_route_message(hub: LocalHub, exc: LocalHubConnectionError) -> str:
    """Member-facing registration failure. No configuration instructions."""
    if exc.code in _ROUTE_VALIDATION:
        return (
            f"Device registration unavailable. Hub {hub.hub_id} is not currently "
            "configured to accept external devices. Please contact the Hub "
            "administrator and try again later."
        )
    return f"Hub {hub.hub_id} is temporarily unavailable. Please try again later."


def _route_detail(hub: LocalHub, exc: LocalHubConnectionError, audience: str) -> str:
    if audience == "admin":
        return _route_message(exc)
    return _community_route_message(hub, exc)


def _record_route_failure(db: Session, hub: LocalHub, exc: LocalHubConnectionError) -> None:
    hub.route_last_checked_at = datetime.now(UTC)
    hub.route_last_error = _route_message(exc)[:240]
    db.commit()


def _discover_device_route(db: Session, hub: LocalHub, *, audience: str = "admin") -> dict:
    """Fetch the live public route and update only the route cache.

    Cached route state never authorizes a registration. A failure keeps the last
    verified endpoint values. Device sync, the display name, and the Hub-to-Hub
    credential are left unchanged. Administrators receive the technical reason;
    other callers receive a community message.
    """
    try:
        discovered = validate_external_device_route(
            LocalHubClient(hub.hub_id).external_device_route()
        )
    except LocalHubConnectionError as exc:
        _record_route_failure(db, hub, exc)
        status = 422 if exc.code in _ROUTE_VALIDATION else 502
        raise HTTPException(status_code=status, detail=_route_detail(hub, exc, audience)) from None
    checked_at = datetime.now(UTC)
    hub.https_url = discovered["https_url"]
    hub.mqtt_host = discovered["mqtt_host"]
    hub.mqtt_port = discovered["mqtt_port"]
    hub.mqtt_use_tls = 1
    hub.route_verified_at = checked_at
    hub.route_last_checked_at = checked_at
    hub.route_last_error = None
    db.commit()
    return {
        "hub_id": hub.hub_id,
        "hub_url": discovered["https_url"],
        "mqtt_profile": "external",
        "mqtt_host": discovered["mqtt_host"],
        "mqtt_port": discovered["mqtt_port"],
    }


def _hub_delete_blockers(db: Session, hub_id: str) -> list[str]:
    blockers = []
    device_count = db.scalar(
        select(func.count()).select_from(Device).where(Device.hub_id == hub_id)
    ) or 0
    if device_count:
        blockers.append(f"{device_count} device registration(s)")
    request_count = db.scalar(
        select(func.count()).select_from(RegistrationRequest).where(RegistrationRequest.hub_id == hub_id)
    ) or 0
    if request_count:
        blockers.append(f"{request_count} registration request(s)")
    attempt_count = db.scalar(
        select(func.count()).select_from(USBRegistrationAttempt).where(
            USBRegistrationAttempt.hub_id == hub_id
        )
    ) or 0
    if attempt_count:
        blockers.append(f"{attempt_count} USB registration attempt(s)")
    pool_count = db.scalar(
        select(func.count()).select_from(DeviceIdPool).where(DeviceIdPool.hub_id == hub_id)
    ) or 0
    if pool_count:
        blockers.append(f"{pool_count} device ID pool(s)")
    return blockers


@router.get("/api/v1/local-hubs/{hub_id}/connection")
def verify_local_hub_connection(
    hub_id: str, principal: Principal = Depends(require_user), db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "hubs.connection.verify", {"type": "local_hub", "id": hub_id})
    hub = db.get(LocalHub, hub_id)
    if hub is None or hub.status != "active":
        raise HTTPException(status_code=404, detail="active Local Hub not found")
    try:
        return LocalHubClient(hub.hub_id).verify()
    except LocalHubConnectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


def _require_hub(auth: str | None, hub_id: str, db: Session) -> LocalHub:
    if not auth or not auth.lower().startswith("bearer "):
        note_audit(operation="peer.access", reason="credential_missing", mechanism="bearer")
        raise HTTPException(status_code=401, detail="Local Hub credential required")
    hub = db.get(LocalHub, hub_id)
    token_hash = hashlib.sha256(auth[7:].strip().encode()).hexdigest()
    if (
        hub is None
        or hub.status != "active"
        or not hmac.compare_digest(token_hash, hub.api_token_hash)
    ):
        note_audit(operation="peer.access", reason="credential_unrecognized", mechanism="bearer")
        raise HTTPException(status_code=401, detail="invalid or revoked Local Hub credential")
    note_principal(hub.hub_id)
    track_enrollment(hub)
    return hub


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "regional-hub"}


@router.post("/api/v1/auth/login")
def login(body: LoginBody, db: Session = Depends(get_db)) -> dict:
    user = authenticate_password(db, body.username, body.password)
    if user is None:
        note_audit(operation="session.login", reason="credential_rejected", mechanism="password")
        raise HTTPException(status_code=401, detail="invalid username or password")
    token = create_session(db, user)
    track("password", user.password_hash)
    return {"access_token": token, "token_type": "bearer", "user": _user_view(user)}


@router.post("/api/v1/auth/logout", status_code=204)
def logout(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> None:
    if authorization and authorization.lower().startswith("bearer "):
        revoke_session(db, authorization[7:].strip())


@router.get("/api/v1/session")
def session(
    principal: Principal = Depends(require_user), db: Session = Depends(get_db)
) -> dict:
    _require_action(principal, "session.read", {"type": "session"})
    user = db.get(User, principal.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Regional account is unavailable")
    return {"user": _user_view(user)}


@router.get("/api/v1/hub/status")
def hub_status(
    principal: Principal = Depends(require_user), db: Session = Depends(get_db)
) -> dict:
    _require_action(principal, "hub.status.read", {"type": "hub"})
    return {
        "mode": "Regional Hub",
        "summary": {
            "local_hubs": db.query(LocalHub).filter(LocalHub.status == "active").count(),
            "devices": db.query(Device).count(),
        },
    }


@router.get("/api/v1/users")
def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(
        default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE
    ),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, max_length=128),
    status: Literal["active", "disabled"] | None = None,
    role: Literal["admin", "member"] | None = None,
    exclude_group_id: str | None = Query(default=None, min_length=1, max_length=36),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "users.read", {"type": "users"})
    if exclude_group_id is not None:
        if principal.role != "admin":
            note_audit(operation="regional.api", reason="not_authorized", mechanism="session")
            raise HTTPException(status_code=403, detail="administrator access required")
        if db.get(Group, exclude_group_id) is None:
            raise HTTPException(status_code=404, detail="group not found")
    try:
        result = identity_service.list_users_page(
            db,
            None if principal.role == "admin" else principal.user_id,
            page=page,
            page_size=page_size,
            order=order,
            snapshot_id=snapshot_id,
            search=search,
            status=status,
            role=role,
            exclude_group_id=exclude_group_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "pagination": result.pagination,
        "items": [_user_view(user) for user in result.items],
    }


@router.post("/api/v1/users", status_code=201)
def create_user(
    body: CreateUserBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "users.create", {"type": "users"})
    user = identity_service.create_user(db, body.display_name)
    return _user_view(user)


@router.get("/api/v1/users/{user_id}")
def get_user(
    user_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "users.read", {"type": "users", "id": user_id})
    if principal.role != "admin" and user_id != principal.user_id:
        raise HTTPException(status_code=404, detail="user not found")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return _user_view(user)


@router.put("/api/v1/users/{user_id}/status")
def update_user_status(
    user_id: str,
    body: UserStatusBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal, "users.update_status", {"type": "users", "id": user_id}
    )
    try:
        user = identity_service.set_user_status(db, user_id, body.status)
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="user not found") from None
    except identity_service.LastActiveAdmin:
        raise HTTPException(
            status_code=409, detail="cannot disable the last active Community Admin"
        ) from None
    return _user_view(user)


@router.post("/api/v1/users/{user_id}/identities")
def link_user_identity(
    user_id: str,
    body: LinkIdentityBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal, "users.identities.link", {"type": "users", "id": user_id}
    )
    try:
        user = identity_service.link_github_identity(
            db, user_id, body.provider_subject
        )
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="user not found") from None
    except identity_service.IdentityConflict:
        raise HTTPException(
            status_code=409, detail="identity is already linked or disabled"
        ) from None
    return _user_view(user)


@router.put("/api/v1/users/{user_id}/identities/{identity_id}/status")
def update_user_identity_status(
    user_id: str,
    identity_id: str,
    body: UserStatusBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal,
        "users.identities.update_status",
        {"type": "users", "id": user_id},
    )
    try:
        user = identity_service.set_identity_status(
            db, user_id, identity_id, body.status
        )
    except identity_service.UserNotFound:
        raise HTTPException(status_code=404, detail="user identity not found") from None
    return _user_view(user)


@router.get("/api/v1/groups")
def list_groups(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(
        default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE
    ),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, max_length=128),
    status: Literal["active", "disabled"] | None = None,
    editable_only: bool = False,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "groups.read", {"type": "groups"})
    try:
        result = group_service.list_groups_page(
            db,
            None if principal.role == "admin" else principal.user_id,
            page=page,
            page_size=page_size,
            order=order,
            snapshot_id=snapshot_id,
            search=search,
            status=status,
            editable_only=editable_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    member_counts = (
        dict(
            db.execute(
                select(GroupMembership.group_id, func.count())
                .where(
                    GroupMembership.group_id.in_(
                        [group.group_id for group in result.items]
                    ),
                    GroupMembership.valid_to.is_(None),
                )
                .group_by(GroupMembership.group_id)
            ).all()
        )
        if result.items
        else {}
    )
    requester = db.get(User, principal.user_id)
    requester_memberships = (
        dict(
            db.execute(
                select(GroupMembership.group_id, GroupMembership.role).where(
                    GroupMembership.group_id.in_(
                        [group.group_id for group in result.items]
                    ),
                    GroupMembership.user_id == principal.user_id,
                    GroupMembership.valid_to.is_(None),
                )
            ).all()
        )
        if principal.role != "admin" and result.items
        else {}
    )
    return {
        "pagination": result.pagination,
        "items": [
            _group_view(
                db,
                group,
                member_counts.get(group.group_id, 0),
                [
                    {
                        "user_id": requester.user_id,
                        "display_name": requester.display_name,
                        "role": requester_memberships[group.group_id],
                    }
                ]
                if requester is not None
                and group.group_id in requester_memberships
                else [],
            )
            for group in result.items
        ],
    }


@router.get("/api/v1/groups/{group_id}/members")
def list_group_members(
    group_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(
        default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE
    ),
    snapshot_id: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, max_length=128),
    role: Literal["owner", "member", "viewer"] | None = None,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "groups.read", {"type": "group", "id": group_id})
    group = db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="group not found")
    if principal.role != "admin" and not group_service.is_current_member(
        db, group_id, principal.user_id
    ):
        raise HTTPException(status_code=404, detail="group not found")
    try:
        result = group_service.list_group_members_page(
            db,
            group_id,
            page=page,
            page_size=page_size,
            snapshot_id=snapshot_id,
            search=search,
            role=role,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "pagination": result.pagination,
        "items": [
            {
                "user_id": user.user_id,
                "display_name": user.display_name,
                "role": membership.role,
            }
            for membership, user in result.items
        ],
    }


@router.post("/api/v1/groups", status_code=201)
def create_group(
    body: GroupCreate,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "groups.create", {"type": "groups"})
    if principal.role == "admin":
        if body.owner_user_id is None:
            raise HTTPException(status_code=422, detail="owner_user_id is required")
        owner_user_id = body.owner_user_id
    else:
        if body.owner_user_id not in (None, principal.user_id):
            note_audit(operation="regional.api", reason="not_authorized", mechanism="session")
            raise HTTPException(status_code=403, detail="members can only own their groups")
        owner_user_id = principal.user_id
    try:
        group = group_service.create_group(
            db, body.name, principal.user_id, owner_user_id
        )
    except group_service.InvalidGroupMember:
        raise HTTPException(
            status_code=404, detail="unknown or disabled owner user"
        ) from None
    except group_service.GroupNameConflict:
        raise HTTPException(status_code=409, detail="group name already exists") from None
    return _group_view(db, group)


@router.put("/api/v1/groups/{group_id}/members/{user_id}")
def set_group_member(
    group_id: str,
    user_id: str,
    body: MembershipBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal, "groups.members.update", {"type": "group", "id": group_id}
    )
    try:
        group = group_service.set_member_role(db, group_id, user_id, body.role)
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
    return _group_view(db, group)


@router.delete("/api/v1/groups/{group_id}/members/{user_id}")
def remove_group_member(
    group_id: str,
    user_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal, "groups.members.update", {"type": "group", "id": group_id}
    )
    try:
        group = group_service.remove_member(db, group_id, user_id)
    except group_service.GroupNotFound:
        raise HTTPException(status_code=404, detail="unknown group") from None
    except group_service.LastGroupOwner:
        raise HTTPException(
            status_code=409, detail="a group must have at least one owner"
        ) from None
    return _group_view(db, group)


@router.put("/api/v1/groups/{group_id}/status")
def update_group_status(
    group_id: str,
    body: GroupStatusBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal, "groups.status.update", {"type": "group", "id": group_id}
    )
    try:
        group = group_service.set_group_status(db, group_id, body.status)
    except group_service.GroupNotFound:
        raise HTTPException(status_code=404, detail="unknown group") from None
    return _group_view(db, group)


@router.get("/api/v1/local-hubs")
def list_local_hubs(
    principal: Principal = Depends(require_user), db: Session = Depends(get_db)
) -> list[dict]:
    _require_action(principal, "hubs.read", {"type": "local_hubs"})
    return [
        _hub_view(hub)
        for hub in db.scalars(
            select(LocalHub).where(LocalHub.status == "active").order_by(LocalHub.name)
        )
    ]


def _device_id_pool_view(pool: DeviceIdPool) -> dict:
    return {
        "pool_id": pool.pool_id,
        "hub_id": pool.hub_id,
        "start_suffix": pool.start_suffix,
        "end_suffix": pool.end_suffix,
        "initial_suffix": pool.initial_suffix,
        "created_at": pool.created_at.isoformat(),
        "updated_at": pool.updated_at.isoformat(),
    }


@router.get("/api/v1/device-id-pools")
def list_device_id_pools(
    hub_id: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = "oldest",
    snapshot_id: int | None = Query(None, ge=0),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "device_id_pools.read", {"type": "device_id_pools"})
    filters = [DeviceIdPool.hub_id == hub_id] if hub_id else []
    try:
        result = list_rows_page(
            db, DeviceIdPool, filters, (DeviceIdPool.created_at, DeviceIdPool.pool_id),
            page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"items": [_device_id_pool_view(pool) for pool in result.items], "pagination": result.pagination}


@router.post("/api/v1/device-id-pools", status_code=201)
def create_device_id_pool(
    body: DeviceIdPoolCreate,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "device_id_pools.create", {"type": "device_id_pool"})
    db.execute(text("BEGIN IMMEDIATE"))
    if db.get(LocalHub, body.hub_id) is None:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    ranges = db.scalars(select(DeviceIdPool)).all()
    requested_range = PoolRange(
        pool_id="requested", hub_id=body.hub_id,
        start_suffix=body.start_suffix, end_suffix=body.end_suffix,
    )
    if any(
        pool_range_overlaps(
            requested_range,
            PoolRange(
                pool_id=pool.pool_id, hub_id=pool.hub_id,
                start_suffix=pool.start_suffix, end_suffix=pool.end_suffix,
            ),
        )
        for pool in ranges
    ):
        raise HTTPException(status_code=409, detail="device ID pool range overlaps an existing pool")
    pool = DeviceIdPool(**body.model_dump())
    db.add(pool)
    db.commit()
    return _device_id_pool_view(pool)


@router.put("/api/v1/device-id-pools/{pool_id}")
def update_device_id_pool(
    pool_id: str,
    body: DeviceIdPoolUpdate,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "device_id_pools.update", {"type": "device_id_pool", "id": pool_id})
    pool = db.get(DeviceIdPool, pool_id)
    if pool is None:
        raise HTTPException(status_code=404, detail="device ID pool not found")
    if not pool.start_suffix <= body.initial_suffix <= pool.end_suffix:
        raise HTTPException(status_code=422, detail="initial suffix must be within the pool range")
    pool.initial_suffix = body.initial_suffix
    db.commit()
    return _device_id_pool_view(pool)


@router.delete("/api/v1/device-id-pools/{pool_id}", status_code=204)
def delete_device_id_pool(
    pool_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    _require_action(principal, "device_id_pools.delete", {"type": "device_id_pool", "id": pool_id})
    pool = db.get(DeviceIdPool, pool_id)
    if pool is None:
        raise HTTPException(status_code=404, detail="device ID pool not found")
    db.delete(pool)
    db.commit()
    return Response(status_code=204)


@router.post("/api/v1/local-hubs", status_code=201)
def enroll_local_hub(
    body: LocalHubCreate,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "hubs.enroll", {"type": "local_hubs"})
    if db.get(LocalHub, body.hub_id):
        raise HTTPException(status_code=409, detail="Local Hub ID already enrolled")
    token, token_hash = issue_hub_credential()
    credential_id, generation, epoch = enrollment_identity(body.hub_id, 1)
    hub = LocalHub(
        hub_id=body.hub_id,
        name=body.name.strip(),
        api_token_hash=token_hash,
        security_credential_id=credential_id,
        security_generation=generation,
        security_epoch=epoch,
    )
    db.add(hub)
    db.commit()
    record_peer_generation(hub, principal.user_id, rotated=False)
    return {**_hub_view(hub), "api_credential": token}


@router.put("/api/v1/local-hubs/{hub_id}")
def update_local_hub(
    hub_id: str,
    body: LocalHubUpdate,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "hubs.update", {"type": "local_hub", "id": hub_id})
    hub = db.get(LocalHub, hub_id)
    if hub is None:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    hub.name = body.name
    db.commit()
    return _hub_view(hub)


@router.post("/api/v1/local-hubs/{hub_id}/device-route/refresh")
def refresh_local_hub_device_route(
    hub_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "hubs.route.refresh", {"type": "local_hub", "id": hub_id})
    hub = db.get(LocalHub, hub_id)
    if hub is None:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    _discover_device_route(db, hub)
    return _hub_view(hub)


@router.delete("/api/v1/local-hubs/{hub_id}", status_code=204)
def delete_local_hub(
    hub_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    _require_action(principal, "hubs.delete", {"type": "local_hub", "id": hub_id})
    hub = db.get(LocalHub, hub_id)
    if hub is None:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    blockers = _hub_delete_blockers(db, hub_id)
    if blockers:
        raise HTTPException(
            status_code=409,
            detail="Local Hub cannot be deleted while it still has " + ", ".join(blockers),
        )
    db.execute(delete(SyncBatch).where(SyncBatch.hub_id == hub_id))
    db.delete(hub)
    db.commit()
    return Response(status_code=204)


@router.post("/api/v1/local-hubs/{hub_id}/credentials/rotate")
def rotate_hub_credential(
    hub_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "hubs.credentials.rotate", {"type": "local_hub", "id": hub_id})
    hub = db.get(LocalHub, hub_id)
    if hub is None:
        raise HTTPException(status_code=404, detail="Local Hub not found")
    token, hub.api_token_hash = issue_hub_credential()
    credential_id, generation, epoch = enrollment_identity(
        hub.hub_id, (hub.security_generation or 0) + 1,
    )
    hub.security_credential_id = credential_id
    hub.security_generation = generation
    hub.security_epoch = epoch
    db.commit()
    record_peer_generation(hub, principal.user_id, rotated=True)
    return {"hub_id": hub_id, "api_credential": token}


@router.post("/api/v1/devices/", status_code=201)
def request_device_registration(
    body: DeviceCreate,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    resource = {
        "type": "device",
        "owner_type": body.owner_type,
        "owner_id": body.owner_id,
        "hub_id": body.hub_id,
    }
    _require_action(principal, "device.registration.manual", resource)
    hub = db.get(LocalHub, body.hub_id)
    if hub is None or hub.status != "active":
        raise HTTPException(status_code=422, detail="select an enrolled Local Hub")
    if body.owner_type == "user":
        owner = db.get(User, body.owner_id)
        owner_active = owner is not None and owner.status == "active"
    else:
        owner = db.get(Group, body.owner_id)
        owner_active = owner is not None and owner.status == "active"
    if not owner_active:
        raise HTTPException(status_code=422, detail="select an active owner")
    if len(body.regional_labels) > 32 or any(
        not label.strip() or len(label) > 64 for label in body.regional_labels
    ):
        raise HTTPException(status_code=422, detail="labels must be 1-64 characters")

    device = Device(
        hub_id=body.hub_id,
        node_type=body.node_type,
        display_name=body.display_name,
        chip_mac=body.chip_mac,
        regional_labels_json=json.dumps([item.strip() for item in body.regional_labels]),
        member_reference_url=str(body.member_reference_url) if body.member_reference_url else None,
        admin_reference_url=str(body.admin_reference_url) if body.admin_reference_url else None,
    )
    db.add(device)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if body.chip_mac and db.scalar(select(Device.device_id).where(Device.chip_mac == body.chip_mac)):
            raise HTTPException(status_code=409, detail="USB chip already has a Regional record") from None
        raise
    owner_assignment = DeviceOwnership(
        device_id=device.device_id,
        owner_type=body.owner_type,
        owner_user_id=body.owner_id if body.owner_type == "user" else None,
        owner_group_id=body.owner_id if body.owner_type == "group" else None,
    )
    db.add(owner_assignment)
    request = RegistrationRequest(
        device_id=device.device_id,
        hub_id=body.hub_id,
        requested_by_user_id=principal.user_id,
    )
    db.add(request)
    db.commit()
    return {
        "device_id": device.device_id,
        "registration_state": device.registration_state,
        "request_id": request.request_id,
        "hub_id": body.hub_id,
    }


@router.get("/api/v1/devices/")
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
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "devices.list", {"type": "devices"})
    current_owner = select(DeviceOwnership.device_id).where(DeviceOwnership.valid_to.is_(None))
    filters = []
    # Mirror the current device.read scope before counting. The serializer still
    # checks device.read in OPA for every returned record.
    if principal.role != "admin":
        visible_owner = or_(
            DeviceOwnership.owner_user_id == principal.user_id,
            DeviceOwnership.owner_group_id.in_(principal.group_ids),
        )
        filters.append(Device.device_id.in_(current_owner.where(visible_owner))
                       if principal.role == "member" else Device.device_id.in_([]))
    if owner_id is not None:
        filters.append(Device.device_id.in_(current_owner.where(or_(
            DeviceOwnership.owner_user_id == str(owner_id),
            DeviceOwnership.owner_group_id == str(owner_id),
        ))))
    if search and (term := search.strip()):
        owner_matches = current_owner.where(or_(
            DeviceOwnership.owner_user_id.in_(select(User.user_id).where(
                search_filter(term, User.display_name)
            )),
            DeviceOwnership.owner_group_id.in_(select(Group.group_id).where(
                search_filter(term, Group.name)
            )),
        ))
        filters.append(or_(
            search_filter(term, Device.display_name, Device.device_id, Device.local_device_id,
                          Device.regional_labels_json),
            Device.device_id.in_(owner_matches),
            Device.hub_id.in_(select(LocalHub.hub_id).where(search_filter(term, LocalHub.name))),
        ))
    for column, value in (
        (Device.node_type, node_type), (Device.local_status, status),
        (Device.lifecycle_state, lifecycle_state), (Device.hub_id, hub_id),
    ):
        if value is not None:
            filters.append(column == value)

    result = list_rows_page(
        db, Device, filters, (Device.created_at, Device.device_id),
        page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
    )
    return {
        "pagination": result.pagination,
        "items": [_device_view(db, device, principal) for device in result.items],
    }


@router.get("/api/v1/devices/usb-identity/{chip_mac}", response_model=None)
def check_usb_identity(
    chip_mac: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict | Response:
    _require_action(principal, "devices.list", {"type": "devices"})
    device = db.scalar(select(Device).where(Device.chip_mac == chip_mac.lower()))
    if device is None:
        return Response(status_code=204)
    resource = _device_resource(db, device)
    _require_action(principal, "device.read", resource)
    _require_action(principal, "device.metadata.update", resource)
    request = db.scalar(select(RegistrationRequest).where(
        RegistrationRequest.device_id == device.device_id,
        RegistrationRequest.hub_id == device.hub_id,
        RegistrationRequest.status.in_(("pending", "accepted")),
    ))
    if request is None:
        raise HTTPException(status_code=409, detail="USB chip already has a Regional record")
    return {
        "device_id": device.device_id,
        "hub_id": device.hub_id,
        "node_type": device.node_type,
        "request_id": request.request_id,
    }


def _usb_hub(db: Session, hub_id: str) -> LocalHub:
    hub = db.get(LocalHub, hub_id)
    if hub is None or hub.status != "active":
        raise HTTPException(status_code=422, detail="Select an active Local Hub")
    return hub


def _local_usb_identity(client: LocalHubClient, chip_mac: str) -> dict | None:
    try:
        return client.request(f"/api/v1/nodes/by-chip-mac/{quote(chip_mac, safe='')}")
    except LocalHubConnectionError as exc:
        if exc.status == 404:
            return None
        raise


def _usb_registration_lookup(
    db: Session, hub: LocalHub, chip_mac: str,
    reported_node_id: str | None, reported_hub_id: str | None,
) -> tuple[LocalHubClient, dict | None, dict | None, LocalHub, bool]:
    previous_hub = hub
    unknown_reported_hub = False
    if reported_node_id and reported_hub_id and reported_hub_id != hub.hub_id:
        stored = db.get(LocalHub, reported_hub_id)
        if stored is None:
            unknown_reported_hub = True
        else:
            previous_hub = stored
            if previous_hub.status != "active":
                raise HTTPException(
                    status_code=502, detail=f"{previous_hub.name} is unavailable for registration checks."
                )

    checking = hub
    try:
        client = LocalHubClient(hub.hub_id)
        client.verify()
        if not reported_node_id:
            return client, _local_usb_identity(client, chip_mac), None, hub, False
        if unknown_reported_hub:
            return client, _local_usb_identity(client, chip_mac), None, hub, True
        path = (
            f"/api/v1/nodes/by-chip-mac/{quote(chip_mac, safe='')}"
            f"?reported_node_id={quote(reported_node_id, safe='')}"
        )
        if previous_hub.hub_id == hub.hub_id:
            result = client.request(path)
            return client, result["by_mac"], result["by_reported_id"], hub, False

        current = _local_usb_identity(client, chip_mac)
        checking = previous_hub
        previous_client = LocalHubClient(previous_hub.hub_id)
        previous_client.verify()
        result = previous_client.request(path)
        return client, current, result["by_mac"] or result["by_reported_id"], previous_hub, False
    except LocalHubConnectionError as exc:
        if exc.status in (401, 403):
            detail = f"{checking.name} denied the registration check."
        elif "TLS verification failed" in str(exc):
            detail = f"Could not verify the secure connection to {checking.name}."
        else:
            detail = f"Could not verify the registration on {checking.name}. Try again."
        raise HTTPException(status_code=502, detail=detail) from None
    except (KeyError, TypeError):
        raise HTTPException(status_code=502, detail=f"{checking.name} returned an invalid registration check.") from None


def _usb_identity_conflict(
    hub: LocalHub, current: dict | None, reported: dict | None, previous_hub: LocalHub,
) -> bool:
    return bool(reported and (
        previous_hub.hub_id != hub.hub_id or not current or reported["node_id"] != current["node_id"]
    ))


def _regional_usb_device(db: Session, chip_mac: str) -> Device | None:
    return db.scalar(select(Device).where(Device.chip_mac == chip_mac))


def _missing_reported_regional_mapping(
    db: Session, hub: LocalHub, reported: dict | None, reported_node_id: str | None,
) -> Device | None:
    if reported is not None or not reported_node_id:
        return None
    return db.scalar(select(Device).where(
        Device.hub_id == hub.hub_id, Device.local_device_id == reported_node_id.upper(),
    ))


def _may_replace_usb_device(
    db: Session, principal: Principal, hub: LocalHub, current: dict, device: Device | None,
) -> bool:
    if (
        current["lifecycle_state"] != "deactivated" or current["management_source"] != "regional"
        or current["regional_hub_id"] != settings.hub_id
    ):
        return False
    if device is None:
        # A device discovered through publication has a Local identity mapping
        # even when Regional has never stored its chip MAC.
        device = db.scalar(select(Device).where(
            Device.hub_id == hub.hub_id, Device.local_device_id == current["node_id"],
        ))
    if (
        device is None or device.hub_id != hub.hub_id or device.local_device_id != current["node_id"]
        or device.management_source != "regional" or device.regional_hub_id != settings.hub_id
    ):
        return False
    resource = _device_resource(db, device)
    return _policy_decision(principal, "device.metadata.update", resource)


def _may_resume_usb_device(current: dict, attempt: USBRegistrationAttempt, body: USBDeviceRegistration) -> bool:
    return (
        attempt.local_device_id in (None, current["node_id"])
        and current["provisioning_state"] == "pending" and current["lifecycle_state"] == "active"
        and current["management_source"] == "regional" and current["regional_hub_id"] == settings.hub_id
        and current["owner_type"] == body.owner_type and current["owner_id"] == str(body.owner_id)
        and current["node_type"] == body.node_type
    )


def _matches_authorized_previous_device(
    db: Session, principal: Principal, hub: LocalHub, reported: dict | None, previous_hub: LocalHub,
    body: USBDeviceRegistration,
) -> bool:
    return bool(
        reported and previous_hub.hub_id == hub.hub_id and body.replaces_node_id == reported["node_id"]
        and _may_replace_usb_device(db, principal, hub, reported, None)
    )


@router.get("/api/v1/local-hubs/{hub_id}/usb-identity/{chip_mac}")
def inspect_local_usb_identity(
    hub_id: str,
    chip_mac: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
    reported_node_id: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$"),
    reported_hub_id: str | None = Query(default=None, max_length=64),
) -> dict:
    _require_action(principal, "device.registration.request", {
        "type": "device", "owner_type": "user", "owner_id": principal.user_id, "hub_id": hub_id,
    })
    if len(chip_mac) != 12 or any(char not in "0123456789abcdef" for char in chip_mac):
        raise HTTPException(status_code=422, detail="Invalid USB chip MAC")
    hub = _usb_hub(db, hub_id)
    device = _regional_usb_device(db, chip_mac)
    if device is not None:
        _require_action(principal, "device.metadata.update", _device_resource(db, device))
    _, current, reported, previous_hub, unknown_reported_hub = _usb_registration_lookup(
        db, hub, chip_mac, reported_node_id, reported_hub_id,
    )
    missing_mapping = _missing_reported_regional_mapping(db, previous_hub, reported, reported_node_id)
    if missing_mapping is not None:
        _require_action(principal, "device.metadata.update", _device_resource(db, missing_mapping))
        return {"mode": "reconcile"}
    if current and current["provisioning_state"] == "pending" and current["lifecycle_state"] == "active":
        attempts = db.scalars(
            select(USBRegistrationAttempt).where(
                USBRegistrationAttempt.hub_id == hub_id,
                USBRegistrationAttempt.chip_mac == chip_mac,
                USBRegistrationAttempt.requested_by_user_id == principal.user_id,
            ).order_by(USBRegistrationAttempt.created_at.desc())
        )
        for attempt in attempts:
            body = USBDeviceRegistration.model_validate_json(attempt.request_json)
            if _may_resume_usb_device(current, attempt, body) and (
                not _usb_identity_conflict(hub, current, reported, previous_hub)
                or _matches_authorized_previous_device(db, principal, hub, reported, previous_hub, body)
            ):
                return {
                    "mode": "recover", "local_device_id": current["node_id"],
                    "registration": body.model_dump(mode="json"),
                }
    if _usb_identity_conflict(hub, current, reported, previous_hub):
        return {
            "mode": "blocked", "local_device_id": reported["node_id"],
            "management_hub_name": previous_hub.name,
        }
    if current is None:
        if device is not None:
            return {"mode": "reconcile"}
        if unknown_reported_hub:
            return {"mode": "unknown", "reported_hub_id": reported_hub_id}
        if reported_node_id:
            return {"mode": "missing", "previous_hub_name": previous_hub.name}
        return {"mode": "new"}
    if current and _may_replace_usb_device(db, principal, hub, current, device):
        return {"mode": "replace", "local_device_id": current["node_id"]}
    if reported_node_id:
        return {"mode": "blocked", "local_device_id": current["node_id"], "management_hub_name": hub.name}
    return {"mode": "blocked"}


@router.post("/api/v1/devices/usb-registration", status_code=201)
def register_usb_device(
    body: USBDeviceRegistration,
    response: Response,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    owner_id = str(body.owner_id)
    resource = {
        "type": "device", "owner_type": body.owner_type, "owner_id": owner_id, "hub_id": body.hub_id,
    }
    _require_action(principal, "device.registration.request", resource)
    hub = _usb_hub(db, body.hub_id)
    owner = db.get(User if body.owner_type == "user" else Group, owner_id)
    if (
        owner is None or owner.status != "active" or owner.identity_source != "regional"
        or owner.regional_hub_id != settings.hub_id
    ):
        raise HTTPException(status_code=422, detail="Select an active Regional owner")
    attempt_id = str(body.attempt_id)
    payload = body.model_dump_json()
    attempt = db.get(USBRegistrationAttempt, attempt_id)
    if attempt is not None and (
        attempt.requested_by_user_id != principal.user_id
        or USBDeviceRegistration.model_validate_json(attempt.request_json) != body
    ):
        raise HTTPException(status_code=409, detail="Registration attempt is already in use")
    if attempt and attempt.local_device_id:
        device = db.scalar(select(Device).where(
            Device.hub_id == hub.hub_id, Device.local_device_id == attempt.local_device_id,
        ))
        if device is None or _owner(db, device.device_id) != (body.owner_type, owner_id):
            raise HTTPException(status_code=409, detail="Regional owner or device changed; cannot recover this attempt")
    route = _discover_device_route(db, hub, audience=principal.role)
    try:
        client, current, reported, previous_hub, unknown_reported_hub = _usb_registration_lookup(
            db, hub, body.chip_mac, body.reported_node_id, body.reported_hub_id,
        )
        device = _regional_usb_device(db, body.chip_mac)
        if _missing_reported_regional_mapping(db, previous_hub, reported, body.reported_node_id) is not None:
            raise HTTPException(status_code=409, detail="A Regional mapping still exists. Ask an administrator to reconcile it.")
        may_resume = bool(attempt and current and _may_resume_usb_device(current, attempt, body))
        if _usb_identity_conflict(hub, current, reported, previous_hub) and not (
            may_resume and _matches_authorized_previous_device(db, principal, hub, reported, previous_hub, body)
        ):
            raise HTTPException(status_code=409, detail="The reported device still has a registration. Check its assignment.")
        if attempt is None:
            if device is not None and current is None:
                raise HTTPException(status_code=409, detail="A Regional mapping still exists. Ask an administrator to reconcile it.")
            if unknown_reported_hub and current is None and device is None:
                if body.replaces_node_id:
                    raise HTTPException(
                        status_code=409,
                        detail="An unrecognized Hub cannot be replaced by an existing device id",
                    )
                if not body.confirm_unknown_hub:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "This device reports a Hub that is not registered here. "
                            "Confirm to register it with the selected Local Hub."
                        ),
                    )
            elif (current or device or body.replaces_node_id) and (
                not current or body.replaces_node_id != current["node_id"]
                or not _may_replace_usb_device(db, principal, hub, current, device)
            ):
                raise HTTPException(status_code=409, detail="The chip already has a registration or its replacement is unavailable")
            elif body.reported_node_id and current is None and not body.confirm_missing_identity:
                raise HTTPException(status_code=409, detail="Confirm that you want to register this board again.")
            try:
                entry = firmware_catalog.get_entry(
                    db, FIRMWARE_CATALOG_DIR, body.firmware_id, include_candidate=False,
                )
                firmware = firmware_catalog.public_entry(entry, FIRMWARE_CATALOG_DIR)
            except (firmware_catalog.FirmwareNotFound, firmware_catalog.FirmwareNotRegistered):
                raise HTTPException(status_code=422, detail="Select registered firmware") from None
            platform = firmware["platform"].lower().replace("-", "")
            if firmware["node_type"] != body.node_type or platform != body.chip_family.lower().replace("-", ""):
                raise HTTPException(status_code=422, detail="Firmware does not match this device family and chip")
            attempt = USBRegistrationAttempt(
                attempt_id=attempt_id, hub_id=body.hub_id, chip_mac=body.chip_mac,
                requested_by_user_id=principal.user_id, request_json=payload,
                firmware_version=firmware["firmware_version"],
                hardware_revision=firmware["hardware_revision"],
            )
            db.add(attempt)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise HTTPException(status_code=409, detail="Registration attempt is in progress; retry") from None
        elif current and current["node_id"] == body.replaces_node_id:
            if not _may_replace_usb_device(db, principal, hub, current, device):
                raise HTTPException(status_code=409, detail="The replacement is no longer authorized")
        elif device is not None and (
            device.hub_id != hub.hub_id
            or device.local_device_id not in {body.replaces_node_id, current and current["node_id"]}
            or (current is None and body.replaces_node_id is None)
        ):
            raise HTTPException(status_code=409, detail="A Regional mapping still exists. Ask an administrator to reconcile it.")
        if attempt.local_device_id and not may_resume:
            raise HTTPException(status_code=409, detail="The previous registration is no longer available to resume.")
        if current and current["node_id"] != body.replaces_node_id and not may_resume:
            raise HTTPException(status_code=409, detail="The chip registration changed. Inspect the board again.")
        client.request("/api/v1/identity-sync/owners", method="POST", body={
            "regional_hub_id": settings.hub_id,
            "items": [{
                "identity_id": owner_id, "identity_type": body.owner_type,
                "display_name": owner.display_name if isinstance(owner, User) else owner.name,
                "status": "active", "identity_source": "regional", "regional_hub_id": settings.hub_id,
            }],
        })
        local = client.request("/api/v1/nodes", method="POST", idempotency_key=attempt_id, body={
            "node_type": body.node_type, "owner_type": body.owner_type, "owner_id": owner_id,
            "chip_mac": body.chip_mac, "chip_variant": body.chip_variant,
            "hardware_revision": attempt.hardware_revision,
            "desired_firmware_version": attempt.firmware_version,
            "management_source": "regional",
            "replace_existing_chip_mac": bool(body.replaces_node_id),
            "replaces_node_id": body.replaces_node_id,
        })
    except LocalHubConnectionError as exc:
        status = 409 if exc.status in (409, 422) else 502
        raise HTTPException(
            status_code=status,
            detail=f"{exc}. Check the owner or chip registration and retry this attempt.",
        ) from None
    local_id, token = local.get("node_id"), local.get("bootstrap_token")
    if (
        not isinstance(local_id, str) or not 1 <= len(local_id) <= 64
        or not isinstance(token, str) or not token or local.get("provisioning_state") != "pending"
    ):
        raise HTTPException(status_code=502, detail="Local Hub did not confirm pending provisioning")
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    device = db.scalar(select(Device).where(Device.hub_id == hub.hub_id, Device.local_device_id == local_id))
    if device is None:
        device = Device(
            hub_id=hub.hub_id, local_device_id=local_id, node_type=body.node_type,
            registration_state="registered", provisioning_state="pending", display_name=local_id,
        )
        db.add(device)
        db.flush()
    elif device.node_type != body.node_type or device.management_source != "regional" or device.regional_hub_id != settings.hub_id:
        raise HTTPException(status_code=409, detail="Local identity conflicts with an existing Regional device")
    chip_record = _regional_usb_device(db, body.chip_mac)
    if chip_record is not None and chip_record.device_id != device.device_id:
        if chip_record.hub_id != hub.hub_id or chip_record.local_device_id != body.replaces_node_id:
            raise HTTPException(status_code=409, detail="Regional chip mapping conflicts; retry after resolving the mapping")
        _require_action(principal, "device.metadata.update", _device_resource(db, chip_record))
        chip_record.chip_mac = None
        db.flush()
    assigned = _owner(db, device.device_id)
    if assigned is None:
        db.add(DeviceOwnership(
            device_id=device.device_id, owner_type=body.owner_type,
            owner_user_id=owner_id if body.owner_type == "user" else None,
            owner_group_id=owner_id if body.owner_type == "group" else None,
        ))
    elif assigned != (body.owner_type, owner_id):
        raise HTTPException(status_code=409, detail="Regional owner changed; registration cannot issue provisioning data")
    device.display_name = device.display_name or local_id
    device.chip_mac = body.chip_mac
    device.registration_state = "registered"
    attempt.local_device_id = local_id
    db.commit()
    return {
        "device_id": device.device_id, "local_device_id": local_id, "display_name": device.display_name,
        "hub_id": hub.hub_id, "bootstrap_token": token,
        "provisioning": route,
    }


@router.get("/api/v1/devices/{device_id}")
def get_device(
    device_id: UUID,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    device = db.get(Device, str(device_id))
    if device is None:
        raise HTTPException(status_code=404, detail="device not found")
    return _device_view(db, device, principal, include_history=True)


@router.delete("/api/v1/devices/{device_id}", status_code=204)
def remove_regional_device(
    device_id: UUID,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    _require_action(principal, "device.remove", {"type": "device", "id": str(device_id)})
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    device = db.get(Device, str(device_id))
    if device is None:
        raise HTTPException(status_code=404, detail="device not found")
    for model in (RegistrationRequest, DeviceOwnership, DeploymentAttempt):
        db.execute(delete(model).where(model.device_id == device.device_id))
    db.delete(device)
    db.commit()
    return Response(status_code=204)


@router.put("/api/v1/devices/{device_id}/metadata")
def update_device_metadata(
    device_id: UUID,
    body: DeviceMetadataBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    if body.owner_type is not None and db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    device = db.get(Device, str(device_id))
    if device is None:
        raise HTTPException(status_code=404, detail="device not found")
    resource = _device_resource(db, device)
    _require_action(principal, "device.metadata.update", resource)
    if body.hub_id is not None or "admin_reference_url" in body.model_fields_set:
        _require_action(principal, "device.admin_metadata.update", resource)
    if body.owner_type is not None:
        _require_action(
            principal,
            "device.ownership.update",
            resource,
            {"new_owner_type": body.owner_type, "new_owner_id": body.owner_id},
        )
    if body.hub_id is not None:
        if db.get(LocalHub, body.hub_id) is None:
            raise HTTPException(status_code=422, detail="select an enrolled Local Hub")
        device.hub_id = body.hub_id
    if body.regional_labels is not None:
        if len(body.regional_labels) > 32 or any(
            not label.strip() or len(label) > 64 for label in body.regional_labels
        ):
            raise HTTPException(status_code=422, detail="labels must be 1-64 characters")
        device.regional_labels_json = json.dumps([label.strip() for label in body.regional_labels])
    for field in ("member_reference_url", "admin_reference_url"):
        if field in body.model_fields_set:
            value = getattr(body, field)
            setattr(device, field, str(value) if value is not None else None)
    if body.owner_type is not None and (body.owner_type, body.owner_id) != (
        resource["owner_type"], resource["owner_id"]
    ):
        owner = db.get(User if body.owner_type == "user" else Group, body.owner_id)
        if owner is None or owner.status != "active":
            raise HTTPException(status_code=422, detail="select an active owner")
        current = db.scalar(
            select(DeviceOwnership).where(
                DeviceOwnership.device_id == device.device_id,
                DeviceOwnership.valid_to.is_(None),
            )
        )
        transferred_at = utcnow()
        if current:
            current.valid_to = transferred_at
            db.flush()
        db.add(
            DeviceOwnership(
                device_id=device.device_id,
                owner_type=body.owner_type,
                valid_from=transferred_at,
                owner_user_id=body.owner_id if body.owner_type == "user" else None,
                owner_group_id=body.owner_id if body.owner_type == "group" else None,
            )
        )
    db.commit()
    return _device_view(db, device, principal, include_history=True)


def _local_operation_error(exc: LocalHubConnectionError) -> HTTPException:
    status = exc.status
    if status in (401, 403):
        return HTTPException(status_code=403, detail="Local Hub denied the operation")
    if status == 404:
        return HTTPException(status_code=404, detail="Device was not found on the owning Local Hub")
    if status == 409:
        return HTTPException(status_code=409, detail="Local Hub rejected the operation as a conflict")
    if status == 422:
        return HTTPException(status_code=422, detail="Local Hub rejected the operation")
    if status == 503:
        return HTTPException(status_code=503, detail="Local Hub could not apply the operation")
    if status is None:
        return HTTPException(status_code=504, detail="Local Hub is unreachable or timed out")
    return HTTPException(status_code=502, detail=f"Local Hub returned HTTP {status}")


def _require_linked_device(device: Device) -> None:
    if not device.local_device_id:
        raise HTTPException(status_code=409, detail="Device is not registered on a Local Hub")


def _apply_confirmed_local_device(device: Device, node: dict) -> None:
    """Copy the Local Hub's confirmed device view. Do not derive availability here."""
    monitoring = node.get("monitoring") if isinstance(node.get("monitoring"), dict) else {}
    health_body = monitoring.get("health") if isinstance(monitoring.get("health"), dict) else {}
    observed = monitoring.get("availability") if isinstance(monitoring.get("availability"), dict) else {}
    availability = observed.get("current_state")
    if availability not in ("available", "degraded", "unavailable"):
        availability = "unobserved"
    windows = observed.get("windows") if isinstance(observed.get("windows"), dict) else {}
    summaries = {}
    for name in ("24h", "7d", "30d"):
        window = windows.get(name)
        if not isinstance(window, dict):
            continue
        try:
            summaries[name] = AvailabilityWindowSummary.model_validate(
                {
                    "percent": window.get("percent"),
                    "state_summary": window.get("state_summary"),
                    "score_ready": window.get("score_ready"),
                    "excluded_seconds": window.get("excluded_seconds"),
                    "reason": window.get("reason"),
                    "explanation": window.get("explanation"),
                }
            ).model_dump(exclude_none=True)
        except ValueError:
            continue
    installation = node.get("installation") if isinstance(node.get("installation"), dict) else None
    lifecycle = node.get("lifecycle_state")
    if lifecycle in ("active", "deactivated", "unknown"):
        device.lifecycle_state = lifecycle
    status = node.get("status")
    device.local_status = status if node.get("last_seen_at") and status in ("online", "offline", "unknown") else "unknown"
    health = health_body.get("state")
    device.health = health if health in ("healthy", "degraded", "unhealthy", "unknown") else "unknown"
    device.availability = availability
    device.availability_windows_json = json.dumps(summaries, sort_keys=True) if summaries else None
    provisioning = node.get("provisioning_state")
    if isinstance(provisioning, str) and provisioning:
        device.provisioning_state = provisioning[:32]
    reported = node.get("reported") if isinstance(node.get("reported"), dict) else {}
    firmware = reported.get("firmware_version")
    device.firmware_version = firmware if isinstance(firmware, str) and firmware else None
    seen = node.get("last_seen_at")
    if isinstance(seen, str):
        device.last_seen_at = datetime.fromisoformat(seen).astimezone(UTC)
    else:
        device.last_seen_at = None
    if installation is None:
        device.installation_json = None
    else:
        kept = {
            field: installation[field]
            for field in (
                "latitude", "longitude", "floor", "height_m", "height_accuracy_m",
                "mount_type", "environment", "orientation_deg",
            )
            if installation.get(field) is not None
        }
        device.installation_json = json.dumps(kept, sort_keys=True) if kept else None
    confirmed_at = utcnow()
    device.last_confirmed_at = confirmed_at
    device.sync_received_at = confirmed_at


def _call_owning_hub(
    device: Device, path: str, body: dict, actor: str,
) -> dict:
    _require_linked_device(device)
    try:
        return LocalHubClient(device.hub_id).request(
            path,
            method="PUT",
            body=body,
            extra_headers={"X-Dbmap-Actor": actor},
        )
    except LocalHubConnectionError as exc:
        raise _local_operation_error(exc) from None
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Local Hub returned an invalid response") from exc


@router.put("/api/v1/devices/{device_id}/lifecycle")
def update_device_lifecycle(
    device_id: UUID,
    body: DeviceLifecycleBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    device = db.get(Device, str(device_id))
    if device is None:
        raise HTTPException(status_code=404, detail="device not found")
    _require_action(principal, "device.lifecycle.update", _device_resource(db, device))
    confirmed = _call_owning_hub(
        device,
        f"/api/v1/devices/{quote(device.local_device_id or '', safe='')}/lifecycle",
        {"lifecycle_state": body.lifecycle_state},
        principal.user_id,
    )
    if confirmed.get("lifecycle_state") != body.lifecycle_state:
        raise HTTPException(status_code=502, detail="Local Hub did not confirm the lifecycle change")
    _apply_confirmed_local_device(device, confirmed)
    db.commit()
    return _device_view(db, device, principal, include_history=True)


@router.put("/api/v1/devices/{device_id}/installation")
def update_device_installation(
    device_id: UUID,
    body: DeviceInstallationBody,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    device = db.get(Device, str(device_id))
    if device is None:
        raise HTTPException(status_code=404, detail="device not found")
    _require_action(principal, "device.installation.update", _device_resource(db, device))
    payload = body.model_dump(mode="json")
    confirmed = _call_owning_hub(
        device,
        f"/api/v1/devices/{quote(device.local_device_id or '', safe='')}/installation",
        payload,
        principal.user_id,
    )
    installation = confirmed.get("installation")
    if not isinstance(installation, dict):
        raise HTTPException(status_code=502, detail="Local Hub did not confirm the installation")
    for field in ("latitude", "longitude"):
        confirmed_value = installation.get(field)
        if not isinstance(confirmed_value, (int, float)) or isinstance(confirmed_value, bool):
            raise HTTPException(status_code=502, detail="Local Hub did not confirm the installation")
        if abs(float(confirmed_value) - float(payload[field])) > 1e-5:
            raise HTTPException(status_code=502, detail="Local Hub did not confirm the installation")
    _apply_confirmed_local_device(device, confirmed)
    db.commit()
    return _device_view(db, device, principal, include_history=True)


@router.get("/api/v1/registration-requests")
def list_registration_requests(
    principal: Principal = Depends(require_user), db: Session = Depends(get_db)
) -> list[dict]:
    _require_action(principal, "registration_requests.read", {"type": "registration_requests"})
    statement = select(RegistrationRequest).order_by(RegistrationRequest.created_at.desc())
    if principal.role != "admin":
        statement = statement.where(RegistrationRequest.requested_by_user_id == principal.user_id)
    return [
        {
            "request_id": request.request_id,
            "device_id": request.device_id,
            "hub_id": request.hub_id,
            "status": request.status,
            "local_device_id": request.local_device_id,
            "created_at": _iso(request.created_at),
        }
        for request in db.scalars(statement)
    ]


def _ownership_scope(hub_id: str) -> tuple:
    return (
        Device.hub_id == hub_id, Device.management_source == "regional",
        Device.regional_hub_id == settings.hub_id,
    )


def _ownership_snapshot(db: Session, hub_id: str) -> str:
    """Detect edits to eligible mappings, assignments and identity data across pages."""
    # SQLite's legacy transaction mode does not start a snapshot on SELECT.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN"))
    rows = db.execute(
        select(
            Device.device_id, Device.local_device_id, DeviceOwnership.assignment_id,
            DeviceOwnership.owner_type, DeviceOwnership.owner_user_id, DeviceOwnership.owner_group_id,
            DeviceOwnership.valid_from, DeviceOwnership.valid_to,
            User.display_name, User.status, User.identity_source, User.regional_hub_id,
            Group.name, Group.status, Group.identity_source, Group.regional_hub_id,
        )
        .select_from(Device)
        .outerjoin(DeviceOwnership, DeviceOwnership.device_id == Device.device_id)
        .outerjoin(User, User.user_id == DeviceOwnership.owner_user_id)
        .outerjoin(Group, Group.group_id == DeviceOwnership.owner_group_id)
        .where(*_ownership_scope(hub_id))
        .order_by(Device.device_id, DeviceOwnership.valid_from, DeviceOwnership.assignment_id)
    )
    digest = hashlib.sha256()
    for row in rows:
        digest.update(json.dumps(tuple(row), default=str, separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


@router.get("/api/v1/local-hubs/{hub_id}/ownership")
def list_sync_ownership(
    hub_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = Query(default="oldest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    _require_hub(authorization, hub_id, db)
    version = _ownership_snapshot(db, hub_id)
    result = list_rows_page(
        db, Device, [*_ownership_scope(hub_id), Device.local_device_id.is_not(None)],
        (Device.created_at, Device.device_id),
        page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
    )
    histories = {device.device_id: [] for device in result.items}
    rows = db.scalars(
        select(DeviceOwnership)
        .where(DeviceOwnership.device_id.in_(histories))
        .order_by(DeviceOwnership.valid_from, DeviceOwnership.assignment_id)
    )
    for row in rows:
        histories[row.device_id].append({
            "assignment_id": row.assignment_id, "owner_type": row.owner_type,
            "owner_id": row.owner_user_id or row.owner_group_id,
            "valid_from": _iso(row.valid_from), "valid_to": _iso(row.valid_to),
        })
    items = []
    for device in result.items:
        history = histories[device.device_id]
        current = next((item["assignment_id"] for item in history if item["valid_to"] is None), None)
        # Each new interval adds two units. Closing an open interval adds one.
        revision = 2 * len(history) + sum(item["valid_to"] is not None for item in history)
        items.append({
            "regional_device_id": device.device_id, "local_device_id": device.local_device_id,
            "revision": revision, "current_assignment_id": current, "assignments": history,
        })
    return {
        "hub_id": hub_id, "regional_hub_id": settings.hub_id, "ownership_snapshot": version,
        "pagination": result.pagination, "items": items,
    }


@router.get("/api/v1/local-hubs/{hub_id}/owners")
def list_sync_owners(
    hub_id: str,
    owner_type: Literal["user", "group"],
    include_history: bool = False,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    _require_hub(authorization, hub_id, db)
    version = _ownership_snapshot(db, hub_id) if include_history else None
    model, identity_id, owner_id = (
        (User, User.user_id, DeviceOwnership.owner_user_id) if owner_type == "user"
        else (Group, Group.group_id, DeviceOwnership.owner_group_id)
    )
    owners = (
        select(owner_id)
        .join(Device, Device.device_id == DeviceOwnership.device_id)
        .where(
            *_ownership_scope(hub_id), DeviceOwnership.owner_type == owner_type,
        )
    )
    if not include_history:
        owners = owners.where(DeviceOwnership.valid_to.is_(None))
    result = list_rows_page(
        db, model, [
            identity_id.in_(owners), model.identity_source == "regional",
            model.regional_hub_id == settings.hub_id,
        ],
        (model.created_at, identity_id),
        page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
    )
    return {
        "regional_hub_id": settings.hub_id,
        **({"hub_id": hub_id, "ownership_snapshot": version} if include_history else {}),
        "pagination": result.pagination,
        "items": [
            {
                "identity_id": identity.user_id if isinstance(identity, User) else identity.group_id,
                "identity_type": owner_type,
                "display_name": identity.display_name if isinstance(identity, User) else identity.name,
                "status": identity.status,
                "identity_source": identity.identity_source,
                "regional_hub_id": identity.regional_hub_id,
            }
            for identity in result.items
        ],
    }


@router.get("/api/v1/local-hubs/{hub_id}/sync")
def list_sync_source_state(
    hub_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    _require_hub(authorization, hub_id, db)
    result = list_rows_page(
        db, Device,
        [
            Device.hub_id == hub_id, Device.local_device_id.is_not(None), Device.source_revision > 0,
            Device.management_source == "regional", Device.regional_hub_id == settings.hub_id,
        ],
        (Device.created_at, Device.device_id),
        page=page, page_size=page_size, order=order, snapshot_id=snapshot_id,
    )
    return {
        "regional_hub_id": settings.hub_id,
        "pagination": result.pagination,
        "items": [
            {
                "source_revision": device.source_revision,
                "management_source": device.management_source,
                "regional_hub_id": device.regional_hub_id,
                "local_device_id": device.local_device_id,
                "display_name": device.display_name,
                "node_type": device.node_type,
                "local_status": device.local_status,
                "health": device.health,
                "availability": device.availability,
                "lifecycle_state": device.lifecycle_state,
                "provisioning_state": device.provisioning_state,
                "firmware_version": device.firmware_version,
                "last_seen_at": _iso(device.last_seen_at),
                "installation": json.loads(device.installation_json or "null"),
                "availability_windows": json.loads(device.availability_windows_json or "null"),
            }
            for device in result.items
        ],
    }


_OPTIONAL_WINDOW_FIELDS = ("excluded_seconds", "reason", "explanation")


def _published_window(window: dict) -> dict:
    """Keep the original window fields. Omit new fields when they were not provided."""
    return {
        key: value
        for key, value in window.items()
        if key not in _OPTIONAL_WINDOW_FIELDS or value is not None
    }


def _sync_device_payload(incoming: DeviceSync) -> dict:
    payload = incoming.model_dump(mode="json")
    windows = payload.get("availability_windows")
    if isinstance(windows, dict):
        payload["availability_windows"] = {
            name: _published_window(window) if isinstance(window, dict) else window
            for name, window in windows.items()
        }
    for optional_field in ("display_name", "availability_windows", "management_source", "regional_hub_id"):
        if optional_field not in incoming.model_fields_set:
            payload.pop(optional_field)
    return payload


@router.post("/api/v1/local-hubs/{hub_id}/sync")
def sync_local_hub(
    hub_id: str,
    body: SyncBatchBody,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    hub = _require_hub(authorization, hub_id, db)
    # Serialize revision checks and writes across concurrent SQLite publishers.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    if any(
        device.regional_hub_id not in (None, settings.hub_id) for device in body.devices
    ):
        raise HTTPException(status_code=409, detail="device belongs to another Regional Hub")
    batch_payload = body.model_dump(mode="json")
    batch_payload["devices"] = [_sync_device_payload(incoming) for incoming in body.devices]
    canonical = json.dumps(batch_payload, sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(canonical.encode()).hexdigest()
    existing = db.scalar(
        select(SyncBatch).where(SyncBatch.hub_id == hub_id, SyncBatch.batch_id == str(body.batch_id))
    )
    if existing is not None and existing.payload_hash != payload_hash:
        raise HTTPException(status_code=409, detail="batch_id reused with different content")

    results = []
    if existing is None:
        assigned_local_ids = {
            local_device_id: device_id
            for device_id, local_device_id in db.execute(
                select(Device.device_id, Device.local_device_id).where(
                    Device.hub_id == hub_id,
                    Device.local_device_id.is_not(None),
                )
            )
        }
        for acknowledgment in body.acknowledgments:
            request = db.get(RegistrationRequest, str(acknowledgment.request_id))
            if request is None or request.hub_id != hub_id:
                raise HTTPException(status_code=404, detail="registration request not found")
            if request.status != "pending":
                if (
                    request.status == acknowledgment.outcome
                    and request.local_device_id == acknowledgment.local_device_id
                ):
                    continue
                raise HTTPException(
                    status_code=409, detail="registration request already acknowledged"
                )
            if acknowledgment.local_device_id:
                assigned_device_id = assigned_local_ids.get(acknowledgment.local_device_id)
                if assigned_device_id and assigned_device_id != request.device_id:
                    raise HTTPException(
                        status_code=409,
                        detail="Local device identity is already assigned",
                    )
                assigned_local_ids[acknowledgment.local_device_id] = request.device_id
            request.status = acknowledgment.outcome
            request.acknowledged_at = utcnow()
            request.local_device_id = acknowledgment.local_device_id
            device = db.get(Device, request.device_id)
            if device and acknowledgment.outcome == "accepted":
                device.local_device_id = acknowledgment.local_device_id
                device.registration_state = "registered"

        db.flush()
        for incoming in body.devices:
            device = db.scalar(
                select(Device).where(
                    Device.hub_id == hub_id,
                    Device.local_device_id == incoming.local_device_id,
                )
            )
            if device is None:
                device = Device(
                    hub_id=hub_id,
                    local_device_id=incoming.local_device_id,
                    node_type=incoming.node_type,
                    registration_state="synchronized",
                )
                db.add(device)
                db.flush()
            if device.management_source != "regional" or device.regional_hub_id != settings.hub_id:
                raise HTTPException(status_code=409, detail="device management source conflicts with this Hub")
            payload = _sync_device_payload(incoming)
            source_hash = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            if incoming.source_revision < device.source_revision:
                results.append(
                    {"local_device_id": incoming.local_device_id, "result": "stale_revision"}
                )
                continue
            if incoming.source_revision == device.source_revision:
                if device.source_hash and device.source_hash != source_hash:
                    raise HTTPException(
                        status_code=409,
                        detail=f"revision content conflict for {incoming.local_device_id}",
                    )
                device.last_confirmed_at = utcnow()
                device.sync_received_at = utcnow()
                results.append(
                    {"local_device_id": incoming.local_device_id, "result": "confirmed"}
                )
                continue
            if "display_name" in incoming.model_fields_set:
                device.display_name = incoming.display_name
            device.node_type = incoming.node_type
            device.source_revision = incoming.source_revision
            device.source_hash = source_hash
            device.source_updated_at = incoming.source_updated_at.astimezone(UTC)
            device.last_confirmed_at = utcnow()
            device.sync_received_at = utcnow()
            device.local_status = incoming.local_status
            device.health = incoming.health
            device.availability = incoming.availability
            device.lifecycle_state = incoming.lifecycle_state
            device.provisioning_state = incoming.provisioning_state
            device.firmware_version = incoming.firmware_version
            device.last_seen_at = incoming.last_seen_at and incoming.last_seen_at.astimezone(UTC)
            if "availability_windows" in incoming.model_fields_set:
                windows = payload["availability_windows"]
                device.availability_windows_json = (
                    json.dumps(windows, sort_keys=True) if windows is not None else None
                )
            device.installation_json = (
                json.dumps(
                    incoming.installation.model_dump(
                        mode="json", exclude_none=True
                    ),
                    sort_keys=True,
                )
                if incoming.installation is not None
                else None
            )
            results.append(
                {"local_device_id": incoming.local_device_id, "result": "updated"}
            )

        for confirmation in body.confirmations:
            device = db.scalar(
                select(Device).where(
                    Device.hub_id == hub_id,
                    Device.local_device_id == confirmation.local_device_id,
                )
            )
            if (device is None or device.management_source != "regional"
                    or device.regional_hub_id != settings.hub_id):
                results.append(
                    {"local_device_id": confirmation.local_device_id, "result": "unknown_device"}
                )
            elif device.source_revision == confirmation.source_revision:
                device.last_confirmed_at = utcnow()
                device.sync_received_at = utcnow()
                results.append(
                    {"local_device_id": confirmation.local_device_id, "result": "confirmed"}
                )
            else:
                results.append(
                    {"local_device_id": confirmation.local_device_id, "result": "revision_mismatch"}
                )
        db.add(
            SyncBatch(hub_id=hub_id, batch_id=str(body.batch_id), payload_hash=payload_hash)
        )
    else:
        results = [{"batch_id": str(body.batch_id), "result": "duplicate"}]

    hub.last_sync_at = utcnow()
    pending = db.scalars(
        select(RegistrationRequest).where(
            RegistrationRequest.hub_id == hub_id,
            RegistrationRequest.status == "pending",
        ).order_by(RegistrationRequest.created_at)
    ).all()
    db.commit()
    return {
        "protocol_version": 1,
        "batch_id": str(body.batch_id),
        "full_snapshot": body.full_snapshot,
        "results": results,
        "registration_requests": [
            {
                "request_id": request.request_id,
                "regional_device_id": request.device_id,
                "node_type": device.node_type,
                **({"chip_mac": device.chip_mac} if device.chip_mac else {}),
            }
            for request in pending
            if (device := db.get(Device, request.device_id)) is not None
        ],
    }


@router.get("/api/v1/firmware/catalog")
def list_firmware_catalog(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    status: Literal["candidate", "registered"] | None = Query(default=None),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "firmware.catalog.read", {"type": "firmware_catalog"})
    return firmware_catalog.list_entries_page(
        db, FIRMWARE_CATALOG_DIR, page=page, page_size=page_size, order=order,
        snapshot_id=snapshot_id, status=status,
    )


@router.get("/api/v1/firmware/catalog/{firmware_id}")
def get_firmware_metadata(
    firmware_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "firmware.catalog.read", {"type": "firmware_catalog"})
    try:
        entry = firmware_catalog.get_entry(
            db, FIRMWARE_CATALOG_DIR, firmware_id, include_candidate=True
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware not found") from None
    return firmware_catalog.public_entry(entry, FIRMWARE_CATALOG_DIR)


@router.get("/api/v1/firmware/catalog/{firmware_id}/artifact")
def download_firmware_artifact(
    firmware_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    _require_action(principal, "firmware.catalog.read", {"type": "firmware_catalog"})
    try:
        entry = firmware_catalog.get_entry(
            db, FIRMWARE_CATALOG_DIR, firmware_id, include_candidate=True
        )
        firmware_catalog.verify_artifact_integrity(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware not found") from None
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
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    action = (
        "firmware.deploy.flash.candidate.read"
        if allow_candidate
        else "firmware.deploy.flash.read"
    )
    _require_action(
        principal, action, {"type": "firmware_catalog"}
    )
    try:
        entry = firmware_catalog.get_entry(
            db, FIRMWARE_CATALOG_DIR, firmware_id, include_candidate=allow_candidate
        )
        return firmware_catalog.get_flash_manifest(entry, FIRMWARE_CATALOG_DIR)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware not found") from None
    except firmware_catalog.FirmwareArtifactIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except firmware_catalog.FirmwarePlatformUnsupported as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get(
    "/api/v1/firmware/catalog/{firmware_id}/flash-images/{component_name}"
)
def download_firmware_flash_image(
    firmware_id: str,
    component_name: str,
    allow_candidate: bool = Query(default=False),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> Response:
    action = (
        "firmware.deploy.flash.candidate.read"
        if allow_candidate
        else "firmware.deploy.flash.read"
    )
    _require_action(
        principal, action, {"type": "firmware_catalog"}
    )
    try:
        entry = firmware_catalog.get_entry(
            db, FIRMWARE_CATALOG_DIR, firmware_id, include_candidate=allow_candidate
        )
        image, digest = firmware_catalog.get_flash_image(
            entry, FIRMWARE_CATALOG_DIR, component_name
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware image not found") from None
    except firmware_catalog.FirmwareArtifactIntegrityError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return Response(
        content=image,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store", "X-Content-SHA256": digest},
    )


@router.post("/api/v1/firmware/catalog", status_code=201)
async def upload_firmware_candidate(
    firmware: UploadFile = File(),
    metadata: UploadFile = File(),
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "firmware.catalog.upload", {"type": "firmware_catalog"})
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
            db, FIRMWARE_CATALOG_DIR, firmware_id, bundle, metadata_bytes
        )
    except firmware_catalog.FirmwareAlreadyExists as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except firmware_catalog.InvalidFirmwareBundle as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(
            status_code=422, detail="Metadata sidecar must contain valid UTF-8 JSON."
        ) from None
    return firmware_catalog.public_entry(entry, FIRMWARE_CATALOG_DIR)


@router.post("/api/v1/firmware/catalog/{firmware_id}/promote")
def promote_firmware_candidate(
    firmware_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(principal, "firmware.catalog.promote", {"type": "firmware_catalog"})
    try:
        return firmware_catalog.promote_entry(db, FIRMWARE_CATALOG_DIR, firmware_id)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware not found") from None


@router.post("/api/v1/firmware/catalog/{firmware_id}/unregister")
def return_firmware_to_candidate(
    firmware_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> dict:
    _require_action(
        principal, "firmware.catalog.unpromote", {"type": "firmware_catalog"}
    )
    try:
        return firmware_catalog.return_to_candidate(
            db, FIRMWARE_CATALOG_DIR, firmware_id
        )
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware entry not found") from None
    except firmware_catalog.FirmwareDeploymentInProgress as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.delete("/api/v1/firmware/catalog/{firmware_id}", status_code=204)
def delete_firmware_entry(
    firmware_id: str,
    principal: Principal = Depends(require_user),
    db: Session = Depends(get_db),
) -> None:
    _require_action(
        principal, "firmware.catalog.delete", {"type": "firmware_catalog"}
    )
    try:
        firmware_catalog.delete_entry(db, FIRMWARE_CATALOG_DIR, firmware_id)
    except firmware_catalog.FirmwareNotFound:
        raise HTTPException(status_code=404, detail="firmware entry not found") from None
