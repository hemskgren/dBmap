from datetime import UTC, datetime, timedelta

from sensor_platform.security.source import configured_proxy_peers, trusted_source
from sensor_platform.security.usage import UsageStore, Use, source_summary
from sqlalchemy import create_engine


def test_source_requires_known_original_peer():
    proxies = frozenset({"10.0.0.1"})
    assert trusted_source("10.0.0.2", ["203.0.113.4"], proxies) is None
    assert trusted_source("10.0.0.1", ["203.0.113.4, 203.0.113.5"], proxies) is None
    assert trusted_source("10.0.0.1", ["203.0.113.4, 203.0.113.5"], proxies) is None
    assert trusted_source("10.0.0.1", ["::ffff:203.0.113.4"], proxies) == "203.0.113.4"
    assert trusted_source("10.0.0.1", ["2001:0db8::0001"], proxies) == "2001:db8::1"
    assert trusted_source("10.0.0.1", ["fe80::1%eth0"], proxies) is None


def test_named_proxy_is_trusted_only_at_its_resolved_address(monkeypatch):
    monkeypatch.setenv("SP_SECURITY_TRUSTED_PROXY_HOSTS", "nginx, *, 10.0.0.0/24")
    monkeypatch.delenv("SP_SECURITY_TRUSTED_PROXY_IPS", raising=False)

    def lookup(host, *_args, **_kwargs):
        assert host == "nginx"
        return [(None, None, None, None, ("172.20.0.3", 0))]

    monkeypatch.setattr("sensor_platform.security.source.socket.getaddrinfo", lookup)
    peers = configured_proxy_peers()
    assert peers == frozenset({"172.20.0.3"})
    assert trusted_source("172.20.0.3", ["203.0.113.9"], peers) == "203.0.113.9"
    assert trusted_source("203.0.113.9", ["203.0.113.9"], peers) is None
    assert trusted_source("172.20.0.3", ["203.0.113.9, 198.51.100.2"], peers) is None


def test_source_summary_distinguishes_missing_attribution_from_no_use():
    assert source_summary({"last_success": None, "recent_source_ips": []})["source_attribution"] == "not_observed"
    assert source_summary({
        "last_success": "2026-11-30T06:00:00+00:00", "recent_source_ips": [],
    })["source_attribution"] == "unavailable"
    summary = source_summary({
        "last_success": "2026-11-30T06:00:00+00:00",
        "recent_source_ips": [{"address": "203.0.113.9", "last_used": "2026-11-30T06:00:00+00:00"}],
    })
    assert summary["source_attribution"] == "recorded"
    assert summary["last_observed_source_ip"] == "203.0.113.9"


def test_usage_retry_eviction_restart_and_expiration(tmp_path):
    url = f"sqlite:///{tmp_path / 'neutral.db'}"
    engine = create_engine(url)
    store = UsageStore(engine)
    store.migrate()
    store.migrate()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    addresses = [f"203.0.113.{number}" for number in range(1, 7)]
    events = tuple(Use("credential", address) for address in addresses)
    store.apply("first", now, (events[0], events[0], *events[1:]))
    store.apply("first", now, (events[0], events[0], *events[1:]))
    store.apply("second", now + timedelta(seconds=1), (events[0], events[0]))
    engine.dispose()

    store = UsageStore(create_engine(url))
    view = store.get("credential")
    recent = view["recent_source_ips"]
    assert len(recent) == 5
    assert recent[0]["address"] == addresses[0]
    assert recent[0]["request_count"] == 2
    assert addresses[1] not in [row["address"] for row in recent]
    assert all(row["request_count"] == 1 for row in recent[1:])

    store.apply("expiry", now + timedelta(days=31), ())
    assert store.get("credential") == {"last_success": None, "recent_source_ips": []}


def test_concurrent_queue_is_bounded_and_flushes_on_stop(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from sensor_platform.security.usage import UsageCollector

    store = UsageStore(create_engine(f"sqlite:///{tmp_path / 'queue.db'}"))
    store.migrate()
    collector = UsageCollector(store, capacity=128)
    event = Use("credential", "203.0.113.10")
    with ThreadPoolExecutor(8) as workers:
        list(workers.map(collector.submit, [event] * 600))
    assert collector.queue.qsize() == 128
    assert collector.loss_observed

    collector.start()
    collector.stop()
    assert collector.last_flush is not None
    assert store.get("credential")["recent_source_ips"][0]["request_count"] == 128


def test_audit_age_and_count_limits(tmp_path):
    from sensor_platform.security.audit import AuditEvent, AuditStore

    store = AuditStore(
        create_engine(f"sqlite:///{tmp_path / 'audit.db'}"), denial_cap=1, protected_cap=2,
    )
    store.migrate()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    store.append(tuple(
        AuditEvent(
            occurred_at=now + timedelta(seconds=index),
            kind="inventory",
            outcome="success",
            principal_id=f"operator-{index}",
        )
        for index in range(3)
    ), now + timedelta(seconds=3))
    assert [event.principal_id for event in store.recent(100)] == ["operator-2", "operator-1"]
    store.append((), now + timedelta(days=31))
    assert store.recent(100) == []


def test_snapshot_stays_frozen_and_rejects_scope_change():
    import pytest
    from fastapi import HTTPException
    from sensor_platform.security.pagination import Snapshots

    snapshots = Snapshots()
    source = ["first", "second", "third"]
    first = snapshots.page("credentials", lambda: iter(source), 1, 2, "newest", None)
    snapshot = first["pagination"]["snapshot_id"]
    source.insert(0, "inserted after page one")
    second = snapshots.page("credentials", lambda: iter(source), 2, 2, "newest", snapshot)
    assert second["items"] == ["third"]
    assert second["pagination"]["total_count"] == 3
    with pytest.raises(HTTPException) as error:
        snapshots.page("policies", lambda: iter(source), 2, 2, "newest", snapshot)
    assert error.value.status_code == 409


def test_storage_lock_drops_bounded_batch_and_later_recovers(tmp_path):
    from time import monotonic, sleep

    from sensor_platform.security.usage import UsageCollector

    def wait(predicate):
        deadline = monotonic() + 5
        while not predicate() and monotonic() < deadline:
            sleep(0.005)
        assert predicate()

    engine = create_engine(f"sqlite:///{tmp_path / 'lock.db'}", connect_args={"timeout": 0.02})
    store = UsageStore(engine)
    store.migrate()
    collector = UsageCollector(store, capacity=8, interval=0.01, retry_window=0)
    event = Use("credential", "203.0.113.10")
    with engine.connect() as blocker:
        blocker.exec_driver_sql("BEGIN IMMEDIATE")
        collector.start()
        try:
            collector.submit(event)
            wait(lambda: collector.dropped >= 1)
            assert collector.storage_unavailable
            blocker.rollback()
            collector.submit(event)
            wait(lambda: store.get("credential")["last_success"] is not None)
            wait(lambda: not collector.storage_unavailable)
            assert collector.loss_observed and collector.dropped == 1
        finally:
            collector.stop()


def test_outbound_bridge_accepts_only_matching_credential(tmp_path):
    from threading import Event

    from sensor_platform.security.outbound import outbound_receiver, submit_outbound

    called = Event()
    endpoint = str(tmp_path / "outbound.sock")
    with outbound_receiver(endpoint, "synthetic-fixture-token", called.set):
        assert submit_outbound(endpoint, "different-fixture-token")
        assert not called.wait(0.08)
        assert submit_outbound(endpoint, "synthetic-fixture-token")
        assert called.wait(2)
    assert not submit_outbound(endpoint, "synthetic-fixture-token")


def test_ip_retention_runs_while_other_addresses_stay_active(tmp_path):
    store = UsageStore(create_engine(f"sqlite:///{tmp_path / 'active.db'}"))
    store.migrate()
    old = datetime(2026, 1, 1, tzinfo=UTC)
    store.apply("first", old, (Use("credential", "203.0.113.1"),))
    for day in range(1, 34):
        store.apply(f"daily-{day}", old + timedelta(days=day), (Use("credential", "203.0.113.2"),))
    assert [(row["address"], row["request_count"]) for row in store.get("credential")["recent_source_ips"]] == [
        ("203.0.113.2", 33)
    ]


def test_two_processes_retrying_the_same_batch_do_not_double_count(tmp_path):
    import subprocess
    import sys

    url = f"sqlite:///{tmp_path / 'workers.db'}"
    store = UsageStore(create_engine(url))
    store.migrate()
    command = '''
from datetime import UTC, datetime
from sqlalchemy import create_engine
from sensor_platform.security.usage import Use, UsageStore
import sys

store = UsageStore(create_engine(sys.argv[1]))
store.apply("shared", datetime(2026, 1, 1, tzinfo=UTC), (Use("credential", "203.0.113.1"),))
'''
    workers = [subprocess.Popen([sys.executable, "-c", command, url]) for _ in range(2)]
    try:
        for worker in workers:
            assert worker.wait(timeout=15) == 0
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
    assert store.get("credential")["recent_source_ips"][0]["request_count"] == 1


def test_last_success_uses_the_authentication_time(tmp_path):
    store = UsageStore(create_engine(f"sqlite:///{tmp_path / 'event-time.db'}"))
    store.migrate()
    occurred = datetime(2026, 12, 8, 1, 2, 3, tzinfo=UTC)
    flushed = occurred + timedelta(seconds=9)
    store.apply("batch", flushed, (Use("credential", "203.0.113.8", None, None, occurred),))
    assert store.get("credential")["last_success"] == occurred.isoformat()
    assert store.get("credential")["recent_source_ips"][0]["last_used"] == occurred.isoformat()
    rejected = store.apply(
        "future", flushed, (Use("credential", "203.0.113.9", None, None, flushed + timedelta(minutes=3)),),
    )
    assert rejected == 1
    assert store.get("credential")["last_success"] == occurred.isoformat()


def test_unobserved_denial_reason_stays_empty(tmp_path):
    from sensor_platform.security.audit import AuditStore
    from sensor_platform.security.usage import Failure, UsageCollector

    store = UsageStore(create_engine(f"sqlite:///{tmp_path / 'reason.db'}"))
    audit = AuditStore(create_engine(f"sqlite:///{tmp_path / 'reason.db'}"))
    store.migrate()
    audit.migrate()
    collector = UsageCollector(store, audit=audit, interval=0.01)
    collector.submit(Failure(
        401, datetime(2026, 12, 8, tzinfo=UTC), "mqtt", "mqtt-password",
        "operation.other", None, "203.0.113.7", None, None, None, False,
    ))
    collector.flush_ready()
    stored = audit.recent(5)
    assert stored[0].reason is None
    assert stored[0].protocol == "mqtt"
    assert stored[0].credential_id is None


def test_audit_retry_is_idempotent(tmp_path):
    from sensor_platform.security.audit import AuditEvent, AuditStore

    store = AuditStore(create_engine(f"sqlite:///{tmp_path / 'retry-audit.db'}"))
    store.migrate()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    event = AuditEvent(occurred_at=now, kind="authentication", outcome="denied", count=7)
    store.append((event,), now, "batch")
    store.append((event,), now, "batch")
    stored = store.recent(10)
    assert len(stored) == 1
    assert stored[0].count == 7
    assert stored[0].kind == "authentication"
