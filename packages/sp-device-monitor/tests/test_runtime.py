"""Generic device-monitor regressions. The host device is a test stand-in, not Hub."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import (
    DeviceMonitorCheckpoint,
    DeviceMonitorEvent,
    DeviceMonitorGap,
    DeviceMonitorSample,
    HostDevice,
    SessionLocal,
    settings,
)
from harness import (
    reset_db as _reset_db,
)
from harness import (
    utcnow as _utcnow,
)
from sensor_platform.device_monitor import runtime as device_monitor


def _add_active_node(db, node_id: str, *, last_seen: datetime | None, lifecycle: str = "active") -> None:
    db.add(
        HostDevice(
            device_id=node_id,
            lifecycle_state=lifecycle,
            last_seen_at=last_seen,
        )
    )
    db.commit()


def _sample_states(db, node_id: str) -> list[str]:
    return list(
        db.scalars(
            select(DeviceMonitorSample.overall_availability)
            .where(DeviceMonitorSample.node_id == node_id)
            .order_by(DeviceMonitorSample.observed_at.asc())
        )
    )


def _counts(db, node_id: str) -> tuple[int, int]:
    samples = db.scalar(
        select(func.count()).select_from(DeviceMonitorSample).where(DeviceMonitorSample.node_id == node_id)
    )
    events = db.scalar(
        select(func.count()).select_from(DeviceMonitorEvent).where(DeviceMonitorEvent.node_id == node_id)
    )
    return int(samples or 0), int(events or 0)


def _disable(db, node_id: str, at: datetime) -> None:
    device_monitor.record_administrative_lifecycle(
        db, node_id=node_id, new_lifecycle="deactivated", at=at, actor="local-admin",
    )
    device = db.get(HostDevice, node_id)
    assert device is not None
    device.lifecycle_state = "deactivated"
    db.commit()


def _enable(db, node_id: str, at: datetime) -> None:
    device_monitor.record_administrative_lifecycle(
        db, node_id=node_id, new_lifecycle="active", at=at, actor="local-admin",
    )
    device = db.get(HostDevice, node_id)
    assert device is not None
    device.lifecycle_state = "active"
    db.commit()


def _diagnostics(db) -> dict:
    import json

    checkpoint = db.get(DeviceMonitorCheckpoint, settings.hub_id)
    assert checkpoint is not None and checkpoint.diagnostics
    return json.loads(checkpoint.diagnostics)


def _retain(db, now: datetime) -> dict:
    device_monitor._cycles_since_cleanup = device_monitor.CLEANUP_EVERY_CYCLES - 1
    device_monitor.run_monitor_cycle(db, observed_at=now)
    return _diagnostics(db)


def test_sample_records_overdue_and_resume() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        now = _utcnow()
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        result = device_monitor.sample_devices(db, observed_at=now)
        db.commit()
        assert result["sampled"] == 1

        reported = db.get(HostDevice, "OUTAAAAA")
        assert reported is not None
        reported.last_seen_at = now - timedelta(
            seconds=settings.device_online_window_s + 5
        )
        db.commit()

        later = now + timedelta(seconds=120)
        result = device_monitor.sample_devices(db, observed_at=later)
        db.commit()
        assert result["transitions"] >= 1

        events = [
            event.event_type
            for event in db.scalars(
                select(DeviceMonitorEvent).where(
                    DeviceMonitorEvent.node_id == "OUTAAAAA"
                )
            )
        ]
        assert "monitoring_started" in events
        assert "heartbeat_overdue" in events

        reported.last_seen_at = later
        db.commit()
        result = device_monitor.sample_devices(
            db, observed_at=later + timedelta(seconds=30)
        )
        db.commit()
        events = [
            event.event_type
            for event in db.scalars(
                select(DeviceMonitorEvent).where(
                    DeviceMonitorEvent.node_id == "OUTAAAAA"
                )
            )
        ]
        assert "heartbeat_resumed" in events

        samples = list(
            db.scalars(
                select(DeviceMonitorSample)
                .where(DeviceMonitorSample.node_id == "OUTAAAAA")
                .order_by(DeviceMonitorSample.observed_at.asc())
            )
        )
        assert [sample.overall_availability for sample in samples] == [
            "available",
            "unavailable",
            "available",
        ]
    finally:
        db.close()

def test_deactivated_devices_are_not_sampled() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        now = _utcnow()
        _add_active_node(db, "OUTBBBBB", last_seen=now, lifecycle="deactivated")
        result = device_monitor.sample_devices(db, observed_at=now)
        db.commit()
        assert result["sampled"] == 0
        assert db.scalar(select(func.count()).select_from(DeviceMonitorSample)) == 0

        summary = device_monitor.build_monitoring_summary(db, "OUTBBBBB")
        assert summary["eligibility"] == "excluded"
        assert summary["availability"]["current_state"] == "excluded"
        assert summary["health"]["state"] == "unknown"
    finally:
        db.close()

def test_never_seen_devices_are_skipped() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        _add_active_node(db, "OUTCCCCC", last_seen=None)
        result = device_monitor.sample_devices(db, observed_at=_utcnow())
        db.commit()
        assert result["sampled"] == 0
    finally:
        db.close()

def test_monitoring_gap_marks_unobserved_and_excludes_from_percent() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        t0 = _utcnow() - timedelta(hours=2)
        _add_active_node(db, "OUTDDDDD", last_seen=t0)
        device_monitor.sample_devices(db, observed_at=t0)
        db.commit()

        gap_start = t0 + timedelta(minutes=5)
        gap_end = t0 + timedelta(hours=1)
        device_monitor.sample_devices(
            db, observed_at=gap_end, monitoring_gap=(gap_start, gap_end)
        )
        db.commit()

        samples = list(
            db.scalars(
                select(DeviceMonitorSample)
                .where(DeviceMonitorSample.node_id == "OUTDDDDD")
                .order_by(DeviceMonitorSample.observed_at.asc())
            )
        )
        assert [sample.overall_availability for sample in samples] == [
            "available",
            "unavailable",
        ]
        assert samples[-1].overall_availability == "unavailable"

        window = device_monitor.compute_availability_window(
            samples,
            window_start=t0,
            window_end=gap_end + timedelta(minutes=1),
            hub_gaps=[(gap_start, gap_end)],
        )
        assert window["unobserved_seconds"] > 0
        assert (
            window["available_seconds"] + window["unavailable_seconds"]
            == window["eligible_seconds"]
        )
    finally:
        db.close()

def test_multi_device_prune_is_isolated(monkeypatch) -> None:
    _reset_db()
    monkeypatch.setattr(settings, "device_monitor_max_samples_per_device", 3)
    monkeypatch.setattr(settings, "device_monitor_max_events_per_device", 3)
    db = SessionLocal()
    try:
        now = _utcnow()
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        _add_active_node(db, "OUTBBBBB", last_seen=now)

        for index in range(6):
            stamp = now + timedelta(minutes=index)
            for node_id, online in (("OUTAAAAA", index % 2 == 0), ("OUTBBBBB", True)):
                reported = db.get(HostDevice, node_id)
                assert reported is not None
                reported.last_seen_at = (
                    stamp if online else stamp - timedelta(seconds=200)
                )
            db.commit()
            device_monitor.sample_devices(db, observed_at=stamp)
            db.commit()

        count_a = db.scalar(
            select(func.count())
            .select_from(DeviceMonitorSample)
            .where(DeviceMonitorSample.node_id == "OUTAAAAA")
        )
        count_b = db.scalar(
            select(func.count())
            .select_from(DeviceMonitorSample)
            .where(DeviceMonitorSample.node_id == "OUTBBBBB")
        )
        assert count_a == 3
        assert count_b <= 3
        assert count_b >= 1
    finally:
        db.close()

def test_score_ready_false_for_short_multi_day_coverage() -> None:
    samples = [
        DeviceMonitorSample(
            sample_id=str(uuid4()),
            hub_id=settings.hub_id,
            node_id="OUTAAAAA",
            observed_at=_utcnow() - timedelta(hours=2),
            overall_availability="available",
            overall_health="unknown",
        )
    ]
    window = device_monitor.compute_availability_window(
        samples,
        window_start=_utcnow() - timedelta(days=7),
        window_end=_utcnow(),
    )
    assert window["percent"] is not None
    assert window["score_ready"] is False
    assert window["low_coverage"] is True

@pytest.mark.parametrize("restart_delay_s", [15, 180])
def test_device_checkpoint_marks_restart_gap_as_unobserved(
    monkeypatch, restart_delay_s
) -> None:
    _reset_db()
    db = SessionLocal()
    try:
        db.execute(text("DROP TABLE IF EXISTS hub_monitor_checkpoints"))
        db.commit()
        first_at = _utcnow()
        _add_active_node(db, "OUTRESTART", last_seen=first_at)
        first = device_monitor.run_monitor_cycle(db, observed_at=first_at)
        assert first["sampled"] == 1
        assert db.scalar(
            select(DeviceMonitorCheckpoint.last_check_at)
        ) == first_at.isoformat()

        resumed_at = first_at + timedelta(seconds=restart_delay_s)
        reported = db.get(HostDevice, "OUTRESTART")
        assert reported is not None
        reported.last_seen_at = resumed_at
        db.commit()
        monkeypatch.setattr(device_monitor, "_last_check_at", None)
        device_monitor.run_monitor_cycle(db, observed_at=resumed_at)

        samples = db.scalars(
            select(DeviceMonitorSample)
            .where(DeviceMonitorSample.node_id == "OUTRESTART")
            .order_by(DeviceMonitorSample.observed_at)
        ).all()
        assert [sample.overall_availability for sample in samples] == ["available"]
        events = db.scalars(
            select(DeviceMonitorEvent.event_type)
            .where(DeviceMonitorEvent.node_id == "OUTRESTART")
            .order_by(DeviceMonitorEvent.occurred_at)
        ).all()
        assert events == ["monitoring_started"]
        hub_gaps = db.scalars(select(DeviceMonitorGap)).all()
        assert len(hub_gaps) == 1
        assert hub_gaps[0].reason == "process_restart"
        checked_at = resumed_at + timedelta(seconds=10)
        device_monitor.run_monitor_cycle(db, observed_at=checked_at)
        samples = db.scalars(
            select(DeviceMonitorSample)
            .where(DeviceMonitorSample.node_id == "OUTRESTART")
            .order_by(DeviceMonitorSample.observed_at)
        ).all()
        assert [sample.overall_availability for sample in samples] == ["available"]
        window = device_monitor.compute_availability_window(
            samples,
            window_start=first_at,
            window_end=checked_at,
            hub_gaps=[(hub_gaps[0].started_at, hub_gaps[0].ended_at)],
        )
        assert window["unobserved_seconds"] >= restart_delay_s - 1
        assert window["available_seconds"] >= 10
        assert (
            window["available_seconds"]
            + window["unavailable_seconds"]
            + window["unobserved_seconds"]
            + window["excluded_seconds"]
            == int((checked_at - first_at).total_seconds())
        )
    finally:
        db.close()

def test_device_worker_uses_device_monitor_interval(monkeypatch) -> None:
    _reset_db()
    monkeypatch.setattr(settings, "device_monitor_interval_s", 30)
    db = SessionLocal()
    start_at = _utcnow()
    now = [start_at]
    elapsed = [0]
    stopped = [False]
    _add_active_node(db, "OUTCADENCE", last_seen=now[0])
    observed_times: list[datetime] = []
    sample = device_monitor.sample_devices

    def counted_sample(session, **kwargs):
        observed_times.append(kwargs["observed_at"])
        return sample(session, **kwargs)

    class Clock:
        def is_set(self):
            return stopped[0]

        def wait(self, seconds):
            elapsed[0] += seconds
            now[0] += timedelta(seconds=seconds)
            reported = db.get(HostDevice, "OUTCADENCE")
            assert reported is not None
            reported.last_seen_at = now[0]
            db.commit()
            stopped[0] = elapsed[0] >= 120

    monkeypatch.setattr(device_monitor, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(device_monitor, "_stop", Clock())
    monkeypatch.setattr(device_monitor, "SessionLocal", lambda: db)
    monkeypatch.setattr(device_monitor, "_utcnow", lambda: now[0])
    monkeypatch.setattr(device_monitor, "sample_devices", counted_sample)
    try:
        device_monitor._loop()
        assert observed_times == [
            start_at + timedelta(seconds=elapsed)
            for elapsed in (0, 30, 60, 90)
        ]
        assert db.scalar(
            select(func.count())
            .select_from(DeviceMonitorSample)
            .where(DeviceMonitorSample.node_id == "OUTCADENCE")
        ) == 1
    finally:
        db.close()

def test_device_worker_start_is_idempotent(monkeypatch) -> None:
    class FakeThread:
        starts = 0

        def __init__(self, *, target, name, daemon):
            self.target = target
            self.name = name
            self.daemon = daemon
            self.started = False

        def is_alive(self):
            return self.started

        def start(self):
            self.started = True
            self.starts += 1

    monkeypatch.setattr(device_monitor.threading, "Thread", FakeThread)
    monkeypatch.setattr(device_monitor, "_thread", None)

    first = device_monitor.start_monitor_thread()
    second = device_monitor.start_monitor_thread()

    assert first is second
    assert first.name == "device-monitor"
    assert first.starts == 1

def test_device_cycle_commit_failure_preserves_previous_checkpoint(monkeypatch) -> None:
    _reset_db()
    db = SessionLocal()
    try:
        first_at = _utcnow()
        _add_active_node(db, "OUTCOMMIT", last_seen=first_at)
        device_monitor.run_monitor_cycle(db, observed_at=first_at)
        attempted_at = first_at + timedelta(seconds=30)
        reported = db.get(HostDevice, "OUTCOMMIT")
        assert reported is not None
        reported.last_seen_at = attempted_at
        db.commit()

        def fail_commit():
            raise RuntimeError("test commit failure")

        with monkeypatch.context() as patch:
            patch.setattr(db, "commit", fail_commit)
            with pytest.raises(RuntimeError, match="test commit failure"):
                device_monitor.run_monitor_cycle(db, observed_at=attempted_at)
        db.rollback()

        assert db.scalar(
            select(DeviceMonitorCheckpoint.last_check_at)
        ) == first_at.isoformat()
        assert device_monitor._last_check_at == first_at
    finally:
        db.close()

def test_enabled_device_stays_online_without_repeat_samples() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        reported = db.get(HostDevice, "OUTAAAAA")
        assert reported is not None
        for minute in range(1, 11):
            stamp = start + timedelta(minutes=minute)
            reported.last_seen_at = stamp
            db.commit()
            device_monitor.sample_devices(db, observed_at=stamp)
            db.commit()
        assert _sample_states(db, "OUTAAAAA") == ["available"]
        window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=start,
            window_end=start + timedelta(minutes=10),
        )
        assert window["available_seconds"] == 600
        assert window["unavailable_seconds"] == 0
        assert window["excluded_seconds"] == 0
    finally:
        db.close()

def test_enabled_device_becomes_unavailable() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        later = start + timedelta(minutes=30)
        reported = db.get(HostDevice, "OUTAAAAA")
        assert reported is not None
        reported.last_seen_at = start
        db.commit()
        device_monitor.sample_devices(db, observed_at=later)
        db.commit()
        window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=start,
            window_end=later + timedelta(minutes=30),
        )
        assert _sample_states(db, "OUTAAAAA") == ["available", "unavailable"]
        assert window["unavailable_seconds"] > 0
        assert window["excluded_seconds"] == 0
    finally:
        db.close()

def test_online_and_offline_devices_stop_accruing_when_disabled() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "ONLINE", last_seen=start)
        _add_active_node(db, "OFFLINE", last_seen=start - timedelta(minutes=10))
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        disabled_at = start + timedelta(hours=1)
        _disable(db, "ONLINE", disabled_at)
        _disable(db, "OFFLINE", disabled_at)
        assert _sample_states(db, "ONLINE") == ["available", "excluded"]
        assert _sample_states(db, "OFFLINE") == ["unavailable", "excluded"]
        window_end = disabled_at + timedelta(hours=24)
        for node_id in ("ONLINE", "OFFLINE"):
            window = device_monitor.compute_availability_window(
                list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == node_id))),
                window_start=disabled_at,
                window_end=window_end,
            )
            assert window["percent"] is None
            assert window["available_seconds"] == 0
            assert window["unavailable_seconds"] == 0
            assert window["excluded_seconds"] == 24 * 3600
            assert window["reason"] == "administratively_disabled"
    finally:
        db.close()

def test_reenable_starts_a_new_interval_without_rewriting_disabled_time() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        disabled_at = start + timedelta(hours=1)
        enabled_at = disabled_at + timedelta(hours=24)
        _disable(db, "OUTAAAAA", disabled_at)
        reported = db.get(HostDevice, "OUTAAAAA")
        assert reported is not None
        reported.last_seen_at = enabled_at
        db.commit()
        _enable(db, "OUTAAAAA", enabled_at)
        assert _sample_states(db, "OUTAAAAA") == ["available", "excluded", "unobserved"]
        device_monitor.sample_devices(db, observed_at=enabled_at + timedelta(seconds=30))
        db.commit()
        assert _sample_states(db, "OUTAAAAA")[-1] == "unobserved"
        reported.last_seen_at = enabled_at + timedelta(seconds=31)
        db.commit()
        device_monitor.sample_devices(db, observed_at=enabled_at + timedelta(seconds=40))
        db.commit()
        assert _sample_states(db, "OUTAAAAA")[-1] == "available"
        disabled_window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=disabled_at,
            window_end=enabled_at,
        )
        assert disabled_window["percent"] is None
        assert disabled_window["score_ready"] is False
        assert disabled_window["available_seconds"] == 0
        assert disabled_window["unavailable_seconds"] == 0
        assert disabled_window["excluded_seconds"] == 24 * 3600
    finally:
        db.close()

def test_reenable_without_keepalive_is_unobserved_not_downtime() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=None)
        _disable(db, "OUTAAAAA", start)
        _enable(db, "OUTAAAAA", start + timedelta(hours=2))
        assert _sample_states(db, "OUTAAAAA") == ["excluded", "unobserved"]
        window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=start,
            window_end=start + timedelta(hours=3),
        )
        assert window["unavailable_seconds"] == 0
        assert window["available_seconds"] == 0
        assert window["percent"] is None
    finally:
        db.close()

def test_hub_restart_while_disabled_does_not_record_downtime() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.run_monitor_cycle(db, observed_at=start)
        disabled_at = start + timedelta(seconds=60)
        _disable(db, "OUTAAAAA", disabled_at)
        before = _counts(db, "OUTAAAAA")
        device_monitor._last_check_at = None
        restarted = start + timedelta(hours=5)
        device_monitor.run_monitor_cycle(db, observed_at=restarted)
        assert _counts(db, "OUTAAAAA") == before
        assert "unobserved" not in _sample_states(db, "OUTAAAAA")
        window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=disabled_at,
            window_end=restarted,
        )
        assert window["unavailable_seconds"] == 0
        assert window["excluded_seconds"] == int((restarted - disabled_at).total_seconds())
    finally:
        db.close()

def test_monitoring_interruption_while_enabled_stays_unobserved() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.run_monitor_cycle(db, observed_at=start)
        device_monitor._last_check_at = None
        resumed = start + timedelta(hours=2)
        reported = db.get(HostDevice, "OUTAAAAA")
        assert reported is not None
        reported.last_seen_at = resumed
        db.commit()
        device_monitor.run_monitor_cycle(db, observed_at=resumed)
        states = _sample_states(db, "OUTAAAAA")
        assert states == ["available"]
        assert "excluded" not in states
        gap = db.scalar(select(DeviceMonitorGap))
        assert gap is not None
        window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=start,
            window_end=resumed,
            hub_gaps=[(gap.started_at, gap.ended_at)],
        )
        assert window["unavailable_seconds"] == 0
        assert window["unobserved_seconds"] >= 2 * 3600 - 1
    finally:
        db.close()

def test_mixed_and_fully_disabled_windows_do_not_invent_percentages() -> None:
    start = datetime(2026, 6, 1, tzinfo=UTC)
    samples = [
        DeviceMonitorSample(
            sample_id="available", hub_id=settings.hub_id, node_id="OUTAAAAA",
            observed_at=start, overall_availability="available", overall_health="unknown",
        ),
        DeviceMonitorSample(
            sample_id="excluded", hub_id=settings.hub_id, node_id="OUTAAAAA",
            observed_at=start + timedelta(hours=12), overall_availability="excluded",
            overall_health="unknown",
        ),
    ]
    mixed = device_monitor.compute_availability_window(
        samples, window_start=start, window_end=start + timedelta(hours=24),
    )
    assert mixed["available_seconds"] == 12 * 3600
    assert mixed["unavailable_seconds"] == 0
    assert mixed["excluded_seconds"] == 12 * 3600
    assert mixed["percent"] == 100.0
    disabled = device_monitor.compute_availability_window(
        samples[1:], window_start=start + timedelta(hours=12), window_end=start + timedelta(hours=36),
    )
    assert disabled["percent"] is None
    assert disabled["percent"] not in (0, 100)
    assert disabled["score_ready"] is False
    assert disabled["reason"] == "administratively_disabled"
    week = device_monitor.compute_availability_window(
        samples,
        window_start=start,
        window_end=start + timedelta(days=7),
    )
    assert week["excluded_seconds"] == (7 * 24 - 12) * 3600
    assert week["eligible_seconds"] == 12 * 3600
    assert week["low_coverage"] is False
    assert week["score_ready"] is True
    assert week["percent"] == 100.0

def test_repeated_cycles_do_not_grow_disabled_device_records() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "STEADY", last_seen=start)
        _add_active_node(db, "FLAPPING", last_seen=start)
        _add_active_node(db, "DISABLED", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        _disable(db, "DISABLED", start + timedelta(minutes=1))
        closed = _counts(db, "DISABLED")
        cycles = 48
        for index in range(1, cycles + 1):
            stamp = start + timedelta(minutes=index)
            flapping = db.get(HostDevice, "FLAPPING")
            steady = db.get(HostDevice, "STEADY")
            assert flapping is not None and steady is not None
            steady.last_seen_at = stamp
            flapping.last_seen_at = stamp if index % 2 else stamp - timedelta(minutes=10)
            db.commit()
            device_monitor.sample_devices(db, observed_at=stamp)
            db.commit()
        disabled_samples, _disabled_events = _counts(db, "DISABLED")
        steady_samples, _steady_events = _counts(db, "STEADY")
        flapping_samples, _flapping_events = _counts(db, "FLAPPING")
        assert disabled_samples - closed[0] == 0
        assert steady_samples == 1
        assert flapping_samples == cycles
    finally:
        db.close()

def test_legacy_open_interval_is_closed_forward_without_rewriting_earlier_samples() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        node = db.get(HostDevice, "OUTAAAAA")
        assert node is not None
        node.lifecycle_state = "deactivated"
        db.commit()
        before = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=start,
            window_end=start + timedelta(hours=4),
        )
        assert before["available_seconds"] == 4 * 3600
        device_monitor.sample_devices(db, observed_at=start + timedelta(hours=4))
        db.commit()
        after = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=start,
            window_end=start + timedelta(hours=6),
        )
        assert _sample_states(db, "OUTAAAAA") == ["available", "excluded"]
        assert after["available_seconds"] == 4 * 3600
        assert after["excluded_seconds"] == 2 * 3600
        assert after["unavailable_seconds"] == 0
    finally:
        db.close()

def test_cycle_diagnostics_distinguish_restart_from_delay_without_changing_gaps() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor._monitor_instance_id = "monitor-test"
        device_monitor.run_monitor_cycle(db, observed_at=start)
        first = _diagnostics(db)
        assert first["instance_id"] == "monitor-test"
        assert first["gap_reason"] == "none"
        assert first["gap_elapsed_s"] is None
        assert first["inter_cycle_s"] is None
        assert first["samples_written"] == 1
        assert first["events_written"] == 1
        assert first["cycle_duration_ms"] >= 0
        assert _sample_states(db, "OUTAAAAA") == ["available"]

        device_monitor._last_check_at = None
        restarted = start + timedelta(seconds=30)
        device_monitor.run_monitor_cycle(db, observed_at=restarted)
        restart = _diagnostics(db)
        assert restart["gap_reason"] == "process_restart"
        assert restart["gap_elapsed_basis"] == "since_last_checkpoint"
        assert restart["gap_elapsed_s"] == 30
        assert restart["inter_cycle_s"] is None
        assert restart["samples_written"] == 0
        assert restart["events_written"] == 0
        assert _sample_states(db, "OUTAAAAA") == ["available"]
        assert db.scalar(select(func.count()).select_from(DeviceMonitorGap)) == 1

        delayed = restarted + timedelta(seconds=121)
        device_monitor.run_monitor_cycle(db, observed_at=delayed)
        delay = _diagnostics(db)
        assert delay["gap_reason"] == "cycle_delayed"
        assert delay["gap_elapsed_s"] == 121
        assert delay["inter_cycle_s"] == 121
        assert settings.device_monitor_gap_threshold_s == 120
        assert settings.device_monitor_retention_days == 90
        assert settings.device_monitor_max_samples_per_device == 500
    finally:
        db.close()

def test_retention_diagnostics_record_removals_on_the_checkpoint() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        db.add_all(
            [
                DeviceMonitorSample(
                    sample_id="older-than-anchor",
                    hub_id=settings.hub_id,
                    node_id="OUTAAAAA",
                    observed_at=start - timedelta(days=200),
                    overall_availability="unavailable",
                    overall_health="unknown",
                    source="hub_observed",
                ),
                DeviceMonitorSample(
                    sample_id="anchor",
                    hub_id=settings.hub_id,
                    node_id="OUTAAAAA",
                    observed_at=start - timedelta(days=91),
                    overall_availability="available",
                    overall_health="unknown",
                    source="hub_observed",
                ),
            ]
        )
        db.commit()
        device_monitor._cycles_since_cleanup = 9
        device_monitor.run_monitor_cycle(db, observed_at=start)
        diagnostics = _diagnostics(db)
        assert diagnostics["retention_samples_deleted"] == 1
        assert diagnostics["retention_events_deleted"] == 0
        assert diagnostics["samples_written"] == 0
        retained = set(
            db.scalars(
                select(DeviceMonitorSample.sample_id).where(
                    DeviceMonitorSample.node_id == "OUTAAAAA"
                )
            )
        )
        assert retained == {"anchor"}
    finally:
        db.close()

def test_stable_history_keeps_one_anchor_and_calculates_availability() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        now = datetime(2026, 6, 1, tzinfo=UTC)
        opened = now - timedelta(days=800)
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        db.add(
            DeviceMonitorSample(
                sample_id="years",
                hub_id=settings.hub_id,
                node_id="OUTAAAAA",
                observed_at=opened,
                overall_availability="available",
                overall_health="unknown",
                source="hub_observed",
            )
        )
        db.commit()
        _retain(db, now)
        assert _sample_states(db, "OUTAAAAA") == ["available"]
        summary = device_monitor.build_monitoring_summary(db, "OUTAAAAA")
        day = summary["availability"]["windows"]["24h"]
        assert day["percent"] == 100.0
        assert day["score_ready"] is True
        assert day["available_seconds"] == 24 * 3600
        month = summary["availability"]["windows"]["30d"]
        assert month["percent"] == 100.0
        assert (
            month["available_seconds"]
            + month["unavailable_seconds"]
            + month["unobserved_seconds"]
            + month["excluded_seconds"]
            == 30 * 24 * 3600
        )
    finally:
        db.close()

def test_expired_events_do_not_change_availability_totals() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        now = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        db.add(
            DeviceMonitorSample(
                sample_id="current",
                hub_id=settings.hub_id,
                node_id="OUTAAAAA",
                observed_at=now - timedelta(days=2),
                overall_availability="available",
                overall_health="unknown",
                source="hub_observed",
            )
        )
        db.add(
            DeviceMonitorEvent(
                event_id="old-event",
                hub_id=settings.hub_id,
                node_id="OUTAAAAA",
                occurred_at=now - timedelta(days=91),
                observed_at=now - timedelta(days=91),
                event_type="monitoring_started",
                new_state="available",
            )
        )
        db.commit()
        before = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=now - timedelta(hours=24),
            window_end=now,
        )
        removed = device_monitor.cleanup_history(db, now)
        db.commit()
        assert removed["events_deleted"] == 1
        assert removed["samples_deleted"] == 0
        after = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=now - timedelta(hours=24),
            window_end=now,
        )
        assert after["available_seconds"] == before["available_seconds"]
        assert db.scalar(select(func.count()).select_from(DeviceMonitorEvent)) == 0
    finally:
        db.close()

def test_sample_ceiling_counts_the_anchor_and_keeps_genuine_transitions() -> None:
    _reset_db()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "device_monitor_max_samples_per_device", 3)
    db = SessionLocal()
    try:
        now = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        stamps = [
            now - timedelta(days=100),
            now - timedelta(hours=3),
            now - timedelta(hours=2),
            now - timedelta(hours=1),
        ]
        for index, stamp in enumerate(stamps):
            db.add(
                DeviceMonitorSample(
                    sample_id=f"s{index}",
                    hub_id=settings.hub_id,
                    node_id="OUTAAAAA",
                    observed_at=stamp,
                    overall_availability="available" if index % 2 == 0 else "unavailable",
                    overall_health="unknown",
                    source="hub_observed",
                )
            )
        db.commit()
        device_monitor.cleanup_history(db, now)
        db.commit()
        retained = list(
            db.scalars(
                select(DeviceMonitorSample.sample_id)
                .where(DeviceMonitorSample.node_id == "OUTAAAAA")
                .order_by(DeviceMonitorSample.observed_at)
            )
        )
        assert retained == ["s1", "s2", "s3"]
        assert "s0" not in retained
        assert len(retained) == 3
    finally:
        monkeypatch.undo()
        db.close()

def test_shorter_window_remains_when_connectivity_history_is_capped() -> None:
    _reset_db()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "device_monitor_max_samples_per_device", 2)
    now = datetime(2026, 6, 1, tzinfo=UTC)
    monkeypatch.setattr(device_monitor, "_utcnow", lambda: now)
    db = SessionLocal()
    try:
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        db.add_all(
            [
                DeviceMonitorSample(
                    sample_id="recent-a",
                    hub_id=settings.hub_id,
                    node_id="OUTAAAAA",
                    observed_at=now - timedelta(hours=20),
                    overall_availability="available",
                    overall_health="unknown",
                    source="hub_observed",
                ),
                DeviceMonitorSample(
                    sample_id="recent-b",
                    hub_id=settings.hub_id,
                    node_id="OUTAAAAA",
                    observed_at=now - timedelta(hours=1),
                    overall_availability="unavailable",
                    overall_health="unknown",
                    source="hub_observed",
                ),
            ]
        )
        db.commit()
        summary = device_monitor.build_monitoring_summary(db, "OUTAAAAA")
        day = summary["availability"]["windows"]["24h"]
        week = summary["availability"]["windows"]["7d"]
        assert day["score_ready"] is True
        assert day["percent"] is not None
        assert week["score_ready"] is False
        assert week["reason"] == "frequent_connectivity_changes"
        assert "limited to 24 hours" in week["explanation"]
        assert "device instability" not in week["explanation"]
    finally:
        monkeypatch.undo()
        db.close()

def test_hub_gaps_do_not_consume_device_rows_and_keep_later_transitions() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.run_monitor_cycle(db, observed_at=start)
        before = _counts(db, "OUTAAAAA")
        for offset in (30, 60):
            device_monitor._last_check_at = None
            reported = db.get(HostDevice, "OUTAAAAA")
            assert reported is not None
            reported.last_seen_at = start + timedelta(seconds=offset)
            db.commit()
            device_monitor.run_monitor_cycle(db, observed_at=start + timedelta(seconds=offset))
        assert _counts(db, "OUTAAAAA") == before
        assert db.scalar(select(func.count()).select_from(DeviceMonitorGap)) == 2
        changed = start + timedelta(seconds=90)
        reported = db.get(HostDevice, "OUTAAAAA")
        assert reported is not None
        reported.last_seen_at = changed - timedelta(seconds=settings.device_online_window_s + 5)
        db.commit()
        device_monitor._last_check_at = None
        device_monitor.run_monitor_cycle(db, observed_at=changed)
        assert _sample_states(db, "OUTAAAAA") == ["available", "unavailable"]
        assert "monitoring_resumed" not in list(
            db.scalars(select(DeviceMonitorEvent.event_type).where(DeviceMonitorEvent.node_id == "OUTAAAAA"))
        )
    finally:
        db.close()

def test_overlapping_hub_gaps_and_exclusion_account_for_the_whole_window() -> None:
    start = datetime(2026, 6, 1, tzinfo=UTC)
    end = start + timedelta(seconds=100)
    samples = [
        DeviceMonitorSample(
            sample_id="a",
            hub_id="local-test",
            node_id="OUTAAAAA",
            observed_at=start,
            overall_availability="available",
            overall_health="unknown",
            source="hub_observed",
        ),
        DeviceMonitorSample(
            sample_id="e",
            hub_id="local-test",
            node_id="OUTAAAAA",
            observed_at=start + timedelta(seconds=60),
            overall_availability="excluded",
            overall_health="unknown",
            source="hub_observed",
        ),
    ]
    window = device_monitor.compute_availability_window(
        samples,
        window_start=start,
        window_end=end,
        hub_gaps=[
            (start + timedelta(seconds=30), start + timedelta(seconds=80)),
            (start + timedelta(seconds=40), start + timedelta(seconds=70)),
        ],
    )
    assert window["available_seconds"] == 30
    assert window["unobserved_seconds"] == 30
    assert window["excluded_seconds"] == 40
    assert window["unavailable_seconds"] == 0
    assert (
        window["available_seconds"]
        + window["unavailable_seconds"]
        + window["unobserved_seconds"]
        + window["excluded_seconds"]
        == 100
    )
    assert window["percent"] is None
    assert window["eligible_seconds"] == 30

def test_discarded_hub_gaps_do_not_become_available_time(monkeypatch) -> None:
    _reset_db()
    monkeypatch.setattr(device_monitor, "MAX_HUB_GAPS", 1)
    db = SessionLocal()
    try:
        now = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=now)
        db.add(
            DeviceMonitorSample(
                sample_id="open",
                hub_id=settings.hub_id,
                node_id="OUTAAAAA",
                observed_at=now - timedelta(hours=5),
                overall_availability="available",
                overall_health="unknown",
                source="hub_observed",
            )
        )
        db.add_all(
            [
                DeviceMonitorGap(
                    gap_id="old-gap",
                    hub_id=settings.hub_id,
                    started_at=now - timedelta(hours=4),
                    ended_at=now - timedelta(hours=3),
                    reason="process_restart",
                    basis="since_last_checkpoint",
                ),
                DeviceMonitorGap(
                    gap_id="new-gap",
                    hub_id=settings.hub_id,
                    started_at=now - timedelta(hours=1),
                    ended_at=now - timedelta(minutes=30),
                    reason="cycle_delayed",
                    basis="since_last_checkpoint",
                ),
            ]
        )
        db.commit()
        removed = device_monitor.cleanup_history(db, now)
        db.commit()
        assert removed["gaps_deleted"] == 1
        checkpoint = db.get(DeviceMonitorCheckpoint, settings.hub_id)
        assert checkpoint is not None
        reliable = device_monitor._stored_time(checkpoint.gaps_reliable_after)
        assert reliable == now - timedelta(hours=3)
        window = device_monitor.compute_availability_window(
            list(db.scalars(select(DeviceMonitorSample).where(DeviceMonitorSample.node_id == "OUTAAAAA"))),
            window_start=now - timedelta(hours=5),
            window_end=now,
            hub_gaps=[(now - timedelta(hours=1), now - timedelta(minutes=30))],
            reliable_after=reliable,
        )
        assert window["available_seconds"] == int(2.5 * 3600)
        assert window["unobserved_seconds"] == int(2.5 * 3600)
        assert window["unavailable_seconds"] == 0
    finally:
        db.close()


def test_merged_event_pages_keep_the_first_page_snapshot() -> None:
    _reset_db()
    now = _utcnow()
    with SessionLocal() as db:
        db.add(
            HostDevice(
                device_id="OUTPAGE01",
                last_seen_at=now,
            )
        )
        db.add_all(
            [
                DeviceMonitorEvent(
                    event_id=f"event-{index}",
                    event_sequence=index,
                    hub_id=settings.hub_id,
                    node_id="OUTPAGE01",
                    occurred_at=now + timedelta(seconds=index),
                    observed_at=now + timedelta(seconds=index),
                    event_type="state_changed",
                    new_state="available",
                )
                for index in range(1, 4)
            ]
        )
        db.commit()

        first = device_monitor.list_recent_events(db, "OUTPAGE01", page_size=2)
        db.add(
            DeviceMonitorEvent(
                event_id="later-event",
                event_sequence=4,
                hub_id=settings.hub_id,
                node_id="OUTPAGE01",
                occurred_at=now + timedelta(seconds=4),
                observed_at=now + timedelta(seconds=4),
                event_type="state_changed",
                new_state="available",
            )
        )
        db.commit()
        second = device_monitor.list_recent_events(
            db,
            "OUTPAGE01",
            page=2,
            page_size=2,
            snapshot_id=first["pagination"]["snapshot_id"],
        )

    assert first["pagination"]["total_count"] == 3
    assert first["pagination"]["total_pages"] == 2
    assert [item["event_id"] for item in first["items"] + second["items"]] == [
        "event-3",
        "event-2",
        "event-1",
    ]
