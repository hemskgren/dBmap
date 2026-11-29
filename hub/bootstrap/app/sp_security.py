"""Local Hub adapters for the Sensor Platform security capability."""

from sensor_platform.security.contracts import (
    Credential,
    Inventory,
    PolicyDescription,
    Principal,
)
from sensor_platform.security.host import SecurityHost
from sensor_platform.security.instrumentation import authorize_current
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import BootstrapToken, Node, NodeCredential

security = SecurityHost(engine)


def configured_credentials():
    for principal, purpose, secret, active in (
        ("local-admin", "administration", settings.admin_token, True),
        ("local-viewer", "read access", settings.viewer_token, True),
        ("regional-service", "peer integration", settings.regional_token, settings.regional_inbound_configured()),
    ):
        if secret:
            yield principal, purpose, secret, active


def track(source: str, reference: str) -> None:
    authorize_current(security.handle(source, reference))


def track_configured(subject: str) -> None:
    for principal, _purpose, secret, _active in configured_credentials():
        if principal == subject:
            track(principal, secret)
            return


def principals():
    for principal, purpose, _secret, active in configured_credentials():
        yield Principal(
            id=principal, kind="hub" if principal == "regional-service" else "human",
            label=purpose, status="active" if active else "disabled",
        )
    if settings.regional_hub_token:
        yield Principal(id="outbound-regional", kind="hub", label="Regional peer", status="configured")
    with SessionLocal() as db:
        for node in db.scalars(select(Node)):
            yield Principal(id=node.node_id, kind="device", label=node.node_id, status=node.lifecycle_state)


def credentials():
    for principal, purpose, secret, active in configured_credentials():
        yield Credential(
            id=security.handle(principal, secret), principal_id=principal, purpose=purpose,
            method="bearer", direction="inbound", status="active" if active else "disabled",
            tracking="available",
        )
    if settings.regional_hub_token:
        yield Credential(
            id=security.handle("outbound-regional", settings.regional_hub_token),
            principal_id="outbound-regional", purpose="peer synchronization",
            method="bearer", direction="outbound", status="configured",
        )
    with SessionLocal() as db:
        for row in db.scalars(select(BootstrapToken)):
            yield Credential(
                id=security.handle("bootstrap", row.token_hash), principal_id=row.node_id,
                purpose="device provisioning", method="bootstrap", direction="inbound",
                status="consumed" if row.consumed_at else "active", created_at=row.created_at,
                tracking="available",
            )
        for row in db.scalars(select(NodeCredential)):
            if row.device_api_token_hash:
                yield Credential(
                    id=security.handle("device", row.device_api_token_hash), principal_id=row.node_id,
                    purpose="device firmware access", method="bearer", direction="inbound",
                    status="active", created_at=row.device_api_issued_at, tracking="available",
                )
            yield Credential(
                id=security.handle("mqtt", f"{row.mqtt_username}/{row.issued_at.isoformat()}"),
                principal_id=row.node_id, purpose="device broker access", method="mqtt password",
                direction="inbound", status="issued", created_at=row.issued_at,
            )


def policies():
    yield PolicyDescription(
        id="admin", layer="policy", action="*", predicate="Authenticated administrator",
        enforcement="enforced",
    )
    yield PolicyDescription(
        id="device-firmware", layer="application", action="device firmware access",
        predicate="Active registered device authenticated for its own Desired state",
        enforcement="enforced",
    )

    yield PolicyDescription(
        id="viewer", layer="policy", action="documented read actions",
        predicate="Authenticated viewer with an action allowed by deployed policy", enforcement="enforced",
    )
    yield PolicyDescription(
        id="ownership", layer="policy", action="device owner access",
        predicate="Owner predicates require a routable ordinary-user authentication path",
        enforcement="unreachable",
    )


def bindings():
    for subject, _purpose, _secret, _active in configured_credentials():
        yield {"principal_id": subject, "role_id": subject.removeprefix("local-")}


def roles():
    return ({"id": role, "description": f"Existing {role} role"} for role in ("admin", "viewer", "regional-service"))


def conditions():
    yield PolicyDescription(
        id="source-allowlist", layer="configuration", action="IP address or CIDR restriction",
        predicate="Principal and credential allowlist enforcement is unavailable",
        enforcement="unsupported",
    )


inventory = Inventory(principals, credentials, policies, roles, bindings, conditions)

