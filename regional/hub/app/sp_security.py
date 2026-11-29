"""Regional Hub adapters for the Sensor Platform security capability."""

import os
from datetime import UTC, datetime

from sensor_platform.security.contracts import (
    Credential,
    Inventory,
    PolicyDescription,
    Principal,
)
from sensor_platform.security.host import SecurityHost
from sensor_platform.security.instrumentation import authorize_current
from sensor_platform.security.usage import Use
from sqlalchemy import select

from app.db import SessionLocal, engine
from app.models import LocalHub, LoginSession, User

security = SecurityHost(engine)


def track(source: str, reference: str) -> None:
    authorize_current(security.handle(source, reference))


def outbound_reference(hub_id: str, token: str) -> str:
    return f"{hub_id}/{token}"


def track_outbound(hub_id: str, token: str) -> None:
    credential = security.handle("outbound peer", outbound_reference(hub_id, token))
    if credential is not None:
        security.collector.submit(Use(credential, None))


def principals():
    with SessionLocal() as db:
        for row in db.scalars(select(User)):
            yield Principal(id=row.user_id, kind="human", label=row.display_name, status=row.status)
        for row in db.scalars(select(LocalHub)):
            yield Principal(id=row.hub_id, kind="hub", label=row.name, status=row.status)


def credentials():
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
                yield Credential(
                    id=security.handle("outbound peer", outbound_reference(row.hub_id, token)),
                    principal_id=row.hub_id, purpose="peer API client", method="bearer",
                    direction="outbound", status="configured", tracking="available",
                )
            yield Credential(
                id=security.handle("peer", row.api_token_hash), principal_id=row.hub_id,
                purpose="peer synchronization", method="bearer", direction="inbound",
                status=row.status, tracking="available",
            )


def policies():
    yield PolicyDescription(
        id="admin", layer="policy", action="*", predicate="Authenticated administrator",
        enforcement="enforced",
    )
    yield PolicyDescription(
        id="peer-sync", layer="application", action="peer synchronization",
        predicate="Active enrolled peer authenticated for its own Hub ID", enforcement="enforced",
    )

    yield PolicyDescription(
        id="member", layer="policy and application", action="member access",
        predicate="Existing grants depend on membership, ownership and handler filters",
        enforcement="enforced",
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


inventory = Inventory(principals, credentials, policies, roles, bindings, conditions)

