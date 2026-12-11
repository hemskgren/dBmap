"""Optional Local Hub adapter for MQTT authentication telemetry.

The directory is unset unless an operator configures ``SP_MQTT_TELEMETRY_DIR``.
Nothing here changes Dynamic Security unless that directory is configured.
"""

from __future__ import annotations

import os
from pathlib import Path

from sensor_platform.security.mqtt import MqttSecurityError
from sensor_platform.security.mqtt_telemetry import STATE_STABLE, BrokerTelemetry
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import NodeCredential
from app.sp_security import security

broker: BrokerTelemetry | None = None


def active_broker() -> BrokerTelemetry | None:
    return broker


def _committed_reference(username: str) -> str | None:
    with SessionLocal() as db:
        row = db.scalar(select(NodeCredential).where(NodeCredential.mqtt_username == username))
        if row is None or row.issued_at is None:
            return None
        return f"{row.mqtt_username}/{row.issued_at.isoformat()}"


def _credential_for(username: str, reference: str) -> str | None:
    with SessionLocal() as db:
        row = db.scalar(select(NodeCredential).where(NodeCredential.mqtt_username == username))
        if row is None or row.issued_at is None:
            return None
        current = f"{row.mqtt_username}/{row.issued_at.isoformat()}"
        if current != reference:
            return None
        return security.handle("mqtt", reference)


def _username_for(credential_id: str) -> str | None:
    with SessionLocal() as db:
        rows = db.scalars(select(NodeCredential))
        for row in rows:
            if row.issued_at is None:
                continue
            reference = f"{row.mqtt_username}/{row.issued_at.isoformat()}"
            if security.handle("mqtt", reference) == credential_id:
                return row.mqtt_username
    return None


def _list_clients() -> dict:
    from app.mqtt_security import _command

    response = _command({"command": "listClients", "verbose": True, "count": 4096})
    if response.get("error"):
        raise OSError("listClients failed")
    data = response.get("data")
    if not isinstance(data, dict):
        raise OSError("listClients returned no data")
    return data


def _configured_exclusions() -> tuple[str, ...]:
    names: list[str] = []
    for username in (settings.mqtt_admin_username, settings.mqtt_username):
        name = username.strip()
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _publish_known(channel: BrokerTelemetry) -> None:
    with SessionLocal() as db:
        for row in db.scalars(select(NodeCredential)):
            if row.issued_at is None or channel.rotations.get(row.mqtt_username):
                continue
            channel.publish(
                row.mqtt_username,
                f"{row.mqtt_username}/{row.issued_at.isoformat()}",
                STATE_STABLE,
            )


def start_mqtt_telemetry() -> None:
    global broker
    directory = os.getenv("SP_MQTT_TELEMETRY_DIR", "").strip()
    if not directory:
        return
    from app.mqtt_security import _command

    channel = BrokerTelemetry(
        Path(directory),
        security.collector,
        security.collector.store.engine,
        int(os.getenv("SP_MQTT_TELEMETRY_UID", "1883")),
        credential_for=_credential_for,
        username_for=_username_for,
        list_clients=_list_clients,
    )
    try:
        channel.start()
        channel.recover(_command, _committed_reference)
        _publish_known(channel)
        channel.exclude(_configured_exclusions())
    except (OSError, MqttSecurityError):
        channel.stop()
        return
    broker = channel


def finish_rotation(username: str) -> bool:
    if broker is None:
        return True
    from app.mqtt_security import _command

    return broker.resolve_prepared_client(_command, username, _committed_reference(username))
