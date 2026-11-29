"""Retained-independent per-device MQTT and Ear lifetime counters."""

import json
from datetime import UTC, datetime

from sqlalchemy import case, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.models import DeviceObservationBucket, DeviceObservationStats

# Fixed UTC rings. Empty slots are never allocated.
RETENTION = {3_600: 48, 86_400: 30}
HUB_FIELDS = ("received", "accepted", "rejected", "duplicates")
DEVICE_FIELDS = ("created", "published", "publish_failures")
COUNTER_FIELDS = HUB_FIELDS + DEVICE_FIELDS
MAX_TOTAL = 2**63 - 1
COUNTER_MODULUS = 2**32
DIAG_FIELDS = (
    "om_promote_commit_bound",
    *(f"obs_{kind}_publish_accepted" for kind in ("start", "periodic", "end")),
    *(f"obs_{kind}_{outcome}" for kind in ("start", "periodic", "end")
      for outcome in ("mqtt_publish_failed", "pre_mqtt_fail")),
)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _add(column, delta: int):
    return case((column > MAX_TOTAL - delta, MAX_TOTAL), else_=column + delta)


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
            **{name: _add(lifetime.c[name], delta) for name, delta in deltas.items()},
        },
    ))
    if not bucket:
        return
    table = DeviceObservationBucket.__table__
    periods = []
    for seconds, slots in RETENTION.items():
        period = int(now.timestamp()) // seconds
        periods.append({
            "node_id": node_id, "resolution_s": seconds, "slot": period % slots, "bucket": period,
            "has_hub": source == "hub", "has_device": source == "device", **deltas,
        })
    statement = insert(table).values(periods)
    new_bucket = statement.excluded.bucket
    same = table.c.bucket == new_bucket
    values = {
        name: case((same, _add(table.c[name], deltas.get(name, 0))),
                   else_=deltas.get(name, 0))
        for name in COUNTER_FIELDS
    }
    db.execute(statement.on_conflict_do_update(
        index_elements=["node_id", "resolution_s", "slot"],
        set_={
            "bucket": new_bucket, **values,
            "has_hub": True if source == "hub" else case((same, table.c.has_hub), else_=False),
            "has_device": True if source == "device" else case((same, table.c.has_device), else_=False),
        },
        where=table.c.bucket <= new_bucket,
    ))


def record_hub(db: Session, node_id: str, outcome: str, now: datetime) -> None:
    _record(db, node_id, now, {"received": 1, outcome: 1}, source="hub")


def _uint32(value) -> bool:
    return type(value) is int and 0 <= value < COUNTER_MODULUS


def _component_delta(previous: int, value: int, *, wraps: bool) -> int:
    if value >= previous:
        return value - previous
    # The observation manager can wrap while publish outcome counters saturate.
    if wraps and previous >= 0xF0000000 and value <= 0x0FFFFFFF:
        return COUNTER_MODULUS - previous + value
    return value


def record_device(db: Session, node_id: str, report: dict, now: datetime) -> None:
    diag = report.get("diag")
    if not isinstance(diag, dict) or diag.get("ear_p8") != 1:
        return
    boot = diag.get("ear_p8_boot")
    sequence = diag.get("ear_p8_seq")
    uptime = report.get("uptime_s")
    if not (_uint32(boot) and boot and _uint32(sequence) and _uint32(uptime)):
        return
    values = [diag.get(key, 0) for key in DIAG_FIELDS]
    if not all(_uint32(value) for value in values):
        return

    stats = db.get(DeviceObservationStats, node_id)
    previous = json.loads(stats.device_baseline) if stats and stats.device_baseline else None
    retired = previous["retired"] if previous else []
    boot_started = int(now.timestamp()) - uptime
    if previous and boot == previous["boot"]:
        distance = (sequence - previous["sequence"]) % COUNTER_MODULUS
        if not 0 < distance < COUNTER_MODULUS // 2 or uptime < previous["uptime"]:
            return
        deltas = [
            _component_delta(old, new, wraps=index == 0)
            for index, (old, new) in enumerate(zip(previous["values"], values, strict=True))
        ]
        boot_started = previous["boot_started"]
    else:
        if boot in retired or (previous and boot_started < previous["boot_started"] - 2):
            return
        if previous:
            retired = (retired + [previous["boot"]])[-8:]
        deltas = values
    baseline = json.dumps({
        "boot": boot, "sequence": sequence, "uptime": uptime, "values": values,
        "retired": retired, "boot_started": boot_started,
        "saturated": diag.get("ear_p8_saturated") == 1 or bool(previous and previous["saturated"]),
    }, separators=(",", ":"))
    increments = {"created": deltas[0], "published": sum(deltas[1:4]), "publish_failures": sum(deltas[4:])}
    _record(
        db, node_id, now, increments, source="device", baseline=baseline,
        bucket=not previous or any(increments.values()),
    )


def _totals(row, names: tuple[str, ...], available: bool) -> dict | None:
    return {field: getattr(row, field) for field in names} if available else None


def device_view(db: Session, node_id: str, *, now: datetime | None = None) -> dict:
    row = db.get(DeviceObservationStats, node_id)
    now = now or datetime.now(UTC)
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
        "device_reported": device,
        "hub_measured": _totals(row, HUB_FIELDS, bool(row and row.hub_updated_at)),
        "aggregations": aggregations,
    }
