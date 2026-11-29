"""Local Hub adapters for the Sensor Platform security capability."""

import os
from contextlib import contextmanager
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
from sensor_platform.security.outbound import outbound_receiver
from sensor_platform.security.policy_revision import read_policy_revision
from sensor_platform.security.usage import Use
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import BootstrapToken, Node, NodeCredential

security = SecurityHost(engine)
outbound_available = False


@contextmanager
def local_outbound():
    global outbound_available
    path = os.getenv("SP_SECURITY_OUTBOUND_SOCKET", "")
    token = settings.regional_hub_token
    credential_id = security.handle("outbound-regional", token) if token else None
    if not path or credential_id is None:
        yield
        return
    from contextlib import ExitStack

    with ExitStack() as stack:
        try:
            stack.enter_context(outbound_receiver(
                path, token, lambda: security.collector.submit(Use(credential_id, None)),
            ))
        except OSError:
            security.collector.loss_observed = True
        else:
            outbound_available = True
        try:
            yield
        finally:
            outbound_available = False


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


def record_rotation(source: str, reference: str) -> None:
    credential = security.handle(source, reference)
    if credential is not None:
        security.collector.submit(AuditEvent(
            occurred_at=datetime.now(UTC), kind="credential_rotated",
            outcome="success", credential_id=credential,
        ))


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
    generations = security.audit.generations()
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
            tracking="available" if outbound_available else "unavailable",
        )
    with SessionLocal() as db:
        for row in db.scalars(select(BootstrapToken)):
            credential_id = security.handle("bootstrap", row.token_hash)
            event = generations.get(credential_id)
            yield Credential(
                id=credential_id, principal_id=row.node_id,
                rotated_at=event.occurred_at if event else None,
                purpose="device provisioning", method="bootstrap", direction="inbound",
                status="consumed" if row.consumed_at else "active", created_at=row.created_at,
                tracking="available",
            )
        for row in db.scalars(select(NodeCredential)):
            if row.device_api_token_hash:
                credential_id = security.handle("device", row.device_api_token_hash)
                event = generations.get(credential_id)
                yield Credential(
                    id=credential_id, principal_id=row.node_id,
                    rotated_at=event.occurred_at if event else None,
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

    for action in (
        "session.read", "devices.list_summary", "nodes.read_detail", "nodes.lookup_chip",
        "hub.status.read", "operations.status.read", "operations.events.read",
        "operations.details.read", "operations.logs.read", "observations.read",
        "users.read", "groups.read", "firmware.catalog.read", "analysis.scratch.read",
    ):
        yield PolicyDescription(
            id=f"viewer/{action}", layer="policy", action=action,
            predicate="Authenticated viewer", enforcement="enforced",
        )
    for action, scope in (
        ("regional.integration.read", "regional integration"),
        ("nodes.lookup_chip", "nodes"), ("nodes.create", "nodes"),
        ("identities.import_regional", "users"),
    ):
        yield PolicyDescription(
            id=f"peer/{action}", layer="policy", action=action,
            predicate=f"Enabled Regional service credential scoped to {scope}", enforcement="enforced",
        )
    for action, predicate in (
        ("devices.list_summary", "Authenticated ordinary user"),
        ("nodes.read_detail", "Resource owner matches the authenticated ordinary user"),
        ("provisioning.create", "Pending device count is below the ordinary user's provisioning limit"),
    ):
        yield PolicyDescription(
            id=f"user/{action}", layer="policy", action=action,
            predicate=predicate, enforcement="unreachable",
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


def policy_revision():
    return read_policy_revision(
        settings.opa_decision_url, settings.opa_ca_file, settings.opa_timeout_s,
        "dbmap.authz", "ef6c2e9a476dec3dd1e9272560fa328b112c90759a94ee5fd23c91bbb0fbb2b3",
    )


inventory = Inventory(principals, credentials, policies, roles, bindings, conditions, policy_revision)
