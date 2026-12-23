"""Local Hub binding for the Sensor Platform device monitor.

Lifecycle changes and MQTT broker recovery stay in the Hub. Product health
stays in device diagnostics. This module installs those host edges and then
exposes the platform monitor as ``app.device_monitor``.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from sensor_platform.device_monitor import runtime
from sqlalchemy import select

from app import device_diag
from app.config import settings
from app.db import (
    SessionLocal,
    cleanup_legacy_monitor_tables,
    legacy_monitor_cleanup_pending,
    lock_device_writes,
)
from app.device_event_sequence import allocate
from app.models import (
    DeviceMonitorCheckpoint,
    DeviceMonitorEvent,
    DeviceMonitorGap,
    DeviceMonitorSample,
    Node,
    ReportedState,
)


def _list_active_devices(db) -> list[tuple[str, Any]]:
    rows = db.execute(
        select(Node, ReportedState)
        .join(ReportedState, ReportedState.node_id == Node.node_id)
        .where(Node.lifecycle_state == "active")
        .order_by(Node.node_id)
    ).all()
    return [(node.node_id, reported.last_seen_at) for node, reported in rows]


def _disabled_device_ids(db) -> list[str]:
    return list(
        db.scalars(
            select(Node.node_id)
            .where(Node.lifecycle_state != "active")
            .order_by(Node.node_id)
        )
    )


def _device_identity(db, node_id: str):
    node = db.get(Node, node_id)
    if node is None:
        return None
    reported = db.get(ReportedState, node_id)
    payload = None
    if reported is not None and reported.payload_json:
        try:
            parsed = json.loads(reported.payload_json)
            if isinstance(parsed, dict):
                payload = parsed
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            payload = None
    last_seen = reported.last_seen_at if reported is not None else None
    return node.lifecycle_state, last_seen, payload


def bind_local_hub() -> None:
    """Point the shared monitor at this Hub process."""
    runtime.install(
        settings=settings,
        session_factory=SessionLocal,
        checkpoint_model=DeviceMonitorCheckpoint,
        event_model=DeviceMonitorEvent,
        gap_model=DeviceMonitorGap,
        sample_model=DeviceMonitorSample,
        lock_writes=lock_device_writes,
        list_active_devices=_list_active_devices,
        disabled_device_ids=_disabled_device_ids,
        device_identity=_device_identity,
        health_summary=device_diag.health_summary_for_node,
        cleanup_diagnostics=device_diag.cleanup_history,
        list_diagnostic_events=device_diag.list_diag_events,
        allocate_event_sequence=allocate,
        max_event_sequence=device_diag.max_event_sequence,
        legacy_cleanup_pending=legacy_monitor_cleanup_pending,
        legacy_cleanup=cleanup_legacy_monitor_tables,
    )


bind_local_hub()
runtime.bind_local_hub = bind_local_hub

sys.modules[__name__] = runtime
