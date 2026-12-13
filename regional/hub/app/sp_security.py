"""Regional Hub adapters for the Sensor Platform security capability."""

import os
from datetime import UTC, datetime

from sensor_platform.security.audit import AuditEvent
from sensor_platform.security.contracts import (
    Credential,
    Inventory,
    PolicyDescription,
    Principal,
)
from sensor_platform.security.host import SecurityHost
from sensor_platform.security.instrumentation import authorize_current
from sensor_platform.security.policy_revision import read_policy_revision
from sensor_platform.security.usage import Use
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import LocalHub, LoginSession, User

security = SecurityHost(engine, application_revision=os.getenv("SP_APPLICATION_REVISION"))


def track(source: str, reference: str) -> None:
    if security.attribute_reference(source, reference):
        return
    authorize_current(security.handle(source, reference))


def outbound_reference(hub_id: str, token: str) -> str:
    return f"{hub_id}/{token}"


def track_outbound(hub_id: str, token: str) -> None:
    if security.submit_use(hub_id, token):
        return
    credential = security.handle("outbound peer", outbound_reference(hub_id, token))
    if credential is not None:
        security.collector.submit(Use(credential, None, None, None, datetime.now(UTC)))


def record_peer_generation(hub, actor: str, *, rotated: bool) -> None:
    credential_id = hub.security_credential_id or security.handle("peer", hub.api_token_hash)
    if credential_id is not None:
        security.collector.submit(AuditEvent(
            occurred_at=datetime.now(UTC), first_seen=datetime.now(UTC),
            kind="credential", outcome="success", credential_id=credential_id,
            principal_id=actor,
            reason="credential_rotated" if rotated else "credential_created",
            operation="credential.rotate" if rotated else "credential.create",
            protocol="https", context="recorded", source_state="unavailable",
            service_id=security.collector.service_id,
        ))


def track_enrollment(hub) -> None:
    if hub.security_credential_id and hub.security_generation and hub.security_epoch:
        authorize_current(hub.security_credential_id, hub.security_generation, hub.security_epoch)
        return
    track("peer", hub.api_token_hash)


def principals():
    seen: set[str] = set()
    with SessionLocal() as db:
        for row in db.scalars(select(User)):
            yield Principal(id=row.user_id, kind="human", label=row.display_name, status=row.status)
        for row in db.scalars(select(LocalHub)):
            seen.add(row.hub_id)
            yield Principal(id=row.hub_id, kind="hub", label=row.name, status=row.status)
    rows = security.configured_credentials()
    if rows is None:
        return
    for row in rows:
        if row.direction != "outbound" or row.principal_id in seen:
            continue
        view = security.configured_view(row)
        yield Principal(id=row.principal_id, kind="hub", label=row.purpose, status=view.status)


def _configured_outbound_principals() -> set[str]:
    rows = security.configured_credentials()
    if rows is None:
        return set()
    return {row.principal_id for row in rows if row.direction == "outbound"}


def _recorded_lifecycle(credential_id: str, marks: dict) -> tuple:
    created, rotated = marks.get(credential_id, (None, None))
    return (
        created.occurred_at if created is not None else None,
        created.principal_id if created is not None else None,
        rotated.occurred_at if rotated is not None else None,
    )


def credentials():
    marks = security.audit.credential_lifecycle()
    rows = security.configured_credentials()
    if rows is not None:
        for row in rows:
            if row.direction == "inbound" and row.method == "bearer":
                yield security.configured_view(row)
            elif row.direction == "outbound":
                yield security.configured_view(row, connected=True)
    with SessionLocal() as db:
        for row in db.scalars(select(User).where(User.password_hash.is_not(None))):
            yield Credential(
                id=security.handle("password", row.password_hash), principal_id=row.user_id,
                purpose="sign in", method="password", direction="inbound", status=row.status,
                created_at=row.created_at, tracking="available",
            )
        for row in db.scalars(select(LoginSession)):
            expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            yield Credential(
                id=security.handle("session", row.token_hash), principal_id=row.user_id,
                purpose="API session", method="bearer session", direction="inbound",
                status="active" if expires > datetime.now(UTC) else "expired",
                created_at=row.created_at, expires_at=expires, tracking="available",
            )
        configured_outbound = _configured_outbound_principals()
        for row in db.scalars(select(LocalHub)):
            prefix = row.hub_id.upper().replace("-", "_")
            token = os.getenv(f"{prefix}_API_TOKEN", "")
            if row.hub_id not in configured_outbound and token and os.getenv(f"{prefix}_API_URL"):
                yield Credential(
                    id=security.handle("outbound peer", outbound_reference(row.hub_id, token)),
                    principal_id=row.hub_id, purpose="peer API client", method="bearer",
                    direction="outbound", status="configured", tracking="available",
                )
            if row.security_credential_id and row.security_generation and row.security_epoch:
                created_at, created_by, rotated_at = _recorded_lifecycle(row.security_credential_id, marks)
                yield Credential(
                    id=row.security_credential_id, principal_id=row.hub_id,
                    created_at=created_at, created_by=created_by, rotated_at=rotated_at,
                    purpose="peer synchronization", method="bearer", direction="inbound",
                    status=row.status, generation=row.security_generation, epoch=row.security_epoch,
                    binding_state="established", correlation="unverified", tracking="available",
                )
                continue
            credential_id = security.handle("peer", row.api_token_hash)
            created_at, created_by, rotated_at = _recorded_lifecycle(credential_id, marks)
            yield Credential(
                id=credential_id, principal_id=row.hub_id,
                created_at=created_at, created_by=created_by, rotated_at=rotated_at,
                purpose="peer synchronization", method="bearer", direction="inbound",
                status=row.status, tracking="available",
            )


def policies():
    yield PolicyDescription(
        id="admin", layer="policy", action="*", predicate="Authenticated administrator",
        enforcement="enforced",
    )
    yield PolicyDescription(
        id="admin/security.read", layer="policy", action="security.read",
        predicate="Authenticated administrator", enforcement="enforced",
    )
    yield PolicyDescription(
        id="peer-sync", layer="application", action="peer synchronization",
        predicate="Active enrolled peer authenticated for its own Hub ID", enforcement="enforced",
    )

    member_actions = {
        "session.read": "Authenticated account",
        "hub.status.read": "Authenticated account",
        "users.read": "Authenticated account, with member directory visibility filtered by the handler",
        "groups.read": "Authenticated account, with group visibility filtered by the handler",
        "hubs.read": "Authenticated account",
        "devices.list": "Authenticated account, with device visibility filtered by the handler",
        "registration_requests.read": "Authenticated account, with handler-level filtering",
        "firmware.catalog.read": "Authenticated account",
        "firmware.deploy.flash.read": "Authenticated account, subject to firmware availability",
        "groups.create": "Authenticated member",
        "device.read": "Member is the direct owner or a member of the owning group",
        "device.member_reference.read": "Member is the direct owner or a member of the owning group",
        "device.registration.request": "Proposed owner is the member or an editable group",
        "device.metadata.update": "Member owns the device and can manage its current owner",
        "device.lifecycle.update": "Member owns the device and can manage its current owner; Local Hub remains authoritative",
        "device.installation.update": "Member owns the device and can manage its current owner; Local Hub remains authoritative",
        "device.ownership.update": "Member can manage the current owner and the proposed owner is self or editable group",
    }
    for action, predicate in member_actions.items():
        yield PolicyDescription(
            id=f"member/{action}", layer="policy and application", action=action,
            predicate=predicate, enforcement="enforced",
        )


def bindings():
    with SessionLocal() as db:
        for row in db.scalars(select(User)):
            yield {"principal_id": row.user_id, "role_id": row.role}


def roles():
    return ({"id": role, "description": f"Existing {role} role"} for role in ("admin", "member"))


def conditions():
    yield PolicyDescription(
        id="source-allowlist", layer="configuration", action="IP address or CIDR restriction",
        predicate="Principal and credential allowlist enforcement is unavailable",
        enforcement="unsupported",
    )


def policy_revision():
    return read_policy_revision(
        settings.opa_decision_url, settings.opa_ca_file, settings.opa_timeout_s,
        "regional.authz", "4991c2d7f2831129173662b1c95022aff87d28f65b612bdfb3db9a6c74a6407a",
    )


inventory = Inventory(principals, credentials, policies, roles, bindings, conditions, policy_revision)
