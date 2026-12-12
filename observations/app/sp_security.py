"""Observations adapters for the Sensor Platform security capability."""

import os

from sensor_platform.security.contracts import Inventory, PolicyDescription, Principal
from sensor_platform.security.host import SecurityHost
from sensor_platform.security.instrumentation import authorize_current
from sensor_platform.security.policy_revision import read_policy_revision

from app.config import settings
from app.db import engine

SECURITY_BASE_PATH = "/api/v1/security/observations"
SERVICE_ID = "observations"
# Both Local participants use the deployment's shared dbmap.authz module.
POLICY_DIGEST = "6e821184f6de1682d74d6e91eef3f168660eeae86df8dcf2237d59355c3ac466"

security = SecurityHost(engine, application_revision=os.getenv("SP_APPLICATION_REVISION"))


def track(source: str, reference: str) -> None:
    if security.attribute_reference(source, reference):
        return
    authorize_current(security.handle(source, reference))


def track_configured(subject: str) -> None:
    rows = security.configured_credentials()
    if rows is None:
        return
    for row in rows:
        if row.principal_id != subject or row.direction != "inbound":
            continue
        secret = os.environ.get(row.secret_env, "")
        if secret:
            track(row.principal_id, secret)
            return


def require_security_identity() -> None:
    """Fail startup unless this process is the observations participant."""
    security.refresh()
    identity = security.public_identity()
    if identity.get("service_id") != SERVICE_ID:
        raise RuntimeError(
            "SP_SECURITY_SERVICE_ID must be observations and must match "
            "a participant in the mounted security configuration"
        )
    if security.api_prefix() != SECURITY_BASE_PATH:
        raise RuntimeError(
            "Observations security base_path must be /api/v1/security/observations"
        )


def principals():
    rows = security.configured_credentials()
    if rows is None:
        return
    for row in rows:
        view = security.configured_view(row)
        yield Principal(
            id=row.principal_id,
            kind="human",
            label=row.purpose,
            status=view.status,
        )


def credentials():
    rows = security.configured_credentials()
    if rows is None:
        return
    for row in rows:
        yield security.configured_view(row)


def policies():
    yield PolicyDescription(
        id="admin",
        layer="policy",
        action="*",
        predicate="Authenticated administrator",
        enforcement="enforced",
    )
    yield PolicyDescription(
        id="admin/security.read",
        layer="policy",
        action="security.read",
        predicate="Authenticated administrator",
        enforcement="enforced",
    )
    for action in (
        "map_objects.read",
        "map_objects.write",
        "map_objects.delete",
        "events.write",
    ):
        yield PolicyDescription(
            id=f"admin/{action}",
            layer="policy",
            action=action,
            predicate="Authenticated administrator",
            enforcement="enforced",
        )
    for role, predicate in (("admin", "Authenticated administrator"), ("viewer", "Authenticated viewer")):
        yield PolicyDescription(
            id=f"{role}/observations.read", layer="policy", action="observations.read",
            predicate=predicate, enforcement="enforced",
        )
        yield PolicyDescription(
            id=f"{role}/events.read", layer="policy", action="events.read",
            predicate=predicate, enforcement="enforced",
        )
    yield PolicyDescription(
        id="viewer/map_objects.read",
        layer="policy",
        action="map_objects.read",
        predicate="Authenticated viewer",
        enforcement="enforced",
    )


def roles():
    return (
        {"id": role, "description": f"Existing {role} role"}
        for role in ("admin", "viewer")
    )


def bindings():
    rows = security.configured_credentials()
    if rows is None:
        return
    for row in rows:
        if row.direction != "inbound":
            continue
        view = security.configured_view(row)
        if view.status in {"absent", "disabled"}:
            continue
        yield {
            "principal_id": row.principal_id,
            "role_id": row.principal_id.removeprefix("local-"),
        }


def conditions():
    yield PolicyDescription(
        id="source-allowlist",
        layer="configuration",
        action="IP address or CIDR restriction",
        predicate="Principal and credential allowlist enforcement is unavailable",
        enforcement="unsupported",
    )


def policy_revision():
    return read_policy_revision(
        settings.opa_decision_url,
        settings.opa_ca_file,
        settings.opa_timeout_s,
        "dbmap.authz",
        POLICY_DIGEST,
    )


inventory = Inventory(
    principals,
    credentials,
    policies,
    roles,
    bindings,
    conditions,
    policy_revision,
)
