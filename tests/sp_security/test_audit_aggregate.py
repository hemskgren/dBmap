"""Contextual audit aggregation, limits, migration, and request attribution."""

from datetime import UTC, datetime, timedelta
from time import perf_counter

import pytest
from fastapi import FastAPI
from sensor_platform.security.audit import (
    FLUSH_KEY_LIMIT,
    SOURCE_LIMIT,
    AuditEvent,
    AuditStore,
    window_start,
)
from sensor_platform.security.instrumentation import (
    TrackUsage,
    note_audit,
    note_principal,
)
from sensor_platform.security.source import CaptureOriginalPeer, trusted_source
from sensor_platform.security.usage import (
    Failure,
    PolicyGap,
    UsageCollector,
    UsageStore,
)
from sqlalchemy import create_engine, text
from starlette.responses import JSONResponse


def _store(tmp_path, name="audit.db", **kwargs):
    engine = create_engine(f"sqlite:///{tmp_path / name}")
    store = AuditStore(engine, **kwargs)
    store.migrate()
    return store


def _denial(moment, source, operation="device.desired_firmware.read", **kwargs):
    return AuditEvent(
        occurred_at=moment, first_seen=moment, kind="authentication", outcome="denied",
        protocol="https", mechanism="bearer", operation=operation,
        reason="credential_unrecognized", source=source, source_state="recorded",
        context="recorded", service_id="hub", **kwargs,
    )


def test_audit_package_has_no_product_dependency():
    from pathlib import Path

    from sensor_platform import security

    root = Path(security.__file__).resolve().parent
    for path in root.glob("*.py"):
        text = path.read_text()
        assert "import app" not in text
        assert "dBmap" not in text
        assert "regional.hub" not in text


def test_window_boundaries_are_deterministic():
    moment = datetime(2026, 11, 30, 20, 9, 29, tzinfo=UTC)
    opened = window_start(moment)
    assert opened == datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
    assert window_start(opened + timedelta(minutes=10)) == opened + timedelta(minutes=10)
    assert window_start(opened - timedelta(microseconds=1)) == opened - timedelta(minutes=10)


def test_same_context_aggregates_across_flushes_and_a_reopened_store(tmp_path):
    store = _store(tmp_path)
    opened = datetime(2026, 11, 30, 20, 1, tzinfo=UTC)
    later = opened + timedelta(minutes=4)
    store.append((_denial(opened, "203.0.113.10"),), opened, "one")
    store.append((_denial(later, "203.0.113.10"),), later, "two")
    reopened = AuditStore(store.engine)
    reopened.migrate()
    reopened.append((_denial(later + timedelta(minutes=1), "203.0.113.10"),), later, "three")
    rows = list(reopened.iter_recent(10))
    assert len(rows) == 1
    assert rows[0].count == 3
    assert rows[0].first_seen == opened
    assert rows[0].occurred_at == later + timedelta(minutes=1)
    assert rows[0].principal_id is None


def test_failed_authentication_discards_offered_identity(tmp_path):
    store = _store(tmp_path)
    moment = datetime(2026, 11, 30, 20, 9, tzinfo=UTC)
    store.append((
        _denial(moment, "203.0.113.10", principal_id="ear-001", credential_id="not-established"),
    ), moment)
    row = store.recent(1)[0]
    assert row.principal_id is None
    assert row.credential_id is None


def test_authorization_denial_keeps_established_identity(tmp_path):
    store = _store(tmp_path)
    moment = datetime(2026, 11, 30, 20, 9, tzinfo=UTC)
    store.append((AuditEvent(
        occurred_at=moment, first_seen=moment, kind="authorization", outcome="denied",
        protocol="https", mechanism="bearer", operation="hub.api", reason="not_authorized",
        source="203.0.113.8", source_state="recorded", principal_id="local-viewer",
        credential_id="viewer-credential", context="recorded", service_id="hub",
    ),), moment)
    row = store.recent(1)[0]
    assert row.kind == "authorization"
    assert row.principal_id == "local-viewer"
    assert row.credential_id == "viewer-credential"


def test_source_cap_counts_the_rest_as_suppressed(tmp_path):
    store = _store(tmp_path)
    moment = datetime(2026, 11, 30, 20, 1, tzinfo=UTC)
    events = tuple(
        _denial(moment + timedelta(seconds=index), f"203.0.113.{index}")
        for index in range(SOURCE_LIMIT + 5)
    )
    store.append(events, moment)
    recorded = [row for row in store.iter_recent(100) if row.source_state == "recorded"]
    suppressed = [row for row in store.iter_recent(100) if row.source_state == "suppressed"]
    assert len(recorded) == SOURCE_LIMIT
    assert len(suppressed) == 1
    assert suppressed[0].count == 5
    assert suppressed[0].source is None
    again = AuditStore(store.engine)
    again.migrate()
    again.append((_denial(moment + timedelta(seconds=50), "198.51.100.9"),), moment)
    suppressed = [row for row in again.iter_recent(100) if row.source_state == "suppressed"]
    assert suppressed[0].count == 6


def test_flush_key_limit_retains_the_remainder(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'flush.db'}")
    usage, audit = UsageStore(engine), AuditStore(engine)
    usage.migrate()
    audit.migrate()
    collector = UsageCollector(usage, audit=audit, interval=60)
    moment = datetime(2026, 11, 30, 20, 1, tzinfo=UTC)
    for index in range(FLUSH_KEY_LIMIT + 10):
        collector.submit(Failure(
            401, moment, "https", "bearer", "device.desired_firmware.read",
            "credential_unrecognized", f"198.51.{index // 250}.{index % 250}",
        ))
    collector.flush_ready()
    assert sum(row.count for row in audit.iter_recent(1000)) == FLUSH_KEY_LIMIT
    assert collector.audit_pending == 10
    assert collector.loss_observed is False
    collector.flush_ready()
    assert collector.audit_pending == 0
    assert sum(row.count for row in audit.iter_recent(1000)) == FLUSH_KEY_LIMIT + 10


def test_denial_queue_cannot_drop_a_policy_event(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'queues.db'}")
    usage, audit = UsageStore(engine), AuditStore(engine)
    usage.migrate()
    audit.migrate()
    collector = UsageCollector(usage, capacity=2, protected_capacity=2, audit=audit, interval=60)
    moment = datetime(2026, 11, 30, 20, 1, tzinfo=UTC)
    for _ in range(5):
        collector.submit(Failure(401, moment, "https", "bearer", "hub.api", "credential_missing", None))
    collector.submit(PolicyGap(moment, "local-admin", "admin-credential"))
    collector.submit(AuditEvent(
        occurred_at=moment, kind="credential", outcome="success", reason="credential_rotated",
        operation="credential.rotate", protocol="https", credential_id="rotated-credential",
        context="recorded", source_state="unavailable",
    ))
    assert collector.denial_dropped == 3
    assert collector.protected_dropped == 0
    assert collector.loss_observed
    collector.flush_ready()
    kinds = {row.kind for row in audit.iter_recent(10)}
    assert "policy" in kinds
    assert "credential" in kinds
    denial_cap = AuditStore(engine, denial_cap=1, protected_cap=5)
    denial_cap.migrate()
    denial_cap.append(tuple(
        _denial(moment + timedelta(minutes=10 * index), "203.0.113.10") for index in range(4)
    ), moment + timedelta(minutes=30))
    denial_cap.append((AuditEvent(
        occurred_at=moment, kind="policy", outcome="unavailable", reason="policy_unavailable",
        operation="policy.evaluate", protocol="https", context="recorded", source_state="unavailable",
    ),), moment)
    kept = list(denial_cap.iter_recent(10))
    assert any(row.kind == "policy" for row in kept)
    assert sum(row.count for row in kept if row.kind == "authentication") == 1


def test_legacy_rows_keep_their_counts(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as db:
        db.execute(text("""
            CREATE TABLE sp_security_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL, kind TEXT NOT NULL,
                outcome TEXT NOT NULL, credential_id TEXT,
                principal_id TEXT, count INTEGER NOT NULL
            )
        """))
        db.execute(text("""
            INSERT INTO sp_security_audit
            (occurred_at, kind, outcome, credential_id, principal_id, count)
            VALUES ('2026-11-30T20:09:38.000000Z', 'authentication', 'denied', NULL, NULL, 2)
        """))
    store = AuditStore(engine)
    store.migrate()
    with engine.begin() as db:
        db.execute(text("""
            INSERT INTO sp_security_audit
            (occurred_at, kind, outcome, credential_id, principal_id, count)
            VALUES ('2026-11-30T20:13:18.000000Z', 'authentication', 'denied', NULL, NULL, 1)
        """))
    rows = store.fetch(store.matching_ids({}, "oldest"))
    assert [row["count"] for row in rows] == [2, 1]
    assert {row["context"] for row in rows} == {"legacy"}
    assert {row["source_state"] for row in rows} == {"unavailable"}
    filtered = store.fetch(store.matching_ids({"context": "legacy"}, "newest"))
    assert len(filtered) == 2
    with pytest.raises(ValueError):
        store.matching_ids({"operation": "GET /secret?token=1"}, "newest")


def test_request_uses_event_time_and_trusted_source_only():
    app = FastAPI()
    engine = create_engine("sqlite://")
    usage, audit = UsageStore(engine), AuditStore(engine)
    usage.migrate()
    audit.migrate()
    collector = UsageCollector(usage, audit=audit, interval=60)
    collector.service_id = "hub"

    @app.get("/api/v1/device/desired-firmware")
    def missing():
        note_audit(
            operation="device.desired_firmware.read", reason="credential_missing", mechanism="bearer",
        )
        return JSONResponse({"detail": "device API token required"}, status_code=401)

    @app.get("/api/v1/admin")
    def denied():
        note_principal("local-viewer", "viewer-credential")
        note_audit(operation="hub.api", reason="not_authorized", mechanism="bearer")
        return JSONResponse({"detail": "access denied by policy"}, status_code=403)

    app.add_middleware(TrackUsage, collector=collector, trusted_peers=frozenset({"127.0.0.1"}))
    app.add_middleware(CaptureOriginalPeer)

    async def call(path, headers):
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode(),
            "query_string": b"", "headers": headers, "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 80), "root_path": "",
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        sent = []

        async def send(message):
            sent.append(message)

        await app(scope, receive, send)
        return next(message["status"] for message in sent if message["type"] == "http.response.start")

    import asyncio
    assert asyncio.run(call("/api/v1/device/desired-firmware", [])) == 401
    assert asyncio.run(call(
        "/api/v1/admin", [(b"x-forwarded-for", b"203.0.113.8")],
    )) == 403
    assert trusted_source("198.51.100.1", ["203.0.113.9"], frozenset({"127.0.0.1"})) is None
    assert trusted_source("127.0.0.1", ["203.0.113.8", "198.51.100.4"], frozenset({"127.0.0.1"})) is None
    collector.flush_ready()
    rows = {row.kind: row for row in audit.iter_recent(10)}
    assert rows["authentication"].operation == "device.desired_firmware.read"
    assert rows["authentication"].reason == "credential_missing"
    assert rows["authentication"].source_state == "unavailable"
    assert rows["authentication"].principal_id is None
    assert rows["authentication"].service_id == "hub"
    assert rows["authorization"].principal_id == "local-viewer"
    assert rows["authorization"].source == "203.0.113.8"
    assert rows["authentication"].occurred_at <= datetime.now(UTC)


def test_sustained_denials_stay_bounded(tmp_path):
    store = _store(tmp_path, "load.db")
    moment = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
    started = perf_counter()
    for batch in range(20):
        store.append(tuple(
            _denial(moment + timedelta(seconds=batch), f"203.0.113.{index}")
            for index in range(40)
        ), moment)
    elapsed = perf_counter() - started
    rows = list(store.iter_recent(1000))
    recorded = [row for row in rows if row.source_state == "recorded"]
    suppressed = [row for row in rows if row.source_state == "suppressed"]
    assert len(recorded) == SOURCE_LIMIT
    assert sum(row.count for row in suppressed) == 20 * (40 - SOURCE_LIMIT)
    sizes = store.database_bytes()
    assert sizes["database"] < 2_000_000
    assert elapsed < 30
    submit_started = perf_counter()
    engine = create_engine(f"sqlite:///{tmp_path / 'latency.db'}")
    usage, audit = UsageStore(engine), AuditStore(engine)
    usage.migrate()
    audit.migrate()
    collector = UsageCollector(usage, audit=audit, interval=60)
    for index in range(1000):
        collector.submit(Failure(
            401, moment, "https", "bearer", "hub.api", "credential_rejected", None,
        ))
    submit_elapsed = perf_counter() - submit_started
    assert submit_elapsed < 1
    print(
        f"AUDIT_LOAD rows={len(rows)} database_bytes={sizes['database']} "
        f"journal_bytes={sizes['journal']} wal_bytes={sizes['wal']} "
        f"flush_seconds={elapsed:.3f} submit_1000_seconds={submit_elapsed:.4f}"
    )


def test_rotation_event_does_not_replace_creation(tmp_path):
    store = _store(tmp_path, "lifecycle.db")
    created = datetime(2026, 11, 20, tzinfo=UTC)
    rotated = datetime(2026, 12, 1, tzinfo=UTC)
    store.append((
        AuditEvent(
            occurred_at=rotated, kind="credential", outcome="success",
            credential_id="regional.inbound.hub", reason="credential_rotated",
            principal_id="admin-2", operation="credential.rotate",
        ),
        AuditEvent(
            occurred_at=created, kind="credential", outcome="success",
            credential_id="regional.inbound.hub", reason="credential_created",
            principal_id="admin-1", operation="credential.create",
        ),
    ), rotated)
    creation, rotation = store.credential_lifecycle()["regional.inbound.hub"]
    assert creation.occurred_at == created
    assert creation.principal_id == "admin-1"
    assert rotation.occurred_at == rotated
    assert rotation.principal_id == "admin-2"
    only_rotation = _store(tmp_path, "rotation-only.db")
    only_rotation.append((AuditEvent(
        occurred_at=rotated, kind="credential", outcome="success",
        credential_id="regional.inbound.hub", reason="credential_rotated",
        principal_id="admin-2", operation="credential.rotate",
    ),), rotated)
    creation, rotation = only_rotation.credential_lifecycle()["regional.inbound.hub"]
    assert creation is None
    assert rotation.occurred_at == rotated
