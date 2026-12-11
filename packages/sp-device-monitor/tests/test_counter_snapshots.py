from datetime import UTC, datetime, timedelta

from sensor_platform.device_monitor.counter_snapshots import (
    MAX_COUNTER_TOTAL,
    cumulative_counter_delta,
    increment_time_buckets,
)
from sqlalchemy import Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class Base(DeclarativeBase):
    pass


class CounterBucket(Base):
    __tablename__ = "counter_buckets"

    node_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    resolution_s: Mapped[int] = mapped_column(Integer, primary_key=True)
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[int] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=0)
    observed: Mapped[bool] = mapped_column(default=False)


def test_cumulative_snapshot_handles_wrap_restart_and_outdated_reports() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = cumulative_counter_delta(
        None, boot_id=10, sequence=20, uptime_s=100,
        values=[2**32 - 2, 8], now=now,
    )
    assert first is not None
    assert first.deltas == (2**32 - 2, 8)
    assert '"first_seen_at":"2026-01-01T00:00:00+00:00"' in first.baseline_json

    wrapped = cumulative_counter_delta(
        first.baseline_json, boot_id=10, sequence=22, uptime_s=110,
        values=[1, 3], now=now + timedelta(seconds=10),
        wrapping_indices=frozenset({0}),
    )
    assert wrapped is not None
    assert wrapped.deltas == (3, 3)
    assert '"first_seen_at":"2026-01-01T00:00:00+00:00"' in wrapped.baseline_json

    assert cumulative_counter_delta(
        wrapped.baseline_json, boot_id=10, sequence=22, uptime_s=110,
        values=[1, 3], now=now + timedelta(seconds=11),
    ) is None
    assert cumulative_counter_delta(
        wrapped.baseline_json, boot_id=10, sequence=21, uptime_s=110,
        values=[1, 3], now=now + timedelta(seconds=11),
    ) is None

    restarted = cumulative_counter_delta(
        wrapped.baseline_json, boot_id=11, sequence=1, uptime_s=2,
        values=[4, 5], now=now + timedelta(seconds=120),
    )
    assert restarted is not None
    assert restarted.deltas == (4, 5)
    assert cumulative_counter_delta(
        restarted.baseline_json, boot_id=10, sequence=23, uptime_s=111,
        values=[2, 4], now=now + timedelta(seconds=121),
    ) is None


def test_snapshot_saturation_is_sticky_and_invalid_values_are_ignored() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = cumulative_counter_delta(
        None, boot_id=1, sequence=1, uptime_s=1, values=[4],
        now=now, saturated=True,
    )
    assert first is not None
    next_snapshot = cumulative_counter_delta(
        first.baseline_json, boot_id=1, sequence=2, uptime_s=2,
        values=[5], now=now + timedelta(seconds=1),
    )
    assert next_snapshot is not None
    assert '"saturated":true' in next_snapshot.baseline_json
    assert cumulative_counter_delta(
        None, boot_id=0, sequence=1, uptime_s=1, values=[1], now=now,
    ) is None
    assert cumulative_counter_delta(
        None, boot_id=1, sequence=1, uptime_s=1, values=[MAX_COUNTER_TOTAL + 1], now=now,
    ) is None


def test_time_buckets_roll_over_and_saturate() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as db:
        for hour in range(24 * 32):
            increment_time_buckets(
                db,
                CounterBucket,
                node_id="EAR-TEST",
                now=start + timedelta(hours=hour),
                deltas={"count": 1},
                counter_fields=("count",),
                flag_values={"observed": True},
            )
        db.commit()
        rows = list(db.scalars(select(CounterBucket)))
        assert len(rows) == 78
        assert sum(row.count for row in rows if row.resolution_s == 3_600) == 48
        assert sum(row.count for row in rows if row.resolution_s == 86_400) == 30 * 24
        assert all(row.observed for row in rows)

        latest_hour = max(
            (row for row in rows if row.resolution_s == 3_600),
            key=lambda row: row.bucket,
        )
        latest_hour.count = MAX_COUNTER_TOTAL - 1
        db.flush()
        increment_time_buckets(
            db,
            CounterBucket,
            node_id="EAR-TEST",
            now=start + timedelta(hours=24 * 32 - 1),
            deltas={"count": 2},
            counter_fields=("count",),
            flag_values={"observed": True},
        )
        db.commit()
        db.refresh(latest_hour)
        assert latest_hour.count == MAX_COUNTER_TOTAL
