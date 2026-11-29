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

security = SecurityHost(engine)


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
        security.collector.submit(Use(credential, None))


def record_peer_generation(reference: str, actor: str, *, rotated: bool) -> None:
    credential = security.handle("peer", reference)
    if credential is not None:
        security.collector.submit(AuditEvent(
            occurred_at=datetime.now(UTC), kind="credential_rotated" if rotated else "credential_created",
            outcome="success", credential_id=credential, principal_id=actor,
        ))


def principals():
    with SessionLocal() as db:
        for row in db.scalars(select(User)):
            yield Principal(id=row.user_id, kind="human", label=row.display_name, status=row.status)
        for row in db.scalars(select(LocalHub)):
            yield Principal(id=row.hub_id, kind="hub", label=row.name, status=row.status)


def credentials():
    generations = security.audit.generations()
    with SessionLocal() as db:
        for row in db.scalars(select(User).where(User.password_hash.is_not(None))):
            yield Credential(
                id=security.handle("password", row.password_hash), principal_id=row.user_id,
                purpose="sign in", method="password", direction="inbound", status=row.status,
                tracking="available",
            )
        for row in db.scalars(select(LoginSession)):
            expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
            yield Credential(
                id=security.handle("session", row.token_hash), principal_id=row.user_id,
                purpose="API session", method="bearer session", direction="inbound",
                status="active" if expires > datetime.now(UTC) else "expired",
                created_at=row.created_at, expires_at=expires, tracking="available",
            )
        for row in db.scalars(select(LocalHub)):
            prefix = row.hub_id.upper().replace("-", "_")
            token = os.getenv(f"{prefix}_API_TOKEN", "")
            if token and os.getenv(f"{prefix}_API_URL"):
                credential, handled = security.resolve(row.hub_id, token)
                if handled and credential is not None:
                    state = security.binding_states.get(credential.id, "unavailable")
                    yield Credential(
                        id=credential.id, principal_id=row.hub_id, purpose=credential.purpose,
                        method=credential.method, direction=credential.direction,
                        generation=credential.generation, epoch=credential.epoch,
                        binding_state=state, correlation="unverified", status="configured",
                        tracking="available" if state in {"established", "initialized"} else "unavailable",
                    )
                else:
                    yield Credential(
                        id=security.handle("outbound peer", outbound_reference(row.hub_id, token)),
                        principal_id=row.hub_id, purpose="peer API client", method="bearer",
                        direction="outbound", status="configured", tracking="available",
                    )
            credential_id = security.handle("peer", row.api_token_hash)
            event = generations.get(credential_id)
            yield Credential(
                id=credential_id, principal_id=row.hub_id,
                created_at=event.occurred_at if event else None,
                created_by=event.principal_id if event else None,
                rotated_at=event.occurred_at if event and event.kind == "credential_rotated" else None,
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
        "regional.authz", "a054f183365b2f18d9edbb589d76197391474c9746afaa8a7725796737d8ef45",
    )


inventory = Inventory(principals, credentials, policies, roles, bindings, conditions, policy_revision)
