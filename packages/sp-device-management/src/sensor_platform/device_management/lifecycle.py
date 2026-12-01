"""Administrative enable and disable.

The host owns the device row, the database transaction, broker settings, and
product authorization. This module orders the broker change, the monitor
boundary, and the commit, including compensation when the commit fails.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Protocol

log = logging.getLogger("sensor-platform.device-management")

LIFECYCLE_STATES = frozenset({"active", "deactivated"})


class LifecycleBrokerCompensationError(Exception):
    """The lifecycle commit failed after the broker change was attempted."""

    def __init__(self, *, confirmed: bool, persisted_lifecycle: str) -> None:
        self.confirmed = confirmed
        self.persisted_lifecycle = persisted_lifecycle
        if confirmed:
            message = (
                "database commit failed after MQTT suspension; broker access was "
                "restored and confirmed to match the persisted lifecycle "
                f"({persisted_lifecycle}). Retry the lifecycle change."
            )
        else:
            message = (
                "database commit failed after MQTT suspension; broker compensation "
                "failed or could not be confirmed. The persisted lifecycle remains "
                f"{persisted_lifecycle}, and broker access may still be suspended."
            )
        super().__init__(message)


class _Device(Protocol):
    node_id: str
    node_type: str
    lifecycle_state: str


def apply_administrative_lifecycle(
    db: Any,
    device: _Device,
    requested: str,
    *,
    actor: str | None,
    mqtt_enabled: bool,
    record_boundary,
    set_security_active,
    restore_security,
    security_error: type[BaseException],
    now: datetime,
) -> None:
    """Apply one lifecycle change on the host's open transaction.

    Disabling suspends broker access before the commit. The monitor boundary
    and the lifecycle field commit together. A failed commit after suspension
    restores the previous broker posture and reports whether read-back confirmed it.
    Enabling still commits the active state when the broker enable call fails.
    """
    if requested not in LIFECYCLE_STATES:
        raise ValueError("lifecycle_state must be active or deactivated")

    previous_lifecycle = device.lifecycle_state
    device_type = device.node_type
    device_id = device.node_id
    broker_suspended = False
    if requested == "deactivated" and mqtt_enabled:
        set_security_active(device_type, device_id, active=False)
        broker_suspended = True

    try:
        if device.lifecycle_state != requested:
            record_boundary(
                db,
                node_id=device.node_id,
                new_lifecycle=requested,
                at=now,
                actor=actor,
            )
        device.lifecycle_state = requested
        if requested == "active" and mqtt_enabled:
            try:
                set_security_active(device_type, device_id, active=True)
            except security_error:
                db.commit()
                raise
        db.commit()
    except LifecycleBrokerCompensationError:
        raise
    except security_error:
        raise
    except Exception as exc:
        if not broker_suspended:
            raise
        db.rollback()
        try:
            confirmed = restore_security(
                device_type, device_id, active=previous_lifecycle == "active"
            )
        except security_error:
            log.exception(
                "broker compensation failed after lifecycle commit error node_id=%s persisted_lifecycle=%s",
                device_id,
                previous_lifecycle,
            )
            confirmed = False
        if not confirmed:
            log.error(
                "broker compensation unconfirmed after lifecycle commit error node_id=%s persisted_lifecycle=%s",
                device_id,
                previous_lifecycle,
            )
        else:
            log.info(
                "broker compensation confirmed after lifecycle commit error node_id=%s persisted_lifecycle=%s",
                device_id,
                previous_lifecycle,
            )
        raise LifecycleBrokerCompensationError(
            confirmed=confirmed,
            persisted_lifecycle=previous_lifecycle,
        ) from exc


def reconcile_administrative_lifecycle(
    devices,
    *,
    matches,
    restore,
    security_error: type[BaseException],
) -> list[dict[str, str | bool]]:
    """Make broker access match each persisted lifecycle. Idempotent and read-back confirmed.

    A crash after MQTT suspension and before the lifecycle commit is repaired here
    on the next host start. A missing or unusable broker response is reported and
    is not treated as a successful restore.
    """
    results: list[dict[str, str | bool]] = []
    for device in devices:
        active = device.lifecycle_state == "active"
        try:
            aligned = matches(device.node_type, device.node_id, active=active)
        except security_error:
            log.exception(
                "broker lifecycle inspection failed node_id=%s persisted_lifecycle=%s",
                device.node_id,
                device.lifecycle_state,
            )
            results.append(
                {"node_id": device.node_id, "action": "inspect_failed", "confirmed": False}
            )
            continue
        if aligned is None:
            log.error(
                "broker lifecycle unconfirmed; no change applied node_id=%s persisted_lifecycle=%s",
                device.node_id,
                device.lifecycle_state,
            )
            results.append(
                {"node_id": device.node_id, "action": "unconfirmed", "confirmed": False}
            )
            continue
        if aligned:
            results.append(
                {"node_id": device.node_id, "action": "unchanged", "confirmed": True}
            )
            continue
        try:
            confirmed = restore(device.node_type, device.node_id, active=active)
        except security_error:
            log.exception(
                "broker lifecycle restore failed node_id=%s persisted_lifecycle=%s",
                device.node_id,
                device.lifecycle_state,
            )
            confirmed = False
        if confirmed:
            log.info(
                "broker lifecycle reconciled node_id=%s persisted_lifecycle=%s",
                device.node_id,
                device.lifecycle_state,
            )
        else:
            log.error(
                "broker lifecycle restore unconfirmed node_id=%s persisted_lifecycle=%s",
                device.node_id,
                device.lifecycle_state,
            )
        results.append(
            {
                "node_id": device.node_id,
                "action": "restored" if confirmed else "restore_unconfirmed",
                "confirmed": confirmed,
            }
        )
    return results
