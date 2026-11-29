from datetime import UTC, datetime, timedelta

from sensor_platform.security.source import trusted_source
from sensor_platform.security.usage import UsageStore, Use
from sqlalchemy import create_engine


def test_source_requires_known_original_peer():
    proxies = frozenset({"10.0.0.1"})
    assert trusted_source("10.0.0.2", ["203.0.113.4"], proxies) is None
    assert trusted_source("10.0.0.1", ["203.0.113.4, 203.0.113.5"], proxies) is None
    assert trusted_source("10.0.0.1", ["203.0.113.4, 203.0.113.5"], proxies) is None
    assert trusted_source("10.0.0.1", ["::ffff:203.0.113.4"], proxies) == "203.0.113.4"
    assert trusted_source("10.0.0.1", ["2001:0db8::0001"], proxies) == "2001:db8::1"
    assert trusted_source("10.0.0.1", ["fe80::1%eth0"], proxies) is None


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

    store = AuditStore(create_engine(f"sqlite:///{tmp_path / 'audit.db'}"), cap=2)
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
