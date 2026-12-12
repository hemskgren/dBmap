"""Device-reported Observation counters. Hub admission columns are not in the fresh schema."""

import json
from datetime import UTC, datetime

from sensor_platform.device_monitor.counter_snapshots import (
    TIME_BUCKET_WINDOWS,
    cumulative_counter_delta,
    saturating_increment,
)
from sqlalchemy import MetaData, Table, case, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.models import DeviceObservationBucket, DeviceObservationStats

RETENTION = TIME_BUCKET_WINDOWS
DEVICE_FIELDS = ("created", "published", "publish_failures")
_LEGACY_COUNTERS = ("received", "accepted", "rejected", "duplicates")
_physical_tables: dict[tuple[str, str], Table] = {}
DIAG_FIELDS = (
    "om_promote_commit_bound",
    *(f"obs_{kind}_publish_accepted" for kind in ("start", "periodic", "end")),
    *(f"obs_{kind}_{outcome}" for kind in ("start", "periodic", "end")
      for outcome in ("mqtt_publish_failed", "pre_mqtt_fail")),
)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _physical_table(db: Session, name: str) -> Table:
    bind = db.get_bind()
    key = (str(bind.engine.url), name)
    table = _physical_tables.get(key)
    if table is None:
        table = Table(name, MetaData(), autoload_with=bind)
        _physical_tables[key] = table
    return table


def _with_legacy(table: Table, row: dict) -> dict:
    """Fill obsolete NOT NULL columns that a fresh schema no longer maps."""
    filled = dict(row)
    for column in table.c:
        if column.name in filled or column.nullable or column.primary_key:
            continue
        if column.name in {"has_hub", "has_device"}:
            filled[column.name] = False
        elif column.name in _LEGACY_COUNTERS or column.name in DEVICE_FIELDS:
            filled[column.name] = 0
    return filled


def _record(
    db: Session, node_id: str, now: datetime, deltas: dict[str, int],
    *, baseline: str | None = None, bucket: bool = True,
) -> None:
    lifetime = _physical_table(db, DeviceObservationStats.__tablename__)
    row = _with_legacy(lifetime, {
        "node_id": node_id,
        "started_at": now,
        "updated_at": now,
        "device_updated_at": now,
        "device_baseline": baseline,
        **deltas,
    })
    db.execute(insert(lifetime).values(row).on_conflict_do_update(
        index_elements=["node_id"],
        set_={
            "updated_at": case((lifetime.c.updated_at < now, now), else_=lifetime.c.updated_at),
            "device_updated_at": now,
            "device_baseline": baseline,
            **{name: saturating_increment(lifetime.c[name], delta) for name, delta in deltas.items()},
        },
    ))
    if bucket:
        _increment_buckets(db, node_id, now, deltas)


def _increment_buckets(db: Session, node_id: str, now: datetime, deltas: dict[str, int]) -> None:
    table = _physical_table(db, DeviceObservationBucket.__tablename__)
    periods = []
    for seconds, slots in RETENTION.items():
        bucket = int(now.timestamp()) // seconds
        periods.append(_with_legacy(table, {
            "node_id": node_id,
            "resolution_s": seconds,
            "slot": bucket % slots,
            "bucket": bucket,
            "has_device": True,
            **{name: deltas.get(name, 0) for name in DEVICE_FIELDS},
        }))
    statement = insert(table).values(periods)
    same_bucket = table.c.bucket == statement.excluded.bucket
    updates = {
        "bucket": statement.excluded.bucket,
        "has_device": True,
        **{
            name: case(
                (same_bucket, saturating_increment(table.c[name], deltas.get(name, 0))),
                else_=deltas.get(name, 0),
            )
            for name in DEVICE_FIELDS
        },
    }
    db.execute(statement.on_conflict_do_update(
        index_elements=["node_id", "resolution_s", "slot"],
        set_=updates,
        where=table.c.bucket <= statement.excluded.bucket,
    ))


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
        db, node_id, now, increments, baseline=snapshot.baseline_json,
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


