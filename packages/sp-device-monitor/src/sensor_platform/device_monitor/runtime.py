"""Product-independent device connectivity monitor.

The host supplies persistence models, settings, the device list, and any
product-specific health summary. This module does not import a product.
"""

from __future__ import annotations

import contextvars
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4

from sensor_platform.device_monitor.math import (
    attribute_hold,
    checkpoint_time,
    ensure_aware,
    plan_gap,
)
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

log = logging.getLogger("sensor-platform.device-monitor")

settings = None
SessionLocal = None
DeviceMonitorCheckpoint = None
DeviceMonitorEvent = None
DeviceMonitorGap = None
DeviceMonitorSample = None
lock_device_writes = None
list_active_devices = None
disabled_device_ids = None
device_identity = None
health_summary = None
cleanup_diagnostics = None
list_diagnostic_events = None
allocate_event_sequence = None
max_event_sequence = None
legacy_monitor_cleanup_pending = None
cleanup_legacy_monitor_tables = None


def install(**bindings: Any) -> None:
    """Bind this process to one host. The host keeps lifecycle and broker policy."""
    global settings, SessionLocal
    global DeviceMonitorCheckpoint, DeviceMonitorEvent, DeviceMonitorGap, DeviceMonitorSample
    global lock_device_writes, list_active_devices, disabled_device_ids, device_identity
    global health_summary, cleanup_diagnostics, list_diagnostic_events, allocate_event_sequence, max_event_sequence
    global legacy_monitor_cleanup_pending, cleanup_legacy_monitor_tables
    settings = bindings["settings"]
    SessionLocal = bindings["session_factory"]
    DeviceMonitorCheckpoint = bindings["checkpoint_model"]
    DeviceMonitorEvent = bindings["event_model"]
    DeviceMonitorGap = bindings["gap_model"]
    DeviceMonitorSample = bindings["sample_model"]
    lock_device_writes = bindings["lock_writes"]
    list_active_devices = bindings["list_active_devices"]
    disabled_device_ids = bindings["disabled_device_ids"]
    device_identity = bindings["device_identity"]
    health_summary = bindings["health_summary"]
    cleanup_diagnostics = bindings["cleanup_diagnostics"]
    list_diagnostic_events = bindings["list_diagnostic_events"]
    allocate_event_sequence = bindings["allocate_event_sequence"]
    max_event_sequence = bindings["max_event_sequence"]
    legacy_monitor_cleanup_pending = bindings["legacy_cleanup_pending"]
    cleanup_legacy_monitor_tables = bindings["legacy_cleanup"]

WINDOW_SPECS = (
    ("24h", timedelta(hours=24)),
    ("7d", timedelta(days=7)),
    ("30d", timedelta(days=30)),
)
MIN_ELIGIBLE_SECONDS = 600
LOW_COVERAGE_FRACTION = 0.5
RECENT_EVENT_LIMIT = 30
MAX_HUB_GAPS = 500
_WINDOW_LABELS = {"24h": "24 hours", "7d": "7 days", "30d": "30 days"}
CLEANUP_EVERY_CYCLES = 10

_thread: threading.Thread | None = None
_stop = threading.Event()
_last_check_at: datetime | None = None
_cycles_since_cleanup = 0
_monitor_instance_id: str | None = None
_cycle_counts: contextvars.ContextVar[dict[str, int] | None] = contextvars.ContextVar(
    "device_monitor_cycle_counts",
    default=None,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _checkpoint_datetime(value: str | None, now: datetime) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            return None
        parsed = ensure_aware(parsed)
        return parsed if parsed <= now else None
    except (ValueError, OverflowError):
        return None


def online_window() -> timedelta:
    return timedelta(seconds=settings.device_online_window_s)


def is_online(last_seen_at: datetime | None, *, now: datetime | None = None) -> bool:
    if last_seen_at is None:
        return False
    now = ensure_aware(now or _utcnow())
    return now - ensure_aware(last_seen_at) <= online_window()


def connectivity_state(
    last_seen_at: datetime | None, *, now: datetime | None = None
) -> str | None:
    """Return available/unavailable, or None when the device has never been seen."""
    if last_seen_at is None:
        return None
    return "available" if is_online(last_seen_at, now=now) else "unavailable"


def _enable_evidence_floor(db: Session, node_id: str) -> datetime | None:
    """Keepalives at or before the latest enable boundary are not evidence for it."""
    observed_at = db.scalar(
        select(DeviceMonitorEvent.observed_at)
        .where(
            DeviceMonitorEvent.hub_id == settings.hub_id,
            DeviceMonitorEvent.node_id == node_id,
            DeviceMonitorEvent.event_type == "lifecycle_enabled",
        )
        .order_by(DeviceMonitorEvent.observed_at.desc())
        .limit(1)
    )
    if observed_at is None:
        return None
    return ensure_aware(observed_at)


def connectivity_for_monitoring(
    db: Session,
    node_id: str,
    last_seen_at: datetime | None,
    *,
    now: datetime,
) -> str | None:
    floor = _enable_evidence_floor(db, node_id)
    if floor is not None and (last_seen_at is None or ensure_aware(last_seen_at) <= floor):
        return None
    return connectivity_state(last_seen_at, now=now)


def _record_event(
    db: Session,
    *,
    node_id: str,
    event_type: str,
    previous_state: str | None,
    new_state: str | None,
    reason: str | None,
    occurred_at: datetime,
    observed_at: datetime,
    certainty: str = "confirmed",
) -> None:
    db.add(
        DeviceMonitorEvent(
            event_id=str(uuid4()),
            event_sequence=allocate_event_sequence(db),
            hub_id=settings.hub_id,
            node_id=node_id,
            occurred_at=occurred_at,
            observed_at=observed_at,
            event_type=event_type,
            previous_state=previous_state,
            new_state=new_state,
            reason=(reason or "")[:256] or None,
            source="hub_observed",
            certainty=certainty,
        )
    )
    counts = _cycle_counts.get()
    if counts is not None:
        counts["events"] += 1


def _latest_sample(db: Session, node_id: str) -> DeviceMonitorSample | None:
    return db.scalar(
        select(DeviceMonitorSample)
        .where(
            DeviceMonitorSample.hub_id == settings.hub_id,
            DeviceMonitorSample.node_id == node_id,
        )
        .order_by(DeviceMonitorSample.observed_at.desc())
        .limit(1)
    )


def _stamp_after(previous: DeviceMonitorSample | None, at: datetime) -> datetime:
    stamp = ensure_aware(at)
    if previous is not None and ensure_aware(previous.observed_at) >= stamp:
        return ensure_aware(previous.observed_at) + timedelta(microseconds=1)
    return stamp


def _actor_reason(action: str, actor: str | None) -> str:
    who = actor or "local"
    return f"{action}; actor={who}"[:256]


def record_administrative_lifecycle(
    db: Session,
    *,
    node_id: str,
    new_lifecycle: str,
    at: datetime,
    actor: str | None = None,
) -> None:
    """Close or reopen availability accounting at an authoritative lifecycle change.

    Disabled time is marked excluded. Enabling opens an unobserved interval.
    A keepalive from before that boundary does not establish availability.
    This does not rewrite earlier samples.
    """
    db.flush()
    previous = _latest_sample(db, node_id)
    previous_state = previous.overall_availability if previous is not None else None
    if new_lifecycle != "active":
        if previous_state == "excluded":
            return
        _close_disabled_interval(
            db,
            node_id=node_id,
            previous=previous,
            previous_state=previous_state,
            at=ensure_aware(at),
            actor=actor,
            certainty="confirmed",
        )
        return

    # A keepalive retained from before this transition is not evidence that the
    # device is reachable in the new interval. The next monitor cycle classifies
    # connectivity only after a later keepalive.
    new_state = "unobserved"
    if previous_state == new_state:
        latest_event = db.scalar(
            select(DeviceMonitorEvent.event_type)
            .where(
                DeviceMonitorEvent.hub_id == settings.hub_id,
                DeviceMonitorEvent.node_id == node_id,
            )
            .order_by(DeviceMonitorEvent.observed_at.desc())
            .limit(1)
        )
        if latest_event == "lifecycle_enabled":
            return
        _record_event(
            db,
            node_id=node_id,
            event_type="lifecycle_enabled",
            previous_state=previous_state,
            new_state=new_state,
            reason=_actor_reason(
                "administrative lifecycle activated; connectivity unchanged",
                actor,
            ),
            occurred_at=ensure_aware(at),
            observed_at=ensure_aware(at),
            certainty="confirmed",
        )
        return
    stamp = _stamp_after(previous, at)
    _add_sample(db, node_id=node_id, observed_at=stamp, availability=new_state)
    _record_event(
        db,
        node_id=node_id,
        event_type="lifecycle_enabled",
        previous_state=previous_state,
        new_state=new_state,
        reason=_actor_reason(
            "administrative lifecycle activated; new monitoring interval",
            actor,
        ),
        occurred_at=stamp,
        observed_at=stamp,
        certainty="confirmed",
    )


def _close_disabled_interval(
    db: Session,
    *,
    node_id: str,
    previous: DeviceMonitorSample | None,
    previous_state: str | None,
    at: datetime,
    actor: str | None,
    certainty: str,
) -> None:
    state = previous_state
    latest = previous
    stamp = _stamp_after(latest, at)
    _add_sample(db, node_id=node_id, observed_at=stamp, availability="excluded")
    reason = (
        _actor_reason("administrative lifecycle deactivated", actor)
        if certainty == "confirmed"
        else (
            "open availability interval closed because the device is "
            "administratively disabled; the original disable time was not recorded"
        )
    )
    _record_event(
        db,
        node_id=node_id,
        event_type="lifecycle_disabled",
        previous_state=state,
        new_state="excluded",
        reason=reason,
        occurred_at=stamp,
        observed_at=stamp,
        certainty=certainty,
    )


def _close_legacy_disabled_intervals(db: Session, now: datetime) -> set[str]:
    """One forward boundary for disabled devices whose open interval predates this rule."""
    closed: set[str] = set()
    for node_id in disabled_device_ids(db):
        previous = _latest_sample(db, node_id)
        if previous is None or previous.overall_availability == "excluded":
            continue
        _close_disabled_interval(
            db,
            node_id=node_id,
            previous=previous,
            previous_state=previous.overall_availability,
            at=now,
            actor=None,
            certainty="inferred",
        )
        closed.add(node_id)
    return closed


def _add_sample(
    db: Session,
    *,
    node_id: str,
    observed_at: datetime,
    availability: str,
) -> DeviceMonitorSample:
    sample = DeviceMonitorSample(
        sample_id=str(uuid4()),
        hub_id=settings.hub_id,
        node_id=node_id,
        observed_at=observed_at,
        overall_availability=availability,
        overall_health="unknown",
        source="hub_observed",
    )
    db.add(sample)
    counts = _cycle_counts.get()
    if counts is not None:
        counts["samples"] += 1
    return sample


def _prune_node_history(db: Session, node_id: str) -> None:
    # SessionLocal uses autoflush=False; flush so caps see rows added this cycle.
    db.flush()
    max_samples = settings.device_monitor_max_samples_per_device
    overflow_samples = db.scalars(
        select(DeviceMonitorSample.sample_id)
        .where(
            DeviceMonitorSample.hub_id == settings.hub_id,
            DeviceMonitorSample.node_id == node_id,
        )
        .order_by(DeviceMonitorSample.observed_at.desc())
        .offset(max_samples)
    ).all()
    if overflow_samples:
        db.execute(
            delete(DeviceMonitorSample).where(
                DeviceMonitorSample.sample_id.in_(overflow_samples)
            ),
            execution_options={"synchronize_session": False},
        )

    max_events = settings.device_monitor_max_events_per_device
    overflow_events = db.scalars(
        select(DeviceMonitorEvent.event_id)
        .where(
            DeviceMonitorEvent.hub_id == settings.hub_id,
            DeviceMonitorEvent.node_id == node_id,
        )
        .order_by(DeviceMonitorEvent.occurred_at.desc())
        .offset(max_events)
    ).all()
    if overflow_events:
        db.execute(
            delete(DeviceMonitorEvent).where(
                DeviceMonitorEvent.event_id.in_(overflow_events)
            ),
            execution_options={"synchronize_session": False},
        )


def _active_reported(db: Session) -> list[tuple[str, datetime | None]]:
    return list(list_active_devices(db))


def _emit_transition(
    db: Session,
    *,
    node_id: str,
    previous: str | None,
    new: str,
    observed_at: datetime,
) -> None:
    if previous is None:
        _record_event(
            db,
            node_id=node_id,
            event_type="monitoring_started",
            previous_state=None,
            new_state=new,
            reason="first Hub-observed connectivity sample",
            occurred_at=observed_at,
            observed_at=observed_at,
            certainty="confirmed",
        )
        return
    if previous == new:
        return
    if previous == "available" and new == "unavailable":
        event_type = "heartbeat_overdue"
        reason = (
            f"no keepalive within {int(settings.device_online_window_s)}s online window"
        )
    elif previous == "unavailable" and new == "available":
        event_type = "heartbeat_resumed"
        reason = "keepalive received after overdue period"
    elif previous == "unobserved":
        event_type = "monitoring_resumed"
        reason = "Device monitoring resumed; current connectivity sampled"
    else:
        event_type = "availability_changed"
        reason = "Hub-observed connectivity state changed"
    _record_event(
        db,
        node_id=node_id,
        event_type=event_type,
        previous_state=previous,
        new_state=new,
        reason=reason,
        occurred_at=observed_at,
        observed_at=observed_at,
        certainty="confirmed" if previous != "unobserved" else "inferred",
    )


def sample_devices(
    db: Session,
    *,
    observed_at: datetime | None = None,
    monitoring_gap: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    """Sample active devices once. Safe against individual device failures.

    Hub interruptions are recorded once for the Hub. They do not add a sample
    or event on each device. ``monitoring_gap`` is accepted so existing callers
    stay compatible; a connectivity change is still stored at ``observed_at``.
    """
    del monitoring_gap
    if not settings.device_monitor_enabled:
        return {"enabled": False, "sampled": 0, "transitions": 0}

    now = ensure_aware(observed_at or _utcnow())
    sampled = 0
    transitions = 0
    touched: set[str] = set()

    try:
        touched.update(_close_legacy_disabled_intervals(db, now))
        devices = _active_reported(db)
    except Exception:
        log.exception("device monitor failed to list active nodes")
        try:
            db.rollback()
        except Exception as rollback_exc:  # noqa: BLE001
            log.debug("rollback after device list failure: %s", rollback_exc)
        return {"enabled": True, "sampled": 0, "transitions": 0, "error": "list_failed"}

    for node_id, last_seen_at in devices:
        state = connectivity_for_monitoring(db, node_id, last_seen_at, now=now)
        if state is None:
            continue
        previous = _latest_sample(db, node_id)
        previous_state = previous.overall_availability if previous is not None else None
        if previous_state == state:
            continue

        _add_sample(
            db,
            node_id=node_id,
            observed_at=now,
            availability=state,
        )
        _emit_transition(
            db,
            node_id=node_id,
            previous=previous_state,
            new=state,
            observed_at=now,
        )
        touched.add(node_id)
        sampled += 1
        if previous_state != state:
            transitions += 1

    for node_id in touched:
        _prune_node_history(db, node_id)

    return {"enabled": True, "sampled": sampled, "transitions": transitions}


def _delete_ids(db: Session, model, column, ids: list[str]) -> int:
    if not ids:
        return 0
    result = db.execute(
        delete(model).where(column.in_(ids)),
        execution_options={"synchronize_session": False},
    )
    return int(result.rowcount or 0)


def _retain_device_samples(db: Session, node_id: str, cutoff: datetime) -> int:
    """Apply the age limit and the 500-row ceiling, keeping one anchor when it fits."""
    max_samples = settings.device_monitor_max_samples_per_device
    newer_ids = list(
        db.scalars(
            select(DeviceMonitorSample.sample_id)
            .where(
                DeviceMonitorSample.hub_id == settings.hub_id,
                DeviceMonitorSample.node_id == node_id,
                DeviceMonitorSample.observed_at > cutoff,
            )
            .order_by(DeviceMonitorSample.observed_at.desc())
        )
    )
    anchor_id = db.scalar(
        select(DeviceMonitorSample.sample_id)
        .where(
            DeviceMonitorSample.hub_id == settings.hub_id,
            DeviceMonitorSample.node_id == node_id,
            DeviceMonitorSample.observed_at <= cutoff,
        )
        .order_by(DeviceMonitorSample.observed_at.desc())
        .limit(1)
    )
    removed = 0
    if len(newer_ids) >= max_samples:
        removed += _delete_ids(
            db,
            DeviceMonitorSample,
            DeviceMonitorSample.sample_id,
            list(
                db.scalars(
                    select(DeviceMonitorSample.sample_id).where(
                        DeviceMonitorSample.hub_id == settings.hub_id,
                        DeviceMonitorSample.node_id == node_id,
                        DeviceMonitorSample.observed_at <= cutoff,
                    )
                )
            ),
        )
        removed += _delete_ids(
            db, DeviceMonitorSample, DeviceMonitorSample.sample_id, newer_ids[max_samples:]
        )
        return removed
    if anchor_id is not None:
        removed += _delete_ids(
            db,
            DeviceMonitorSample,
            DeviceMonitorSample.sample_id,
            list(
                db.scalars(
                    select(DeviceMonitorSample.sample_id).where(
                        DeviceMonitorSample.hub_id == settings.hub_id,
                        DeviceMonitorSample.node_id == node_id,
                        DeviceMonitorSample.observed_at <= cutoff,
                        DeviceMonitorSample.sample_id != anchor_id,
                    )
                )
            ),
        )
    return removed


def _retain_device_events(db: Session, node_id: str) -> int:
    overflow = list(
        db.scalars(
            select(DeviceMonitorEvent.event_id)
            .where(
                DeviceMonitorEvent.hub_id == settings.hub_id,
                DeviceMonitorEvent.node_id == node_id,
            )
            .order_by(DeviceMonitorEvent.occurred_at.desc())
            .offset(settings.device_monitor_max_events_per_device)
        )
    )
    return _delete_ids(db, DeviceMonitorEvent, DeviceMonitorEvent.event_id, overflow)


def _sample_nodes_to_retain(db: Session, cutoff: datetime) -> list[str]:
    """Devices with expired non-anchor samples or a sample count above the ceiling."""
    old_rows = func.sum(
        case((DeviceMonitorSample.observed_at <= cutoff, 1), else_=0)
    )
    return list(
        db.scalars(
            select(DeviceMonitorSample.node_id)
            .where(DeviceMonitorSample.hub_id == settings.hub_id)
            .group_by(DeviceMonitorSample.node_id)
            .having(
                or_(
                    func.count() > settings.device_monitor_max_samples_per_device,
                    old_rows > 1,
                )
            )
        )
    )


def _stored_time(value: str | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        return None
    if parsed.utcoffset() is None:
        return None
    return ensure_aware(parsed)


def _advance_gap_watermark(db: Session, ended_at: datetime) -> None:
    ended_at = ensure_aware(ended_at)
    checkpoint = db.get(DeviceMonitorCheckpoint, settings.hub_id)
    if checkpoint is None:
        checkpoint = DeviceMonitorCheckpoint(
            hub_id=settings.hub_id,
            last_check_at=ended_at.isoformat(),
        )
        db.add(checkpoint)
    current = _stored_time(checkpoint.gaps_reliable_after)
    if current is None or current < ended_at:
        checkpoint.gaps_reliable_after = ended_at.isoformat()


def cleanup_history(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Apply age and count ceilings. Does not rewrite the rows it keeps."""
    now = ensure_aware(now or _utcnow())
    days = settings.device_monitor_retention_days
    cutoff = now - timedelta(days=days)
    samples_deleted = 0
    for node_id in _sample_nodes_to_retain(db, cutoff):
        samples_deleted += _retain_device_samples(db, node_id, cutoff)

    events = db.execute(
        delete(DeviceMonitorEvent).where(
            DeviceMonitorEvent.hub_id == settings.hub_id,
            DeviceMonitorEvent.occurred_at < cutoff,
        ),
        execution_options={"synchronize_session": False},
    )
    events_deleted = int(events.rowcount or 0)
    event_nodes = list(
        db.scalars(
            select(DeviceMonitorEvent.node_id)
            .where(DeviceMonitorEvent.hub_id == settings.hub_id)
            .group_by(DeviceMonitorEvent.node_id)
            .having(func.count() > settings.device_monitor_max_events_per_device)
        )
    )
    for node_id in event_nodes:
        events_deleted += _retain_device_events(db, node_id)

    expired_gaps = db.execute(
        delete(DeviceMonitorGap).where(
            DeviceMonitorGap.hub_id == settings.hub_id,
            DeviceMonitorGap.ended_at < cutoff,
        ),
        execution_options={"synchronize_session": False},
    )
    gaps_deleted = int(expired_gaps.rowcount or 0)
    overflow = list(
        db.scalars(
            select(DeviceMonitorGap)
            .where(DeviceMonitorGap.hub_id == settings.hub_id)
            .order_by(DeviceMonitorGap.ended_at.desc())
            .offset(MAX_HUB_GAPS)
        )
    )
    if overflow:
        watermark = max(ensure_aware(gap.ended_at) for gap in overflow)
        _advance_gap_watermark(db, watermark)
        gaps_deleted += _delete_ids(
            db, DeviceMonitorGap, DeviceMonitorGap.gap_id, [gap.gap_id for gap in overflow]
        )
    return {
        "samples_deleted": samples_deleted,
        "events_deleted": events_deleted,
        "gaps_deleted": gaps_deleted,
        "cutoff": cutoff.isoformat(),
        "retention_days": days,
    }


def _diagnostics_payload(checkpoint: DeviceMonitorCheckpoint | None) -> dict[str, Any]:
    if checkpoint is None or not checkpoint.diagnostics:
        return {}
    try:
        payload = json.loads(checkpoint.diagnostics)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _gap_diagnostic(
    now: datetime,
    *,
    gap_start: datetime | None,
    previous_check_at: datetime | None,
    checkpoint_at: datetime | None,
    persisted_checkpoint: str | None,
) -> dict[str, Any]:
    """Describe the gap without changing whether one is recorded.

    ``gap_elapsed_s`` is time since the last committed checkpoint. It is not
    measured process downtime: a crash does not record when the process died.
    """
    if gap_start is None:
        return {"gap_reason": "none", "gap_elapsed_s": None}
    saved = checkpoint_time(
        persisted_checkpoint, anchor_at=checkpoint_at or now, observed_at=now
    )
    reason = "process_restart" if previous_check_at is None and saved is not None else "cycle_delayed"
    return {
        "gap_reason": reason,
        "gap_elapsed_s": round((now - gap_start).total_seconds(), 3),
        "gap_elapsed_basis": "since_last_checkpoint",
    }


def _store_diagnostics(
    checkpoint: DeviceMonitorCheckpoint,
    *,
    cycle_duration_ms: float,
    inter_cycle_s: float | None,
    gap: dict[str, Any],
    samples_written: int,
    events_written: int,
    retention: dict[str, int] | None = None,
) -> None:
    previous = _diagnostics_payload(checkpoint)
    payload: dict[str, Any] = {
        "instance_id": _monitor_instance_id,
        "completed_at": checkpoint.last_check_at,
        "cycle_duration_ms": round(cycle_duration_ms, 3),
        "inter_cycle_s": None if inter_cycle_s is None else round(inter_cycle_s, 3),
        "samples_written": samples_written,
        "events_written": events_written,
        "retention_samples_deleted": previous.get("retention_samples_deleted", 0),
        "retention_events_deleted": previous.get("retention_events_deleted", 0),
        "retention_diag_deleted": previous.get("retention_diag_deleted", 0),
    }
    payload.update(gap)
    if retention is not None:
        payload.update(retention)
    checkpoint.diagnostics = json.dumps(payload, sort_keys=True)


def run_monitor_cycle(
    db: Session, *, observed_at: datetime | None = None
) -> dict[str, Any]:
    """Run one independent Device Monitor cycle and persist its continuity."""
    global _cycles_since_cleanup, _last_check_at
    now = ensure_aware(observed_at or _utcnow())
    started = monotonic()
    previous_check_at = _last_check_at
    counts = {"samples": 0, "events": 0}
    count_token = _cycle_counts.set(counts)
    result: dict[str, Any] = {
        "enabled": settings.device_monitor_enabled,
        "sampled": 0,
        "transitions": 0,
    }

    try:
        if settings.device_monitor_enabled:
            lock_device_writes(db)
            checkpoint = db.get(DeviceMonitorCheckpoint, settings.hub_id)
            checkpoint_value = checkpoint.last_check_at if checkpoint is not None else None
            checkpoint_at = _checkpoint_datetime(checkpoint_value, now)

            if checkpoint is None:
                checkpoint_value = now.isoformat()
                checkpoint_at = now
                checkpoint = DeviceMonitorCheckpoint(
                    hub_id=settings.hub_id,
                    last_check_at=checkpoint_value,
                )
                db.add(checkpoint)

            gap = plan_gap(
                now,
                anchor_at=checkpoint_at,
                previous_check_at=previous_check_at,
                persisted_checkpoint=checkpoint_value,
                threshold=timedelta(seconds=settings.device_monitor_gap_threshold_s),
            )
            result = sample_devices(
                db,
                observed_at=now,
                monitoring_gap=(gap.start, gap.end) if gap is not None else None,
            )
            if "error" not in result:
                checkpoint.last_check_at = now.isoformat()
                inter_cycle_s = (
                    None
                    if previous_check_at is None
                    else (now - ensure_aware(previous_check_at)).total_seconds()
                )
                diagnostic = _gap_diagnostic(
                    now,
                    gap_start=gap.start if gap is not None else None,
                    previous_check_at=previous_check_at,
                    checkpoint_at=checkpoint_at,
                    persisted_checkpoint=checkpoint_value,
                )
                if gap is not None and gap.end > gap.start:
                    db.add(
                        DeviceMonitorGap(
                            hub_id=settings.hub_id,
                            started_at=gap.start,
                            ended_at=gap.end,
                            reason=diagnostic["gap_reason"],
                            basis="since_last_checkpoint",
                        )
                    )
                _store_diagnostics(
                    checkpoint,
                    cycle_duration_ms=(monotonic() - started) * 1000,
                    inter_cycle_s=inter_cycle_s,
                    gap=diagnostic,
                    samples_written=counts["samples"],
                    events_written=counts["events"],
                )
                db.commit()
                _last_check_at = now
                log.info(
                    "device monitor cycle instance=%s duration_ms=%s inter_cycle_s=%s "
                    "gap_reason=%s gap_elapsed_s=%s gap_elapsed_basis=%s "
                    "samples_written=%s events_written=%s",
                    _monitor_instance_id,
                    round((monotonic() - started) * 1000, 3),
                    None if inter_cycle_s is None else round(inter_cycle_s, 3),
                    diagnostic["gap_reason"],
                    diagnostic["gap_elapsed_s"],
                    diagnostic.get("gap_elapsed_basis"),
                    counts["samples"],
                    counts["events"],
                )
                if legacy_monitor_cleanup_pending():
                    try:
                        cleanup_legacy_monitor_tables()
                    except SQLAlchemyError:
                        log.exception(
                            "legacy monitoring table cleanup failed after checkpoint commit"
                        )

        _cycles_since_cleanup += 1
        if _cycles_since_cleanup >= CLEANUP_EVERY_CYCLES:
            try:
                removed = cleanup_history(db, now)
                diag_removed = cleanup_diagnostics(db, now)
                checkpoint = db.get(DeviceMonitorCheckpoint, settings.hub_id)
                if checkpoint is not None:
                    retained = _diagnostics_payload(checkpoint)
                    retained["retention_samples_deleted"] = removed["samples_deleted"]
                    retained["retention_events_deleted"] = removed["events_deleted"]
                    retained["retention_diag_deleted"] = diag_removed["diag_events_deleted"]
                    checkpoint.diagnostics = json.dumps(retained, sort_keys=True)
                db.commit()
                log.info(
                    "device monitor retention instance=%s samples_deleted=%s "
                    "events_deleted=%s diag_deleted=%s",
                    _monitor_instance_id,
                    removed["samples_deleted"],
                    removed["events_deleted"],
                    diag_removed["diag_events_deleted"],
                )
            except Exception:
                log.exception("device monitor retention cleanup failed")
                try:
                    db.rollback()
                except Exception as rollback_exc:  # noqa: BLE001
                    log.debug("rollback after device cleanup failure: %s", rollback_exc)
            finally:
                _cycles_since_cleanup = 0

        return result
    finally:
        _cycle_counts.reset(count_token)


def _loop() -> None:
    next_check = monotonic()
    while not _stop.is_set():
        now = monotonic()
        if now < next_check:
            _stop.wait(next_check - now)
            continue

        db = SessionLocal()
        try:
            run_monitor_cycle(db)
        except Exception:
            log.exception("device monitor cycle failed")
            try:
                db.rollback()
            except Exception as rollback_exc:  # noqa: BLE001
                log.debug("rollback after device monitor failure: %s", rollback_exc)
        finally:
            db.close()
        next_check = monotonic() + settings.device_monitor_interval_s


def start_monitor_thread() -> threading.Thread:
    """Start the independent Device Monitor worker once."""
    global _last_check_at, _monitor_instance_id, _thread
    if _thread is not None and _thread.is_alive():
        return _thread
    _last_check_at = None
    _monitor_instance_id = uuid4().hex[:12]
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="device-monitor", daemon=True)
    _thread.start()
    log.info(
        "device monitor started instance=%s interval=%ss retention=%sd",
        _monitor_instance_id,
        settings.device_monitor_interval_s,
        settings.device_monitor_retention_days,
    )
    return _thread


def stop_monitor_thread() -> None:
    """Signal the Device Monitor worker to stop."""
    _stop.set()


def _merge_intervals(
    intervals: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _segment_state(availability: str) -> str:
    if availability == "excluded":
        return "excluded"
    if availability == "unavailable":
        return "unavailable"
    if availability == "unobserved":
        return "unobserved"
    return "available"


def _availability_segments(
    samples: list[DeviceMonitorSample],
    *,
    window_start: datetime,
    window_end: datetime,
) -> list[tuple[datetime, datetime, str]]:
    ordered = sorted(samples, key=lambda item: ensure_aware(item.observed_at))
    if not ordered:
        return [(window_start, window_end, "unobserved")]
    segments: list[tuple[datetime, datetime, str]] = []
    first_at = ensure_aware(ordered[0].observed_at)
    if first_at > window_start:
        segments.append((window_start, first_at, "unobserved"))
    for index, sample in enumerate(ordered):
        start = max(ensure_aware(sample.observed_at), window_start)
        if index + 1 < len(ordered):
            end = min(ensure_aware(ordered[index + 1].observed_at), window_end)
        else:
            end = window_end
        if end > start:
            segments.append((start, end, _segment_state(sample.overall_availability)))
    return segments


def _overlay_observation_gaps(
    segments: list[tuple[datetime, datetime, str]],
    blocks: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime, str]]:
    if not blocks:
        return segments
    overlaid: list[tuple[datetime, datetime, str]] = []
    for start, end, state in segments:
        if state == "excluded":
            overlaid.append((start, end, state))
            continue
        cursor = start
        for block_start, block_end in blocks:
            if block_end <= cursor or block_start >= end:
                continue
            left = max(block_start, cursor)
            right = min(block_end, end)
            if left > cursor:
                overlaid.append((cursor, left, state))
            if right > left:
                overlaid.append((left, right, "unobserved"))
            cursor = max(cursor, right)
        if cursor < end:
            overlaid.append((cursor, end, state))
    return overlaid


def compute_availability_window(
    samples: list[DeviceMonitorSample],
    *,
    window_start: datetime,
    window_end: datetime,
    hub_gaps: list[tuple[datetime, datetime]] | None = None,
    reliable_after: datetime | None = None,
) -> dict[str, Any]:
    window_seconds = max((window_end - window_start).total_seconds(), 0.0)
    if window_seconds <= 0:
        return {
            "percent": None,
            "state_summary": "unknown",
            "eligible_seconds": 0,
            "available_seconds": 0,
            "unavailable_seconds": 0,
            "unobserved_seconds": 0,
            "excluded_seconds": 0,
            "sample_count": 0,
            "insufficient_data": True,
            "low_coverage": True,
            "score_ready": False,
            "reason": "invalid_window",
            "basis": (
                "Hub-observed device availability from last_seen transitions; "
                "unobserved Hub gaps and administratively disabled intervals excluded"
            ),
            "gaps": [],
        }

    blocks: list[tuple[datetime, datetime]] = []
    for start, end in hub_gaps or []:
        start = ensure_aware(start)
        end = ensure_aware(end)
        clipped_start = max(start, window_start)
        clipped_end = min(end, window_end)
        if clipped_end > clipped_start:
            blocks.append((clipped_start, clipped_end))
    if reliable_after is not None:
        reliable_after = ensure_aware(reliable_after)
        if reliable_after > window_start:
            blocks.append((window_start, min(reliable_after, window_end)))
    segments = _overlay_observation_gaps(
        _availability_segments(samples, window_start=window_start, window_end=window_end),
        _merge_intervals(blocks),
    )
    available = 0.0
    unavailable = 0.0
    unobserved = 0.0
    excluded = 0.0
    gaps: list[dict[str, str]] = []
    for start, end, state in segments:
        if state == "excluded":
            excluded += (end - start).total_seconds()
            continue
        if state == "unobserved":
            unobserved += (end - start).total_seconds()
            gaps.append(
                {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "certainty": "inferred",
                }
            )
            continue
        avail, unavail, _unobs = attribute_hold(state, start, end)
        available += avail
        unavailable += unavail

    eligible = available + unavailable
    insufficient = eligible < MIN_ELIGIBLE_SECONDS
    coverage_span = max(window_seconds - excluded, 0.0)
    low_coverage = coverage_span > 0 and eligible < (coverage_span * LOW_COVERAGE_FRACTION)
    short_window = window_seconds <= 24 * 3600 + 1
    score_ready = (not insufficient) and (short_window or not low_coverage)
    percent = (
        round(100.0 * available / eligible, 2)
        if eligible > 0 and not insufficient
        else None
    )
    if insufficient:
        state_summary = "unknown"
        if eligible <= 0 and excluded > 0 and unobserved <= 0:
            reason = "administratively_disabled"
        else:
            reason = "insufficient_observation"
    elif unavailable <= 0 and available > 0:
        state_summary = "available"
        reason = "low_coverage" if low_coverage else None
    elif available > unavailable:
        state_summary = "degraded" if unavailable > 0 else "available"
        reason = "low_coverage" if low_coverage else None
    else:
        state_summary = "unavailable"
        reason = "low_coverage" if low_coverage else None

    return {
        "percent": percent,
        "state_summary": state_summary,
        "eligible_seconds": int(eligible),
        "available_seconds": int(available),
        "unavailable_seconds": int(unavailable),
        "unobserved_seconds": int(unobserved),
        "excluded_seconds": int(excluded),
        "sample_count": len(samples),
        "insufficient_data": insufficient,
        "low_coverage": low_coverage,
        "score_ready": score_ready,
        "reason": reason,
        "basis": (
            "Availability % = confirmed available time / eligible observation "
            "time × 100. Unobserved Hub gaps and administratively disabled "
            "intervals are excluded from uptime, downtime, and the multi-day "
            "coverage span. Requires at least 10 minutes of eligible observation. "
            "Multi-day windows are not score_ready until eligible time covers at "
            "least half of the span that remains after disabled intervals."
        ),
        "gaps": gaps,
    }


def explain_availability_windows(
    windows: dict[str, dict[str, Any]],
    *,
    now: datetime,
    sample_count: int,
    oldest_sample_at: datetime | None,
    connectivity_samples: int,
    unobserved_samples: int,
    hub_gap_seconds: dict[str, float],
) -> None:
    """Name why a best-effort window has no percentage. Does not change the totals."""
    capped = sample_count >= settings.device_monitor_max_samples_per_device
    connectivity_evidence = capped and connectivity_samples > unobserved_samples

    def limit_sentence(label: str) -> str:
        shorter = [
            name
            for name, delta in WINDOW_SPECS
            if delta < dict(WINDOW_SPECS)[label] and windows.get(name, {}).get("score_ready")
        ]
        if not shorter:
            return "No displayed window has enough evidence."
        longest = max(shorter, key=lambda name: dict(WINDOW_SPECS)[name])
        return f"Availability is currently limited to {_WINDOW_LABELS[longest]}."

    for label, _delta in WINDOW_SPECS:
        window = windows.get(label)
        if window is None or window.get("score_ready"):
            if window is not None:
                window["explanation"] = None
            continue
        if window.get("reason") == "administratively_disabled":
            window["explanation"] = (
                "This window is administratively disabled and has no availability percentage."
            )
            continue
        boundary_missing = (
            oldest_sample_at is not None and oldest_sample_at > _window_start(label, now=now)
        )
        hub_seconds = hub_gap_seconds.get(label, 0.0)
        if connectivity_evidence and boundary_missing:
            window["reason"] = "frequent_connectivity_changes"
            window["explanation"] = (
                "Frequent connectivity changes have shortened the retained monitoring "
                f"history. {limit_sentence(label)}"
            )
        elif hub_seconds > 0 or (unobserved_samples and not connectivity_evidence):
            window["reason"] = "hub_monitoring_interruption"
            window["explanation"] = (
                "Hub monitoring interruptions left part of this window unobserved. "
                "This is not device instability. "
                f"{limit_sentence(label)}"
            )
        else:
            window["reason"] = window.get("reason") or "insufficient_observation"
            window["explanation"] = f"Insufficient monitoring history. {limit_sentence(label)}"


def _window_start(label: str, *, now: datetime | None = None) -> datetime:
    delta = dict(WINDOW_SPECS)[label]
    return ensure_aware(now or _utcnow()) - delta


def build_monitoring_summary(db: Session, node_id: str) -> dict[str, Any]:
    """Build device monitoring summary for node detail. Does not mutate state."""
    now = _utcnow()
    identity = device_identity(db, node_id)
    if identity is None:
        raise KeyError(node_id)
    lifecycle_state, last_seen, reported_payload = identity
    if last_seen is not None:
        last_seen = ensure_aware(last_seen)

    excluded = lifecycle_state != "active"
    current = connectivity_state(last_seen, now=now)
    if excluded:
        current_state = "excluded"
    elif current is None:
        current_state = "unknown"
    else:
        current_state = current

    history_start = now - timedelta(days=settings.device_monitor_retention_days)
    samples = list(
        db.scalars(
            select(DeviceMonitorSample)
            .where(
                DeviceMonitorSample.hub_id == settings.hub_id,
                DeviceMonitorSample.node_id == node_id,
                DeviceMonitorSample.observed_at >= history_start,
            )
            .order_by(DeviceMonitorSample.observed_at.asc())
        )
    )
    predecessor_before = samples[0].observed_at if samples else history_start
    predecessor = db.scalar(
        select(DeviceMonitorSample)
        .where(
            DeviceMonitorSample.hub_id == settings.hub_id,
            DeviceMonitorSample.node_id == node_id,
            DeviceMonitorSample.observed_at < predecessor_before,
        )
        .order_by(DeviceMonitorSample.observed_at.desc())
        .limit(1)
    )
    if predecessor is not None:
        samples.insert(0, predecessor)

    gap_rows = list(
        db.scalars(
            select(DeviceMonitorGap)
            .where(
                DeviceMonitorGap.hub_id == settings.hub_id,
                DeviceMonitorGap.ended_at > now - WINDOW_SPECS[-1][1],
                DeviceMonitorGap.started_at < now,
            )
            .order_by(DeviceMonitorGap.started_at.asc())
        )
    )
    hub_gaps = [
        (ensure_aware(gap.started_at), ensure_aware(gap.ended_at)) for gap in gap_rows
    ]
    checkpoint = db.get(DeviceMonitorCheckpoint, settings.hub_id)
    reliable_after = _stored_time(
        checkpoint.gaps_reliable_after if checkpoint is not None else None
    )

    windows: dict[str, Any] = {}
    all_gaps: list[dict[str, str]] = []
    hub_gap_seconds: dict[str, float] = {}
    for label, delta in WINDOW_SPECS:
        window_start = now - delta
        window = compute_availability_window(
            samples,
            window_start=window_start,
            window_end=now,
            hub_gaps=hub_gaps,
            reliable_after=reliable_after,
        )
        windows[label] = window
        hub_gap_seconds[label] = sum(
            (
                min(end, now) - max(start, window_start)
            ).total_seconds()
            for start, end in hub_gaps
            if min(end, now) > max(start, window_start)
        )
        if reliable_after is not None and reliable_after > window_start:
            hub_gap_seconds[label] += (min(reliable_after, now) - window_start).total_seconds()
        for gap in window.get("gaps") or []:
            all_gaps.append({"window": label, **gap})
    explain_availability_windows(
        windows,
        now=now,
        sample_count=int(
            db.scalar(
                select(func.count())
                .select_from(DeviceMonitorSample)
                .where(
                    DeviceMonitorSample.hub_id == settings.hub_id,
                    DeviceMonitorSample.node_id == node_id,
                )
            )
            or 0
        ),
        oldest_sample_at=ensure_aware(samples[0].observed_at) if samples else None,
        connectivity_samples=sum(
            sample.overall_availability in {"available", "unavailable", "degraded"}
            for sample in samples
        ),
        unobserved_samples=sum(
            sample.overall_availability == "unobserved" for sample in samples
        ),
        hub_gap_seconds=hub_gap_seconds,
    )

    last_change = db.scalar(
        select(DeviceMonitorEvent)
        .where(
            DeviceMonitorEvent.hub_id == settings.hub_id,
            DeviceMonitorEvent.node_id == node_id,
            DeviceMonitorEvent.event_type.in_(
                (
                    "heartbeat_overdue",
                    "heartbeat_resumed",
                    "availability_changed",
                    "monitoring_started",
                    "monitoring_resumed",
                    "lifecycle_disabled",
                    "lifecycle_enabled",
                )
            ),
        )
        .order_by(DeviceMonitorEvent.occurred_at.desc())
        .limit(1)
    )

    sample_count = db.scalar(
        select(func.count())
        .select_from(DeviceMonitorSample)
        .where(
            DeviceMonitorSample.hub_id == settings.hub_id,
            DeviceMonitorSample.node_id == node_id,
        )
    )

    online = current == "available"
    health = health_summary(
        db,
        node_id,
        online=online and not excluded,
        reported_payload=reported_payload,
    )

    notes = [
        "Availability is Hub-observed from last_seen relative to the online window.",
        "Health is Hub-assessed from optional device-reported diag (D2).",
        "nodes.availability (SERVICE/OPERATIONAL/…) is a separate operational mode field.",
    ]
    if excluded:
        notes.append(
            "This device is administratively disabled. Disabled time is excluded "
            "from uptime and downtime, and periodic monitoring is not persisted."
        )
    if not health.get("has_diag_evidence"):
        notes.append(
            "No device diagnostics observed yet; health stays unknown until "
            "firmware publishes diag on health/keepalive."
        )

    return {
        "enabled": settings.device_monitor_enabled,
        "phase": "D2",
        "eligibility": "excluded" if excluded else "active",
        "health": health,
        "availability": {
            "current_state": current_state,
            "online_window_seconds": settings.device_online_window_s,
            "last_seen_at": last_seen.isoformat() if last_seen else None,
            "windows": windows,
            "gaps": all_gaps,
            "insufficient_data": any(
                window.get("insufficient_data") for window in windows.values()
            ),
        },
        "last_state_change": _event_view(last_change) if last_change else None,
        "sample_count": int(sample_count or 0),
        "config": {
            "online_window_seconds": settings.device_online_window_s,
            "retention_days": settings.device_monitor_retention_days,
            "max_samples_per_device": settings.device_monitor_max_samples_per_device,
            "max_events_per_device": settings.device_monitor_max_events_per_device,
            "diag_max_events_per_device": getattr(settings, "device_diag_max_events_per_device", None),
            "diag_rssi_degraded_dbm": getattr(settings, "device_diag_rssi_degraded_dbm", None),
            "device_monitor_interval_seconds": settings.device_monitor_interval_s,
        },
        "notes": notes,
    }


def _event_view(event: DeviceMonitorEvent) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "node_id": event.node_id,
        "occurred_at": ensure_aware(event.occurred_at).isoformat(),
        "observed_at": ensure_aware(event.observed_at).isoformat(),
        "event_type": event.event_type,
        "previous_state": event.previous_state,
        "new_state": event.new_state,
        "reason": event.reason,
        "source": event.source,
        "certainty": event.certainty,
        "kind": "monitor",
    }


def list_recent_events(
    db: Session, node_id: str, *, page: int = 1, page_size: int = RECENT_EVENT_LIMIT,
    order: str = "newest", snapshot_id: int | None = None,
) -> dict[str, Any]:
    """Page the merged, bounded Hub-observed and device-reported event history."""
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 500))
    filters = [DeviceMonitorEvent.hub_id == settings.hub_id, DeviceMonitorEvent.node_id == node_id]
    if snapshot_id is None:
        monitor_max = db.scalar(select(func.max(DeviceMonitorEvent.event_sequence)).where(*filters))
        diag_max = max_event_sequence(db, node_id)
        snapshot_id = max(int(monitor_max or 0), int(diag_max or 0)) or None
    monitor_events = [
        _event_view(event)
        for event in db.scalars(
            select(DeviceMonitorEvent).where(*filters, DeviceMonitorEvent.event_sequence <= (snapshot_id or 0))
        )
    ]
    diag_events = list_diagnostic_events(db, node_id, snapshot_id=snapshot_id)
    merged = sorted(
        [*monitor_events, *diag_events],
        key=lambda item: (item.get("occurred_at") or "", item.get("event_id") or ""),
        reverse=order == "newest",
    )
    total_count = len(merged)
    start = (page - 1) * page_size
    items = merged[start : start + page_size]
    return {
        "node_id": node_id,
        "items": items,
        "pagination": {
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
            "total_pages": (total_count + page_size - 1) // page_size,
            "order": order,
            "snapshot_id": snapshot_id,
        },
    }
