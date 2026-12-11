"""Reusable cumulative-counter snapshot and UTC bucket operations."""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case, or_
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

SNAPSHOT_MODULUS = 2**32
SNAPSHOT_HALF_RANGE = SNAPSHOT_MODULUS // 2
MAX_COUNTER_TOTAL = 2**63 - 1
MAX_RETIRED_BOOT_IDS = 8
TIME_BUCKET_WINDOWS = {3_600: 48, 86_400: 30}


@dataclass(frozen=True)
class CounterSnapshotDelta:
    deltas: tuple[int, ...]
    baseline_json: str


def _uint32(value: object) -> bool:
    return type(value) is int and 0 <= value < SNAPSHOT_MODULUS


def cumulative_counter_delta(
    previous_json: str | None,
    *,
    boot_id: int,
    sequence: int,
    uptime_s: int,
    values: Iterable[int],
    now: datetime,
    wrapping_indices: frozenset[int] = frozenset(),
    saturated: bool = False,
) -> CounterSnapshotDelta | None:
    """Validate a snapshot and return accepted deltas plus its persisted baseline.

    All values are uint32 cumulative counters. A field listed in
    ``wrapping_indices`` is treated as wrapping; other decreases are resets.
    """
    current_values = tuple(values)
    if not (
        _uint32(boot_id) and boot_id
        and _uint32(sequence)
        and _uint32(uptime_s)
        and all(_uint32(value) for value in current_values)
    ):
        return None

    previous = json.loads(previous_json) if previous_json else None
    retired = previous["retired"] if previous else []
    boot_started = int(now.timestamp()) - uptime_s
    if previous and boot_id == previous["boot"]:
        distance = (sequence - previous["sequence"]) % SNAPSHOT_MODULUS
        old_values = tuple(previous["values"])
        if (
            not 0 < distance < SNAPSHOT_HALF_RANGE
            or uptime_s < previous["uptime"]
            or len(old_values) != len(current_values)
        ):
            return None
        deltas = []
        for index, (old, value) in enumerate(zip(old_values, current_values, strict=True)):
            if value >= old:
                deltas.append(value - old)
            elif (
                index in wrapping_indices
                and old >= 0xF0000000
                and value <= 0x0FFFFFFF
            ):
                deltas.append(SNAPSHOT_MODULUS - old + value)
            else:
                deltas.append(value)
        boot_started = previous["boot_started"]
    else:
        if boot_id in retired or (
            previous and boot_started < previous["boot_started"] - 2
        ):
            return None
        retired = (retired + [previous["boot"]])[-MAX_RETIRED_BOOT_IDS:] if previous else []
        deltas = list(current_values)

    baseline = {
        "boot": boot_id,
        "sequence": sequence,
        "uptime": uptime_s,
        "values": current_values,
        "retired": retired,
        "boot_started": boot_started,
        "first_seen_at": previous.get("first_seen_at") if previous else now.isoformat(),
        "saturated": saturated or bool(previous and previous["saturated"]),
    }
    return CounterSnapshotDelta(
        tuple(deltas),
        json.dumps(baseline, separators=(",", ":")),
    )


def saturating_increment(column, delta: int, maximum: int = MAX_COUNTER_TOTAL):
    """Build a SQL expression that adds a nonnegative delta up to ``maximum``."""
    return case((column > maximum - delta, maximum), else_=column + delta)


def increment_time_buckets(
    db: Session,
    model,
    *,
    node_id: str,
    now: datetime,
    deltas: Mapping[str, int],
    counter_fields: Iterable[str],
    flag_values: Mapping[str, bool] | None = None,
    windows: Mapping[int, int] = TIME_BUCKET_WINDOWS,
) -> None:
    """Increment a host-owned fixed UTC ring of integer counter buckets."""
    table = model.__table__
    flags = dict(flag_values or {})
    fields = tuple(counter_fields)
    periods = []
    for seconds, slots in windows.items():
        bucket = int(now.timestamp()) // seconds
        periods.append({
            "node_id": node_id,
            "resolution_s": seconds,
            "slot": bucket % slots,
            "bucket": bucket,
            **{name: deltas.get(name, 0) for name in fields},
            **{name: flags.get(name, False) for name in flags},
        })

    statement = insert(table).values(periods)
    new_bucket = statement.excluded.bucket
    same_bucket = table.c.bucket == new_bucket
    updates = {
        name: case(
            (same_bucket, saturating_increment(table.c[name], deltas.get(name, 0))),
            else_=deltas.get(name, 0),
        )
        for name in fields
    }
    updates.update({
        name: case(
            (same_bucket, or_(table.c[name], value)),
            else_=value,
        )
        for name, value in flags.items()
    })
    db.execute(statement.on_conflict_do_update(
        index_elements=["node_id", "resolution_s", "slot"],
        set_={"bucket": new_bucket, **updates},
        where=table.c.bucket <= new_bucket,
    ))
