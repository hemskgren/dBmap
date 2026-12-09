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

security = SecurityHost(engine, application_revision=os.getenv("SP_APPLICATION_REVISION"))
outbound_available = False


@contextmanager
def local_outbound():
    global outbound_available
    path = os.getenv("SP_SECURITY_OUTBOUND_SOCKET", "")
    token = settings.regional_hub_token
    handled = False
    credential_id = None
    if token:
        _credential, handled = security.resolve("outbound-regional", token)
        if not handled:
            credential_id = security.handle("outbound-regional", token)
    if not path or not token or (not handled and credential_id is None):
        yield
        return
    from contextlib import ExitStack

    with ExitStack() as stack:
        try:
            def accepted():
                if security.submit_use("outbound-regional", token):
                    return
                if credential_id is not None:
                    security.collector.submit(Use(credential_id, None, None, None, datetime.now(UTC)))

            stack.enter_context(outbound_receiver(path, token, accepted))
        except OSError:
            security.collector.loss_observed = True
        else:
            outbound_available = True
        try:
            yield
        finally:
            outbound_available = False


def configured_credentials():
    rows = security.configured_credentials()
    if rows is not None:
        for row in rows:
            secret = security._secret(row)
            if not secret:
                continue
            yield row.principal_id, row.purpose, secret, not security.optional_disabled(row)
        return
    for principal, purpose, secret, active in (
        ("local-admin", "administration", settings.admin_token, True),
        ("local-viewer", "read access", settings.viewer_token, True),
        ("regional-service", "peer integration", settings.regional_token, settings.regional_inbound_configured()),
    ):
        if secret:
            yield principal, purpose, secret, active


def track(source: str, reference: str) -> None:
    if security.attribute_reference(source, reference):
        return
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
            occurred_at=datetime.now(UTC), first_seen=datetime.now(UTC),
            kind="credential", outcome="success", credential_id=credential,
            reason="credential_rotated", operation="credential.rotate",
            protocol="https", context="recorded", source_state="unavailable",
            service_id=security.collector.service_id,
        ))


def principals():
    rows = security.configured_credentials()
    if rows is not None:
        for row in rows:
            view = security.configured_view(row)
            kind = "hub" if row.direction == "outbound" or row.principal_id == "regional-service" else "human"
            yield Principal(id=row.principal_id, kind=kind, label=row.purpose, status=view.status)
        with SessionLocal() as db:
            for node in db.scalars(select(Node)):
                yield Principal(id=node.node_id, kind="device", label=node.node_id, status=node.lifecycle_state)
        return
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


def _configured_credential(principal: str, secret: str, **fields) -> Credential | None:
    credential, handled = security.resolve(principal, secret)
    if not handled or credential is None:
        return None
    state = security.binding_states.get(credential.id, "unavailable")
    connected = fields.pop("connected", True)
    attributable = state in {"established", "initialized"}
    return Credential(
        id=credential.id, principal_id=principal, purpose=credential.purpose,
        method=credential.method, direction=credential.direction,
        generation=credential.generation, epoch=credential.epoch,
        binding_state=state, correlation="unverified",
        tracking="available" if connected and attributable else "unavailable",
        **fields,
    )


def credentials():
    generations = security.audit.generations()
    rows = security.configured_credentials()
    if rows is not None:
        for row in rows:
            connected = outbound_available if row.direction == "outbound" else True
            yield security.configured_view(row, connected=connected)
    else:
        for principal, purpose, secret, active in configured_credentials():
            configured = _configured_credential(
                principal, secret, status="active" if active else "disabled",
            )
            if configured is not None:
                yield configured
                continue
            yield Credential(
                id=security.handle(principal, secret), principal_id=principal, purpose=purpose,
                method="bearer", direction="inbound", status="active" if active else "disabled",
                tracking="available",
            )
        if settings.regional_hub_token:
            configured = _configured_credential(
                "outbound-regional", settings.regional_hub_token, status="configured",
                connected=outbound_available,
            )
            if configured is not None:
                yield configured
            else:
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
            from app.mqtt_telemetry import active_broker

            channel = active_broker()
            yield Credential(
                id=security.handle("mqtt", f"{row.mqtt_username}/{row.issued_at.isoformat()}"),
                principal_id=row.node_id, purpose="device broker access", method="mqtt password",
                direction="inbound", status="issued", created_at=row.issued_at,
                tracking="available" if channel and channel.broker_tracking() == "available" else "unavailable",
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
        ("nodes.update_lifecycle", "nodes"), ("nodes.update_installation", "nodes"),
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
    rows = security.configured_credentials()
    if rows is not None:
        for row in rows:
            if row.direction != "inbound":
                continue
            view = security.configured_view(row)
            if view.status in {"absent", "disabled"}:
                continue
            yield {"principal_id": row.principal_id, "role_id": row.principal_id.removeprefix("local-")}
        return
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
        "dbmap.authz", "4337ec8148cbfb85d9f15b0c5e921915aca1af08e1b567ad9b5b5ff550aac2ff",
    )


inventory = Inventory(principals, credentials, policies, roles, bindings, conditions, policy_revision)
