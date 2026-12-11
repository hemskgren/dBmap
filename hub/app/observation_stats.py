"""Retained-independent per-device MQTT and Ear lifetime counters."""

import json
from datetime import UTC, datetime

from sensor_platform.device_monitor.counter_snapshots import (
    TIME_BUCKET_WINDOWS,
    cumulative_counter_delta,
    increment_time_buckets,
    saturating_increment,
)
from sqlalchemy import case, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.models import DeviceObservationBucket, DeviceObservationStats

# Fixed UTC rings. Empty slots are never allocated.
RETENTION = TIME_BUCKET_WINDOWS
HUB_FIELDS = ("received", "accepted", "rejected", "duplicates")
DEVICE_FIELDS = ("created", "published", "publish_failures")
COUNTER_FIELDS = HUB_FIELDS + DEVICE_FIELDS
DIAG_FIELDS = (
    "om_promote_commit_bound",
    *(f"obs_{kind}_publish_accepted" for kind in ("start", "periodic", "end")),
    *(f"obs_{kind}_{outcome}" for kind in ("start", "periodic", "end")
      for outcome in ("mqtt_publish_failed", "pre_mqtt_fail")),
)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _record(
    db: Session, node_id: str, now: datetime, deltas: dict[str, int],
    *, source: str, baseline: str | None = None, bucket: bool = True,
) -> None:
    lifetime = DeviceObservationStats.__table__
    source_time = f"{source}_updated_at"
    metadata = {source_time: now}
    if baseline is not None:
        metadata["device_baseline"] = baseline
    statement = insert(lifetime).values(
        node_id=node_id, started_at=now, updated_at=now, **metadata, **deltas,
    )
    db.execute(statement.on_conflict_do_update(
        index_elements=["node_id"],
        set_={
            "updated_at": case((lifetime.c.updated_at < now, now), else_=lifetime.c.updated_at),
            **metadata,
            **{
                name: saturating_increment(lifetime.c[name], delta)
                for name, delta in deltas.items()
            },
        },
    ))
    if not bucket:
        return
    increment_time_buckets(
        db,
        DeviceObservationBucket,
        node_id=node_id,
        now=now,
        deltas=deltas,
        counter_fields=COUNTER_FIELDS,
        flag_values={"has_hub": source == "hub", "has_device": source == "device"},
    )


def record_hub(db: Session, node_id: str, outcome: str, now: datetime) -> None:
    _record(db, node_id, now, {"received": 1, outcome: 1}, source="hub")


def record_device(db: Session, node_id: str, report: dict, now: datetime) -> None:
    diag = report.get("diag")
    if not isinstance(diag, dict) or diag.get("ear_p8") != 1:
        return
    boot = diag.get("ear_p8_boot")
    sequence = diag.get("ear_p8_seq")
    uptime = report.get("uptime_s")
    values = [diag.get(key, 0) for key in DIAG_FIELDS]

    stats = db.get(DeviceObservationStats, node_id)
    has_previous = bool(stats and stats.device_baseline)
    snapshot = cumulative_counter_delta(
        stats.device_baseline if has_previous else None,
        boot_id=boot,
        sequence=sequence,
        uptime_s=uptime,
        values=values,
        now=now,
        wrapping_indices=frozenset({0}),
        saturated=diag.get("ear_p8_saturated") == 1,
    )
    if snapshot is None:
        return
    deltas = snapshot.deltas
    increments = {
        "created": deltas[0],
        "published": sum(deltas[1:4]),
        "publish_failures": sum(deltas[4:]),
    }
    _record(
        db, node_id, now, increments, source="device", baseline=snapshot.baseline_json,
        bucket=not has_previous or any(increments.values()),
    )


def _totals(row, names: tuple[str, ...], available: bool) -> dict | None:
    return {field: getattr(row, field) for field in names} if available else None


def device_view(db: Session, node_id: str, *, now: datetime | None = None) -> dict:
    row = db.get(DeviceObservationStats, node_id)
    now = now or datetime.now(UTC)
    baseline = json.loads(row.device_baseline) if row and row.device_baseline else {}
    aggregations = []
    for seconds, slots in RETENTION.items():
        latest = int(now.timestamp()) // seconds
        buckets = db.scalars(
            select(DeviceObservationBucket).where(
                DeviceObservationBucket.node_id == node_id,
                DeviceObservationBucket.resolution_s == seconds,
                DeviceObservationBucket.bucket.between(latest - slots + 1, latest),
            ).order_by(DeviceObservationBucket.bucket)
        ) if row else []
        aggregations.append({
            "resolution_seconds": seconds,
            "retention_seconds": seconds * slots,
            "buckets": [{
                "start": datetime.fromtimestamp(item.bucket * seconds, UTC).isoformat(),
                "hub_measured": _totals(item, HUB_FIELDS, item.has_hub),
                "device_reported": _totals(item, DEVICE_FIELDS, item.has_device),
            } for item in buckets],
        })
    device = _totals(row, DEVICE_FIELDS, bool(row and row.device_updated_at))
    if device is not None:
        device["saturated"] = json.loads(row.device_baseline)["saturated"]
    return {
        "started_at": aware(row.started_at).isoformat() if row else None,
        "updated_at": aware(row.updated_at).isoformat() if row else None,
        "device_started_at": baseline.get("first_seen_at"),
        "device_updated_at": (
            aware(row.device_updated_at).isoformat()
            if row and row.device_updated_at
            else None
        ),
        "device_reported": device,
        "hub_measured": _totals(row, HUB_FIELDS, bool(row and row.hub_updated_at)),
        "aggregations": aggregations,
    }


def device_reported_view(stats: dict) -> dict:
    """Project only EAR-reported counters, excluding legacy Hub measurements."""
    return {
        "started_at": stats["device_started_at"],
        "updated_at": stats["device_updated_at"],
        "device_reported": stats["device_reported"],
        "aggregations": [
            {
                "resolution_seconds": window["resolution_seconds"],
                "retention_seconds": window["retention_seconds"],
                "buckets": [
                    {"start": bucket["start"], "device_reported": bucket["device_reported"]}
                    for bucket in window["buckets"]
                    if bucket["device_reported"] is not None
                ],
            }
            for window in stats["aggregations"]
        ],
    }


def server_measured_view(stats: dict) -> dict:
    """Project Hub-owned admission counters through the owner-neutral contract."""
    return {
        "started_at": stats["device_started_at"],
        "updated_at": stats["device_updated_at"],
        "server_measured_started_at": stats["started_at"],
        "server_measured_updated_at": stats["updated_at"],
        "device_started_at": stats["device_started_at"],
        "device_updated_at": stats["device_updated_at"],
        "device_reported": stats["device_reported"],
        "server_measured": stats["hub_measured"],
        "aggregations": [
            {
                "resolution_seconds": window["resolution_seconds"],
                "retention_seconds": window["retention_seconds"],
                "buckets": [
                    {
                        "start": bucket["start"],
                        "server_measured": bucket["hub_measured"],
                        "device_reported": bucket["device_reported"],
                    }
                    for bucket in window["buckets"]
                ],
            }
            for window in stats["aggregations"]
        ],
    }
