from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.config import settings

settings.database_url = "sqlite:///" + str(Path("/tmp/dbmap-bootstrap-test.db"))

settings.admin_token = "test-admin"

settings.viewer_token = "test-viewer"

settings.mqtt_enabled = False

settings.device_monitor_enabled = True

settings.hub_id = "local-test"

settings.device_monitor_gap_threshold_s = 120

settings.device_online_window_s = 90

settings.device_monitor_retention_days = 90

settings.device_monitor_max_samples_per_device = 500

settings.device_monitor_max_events_per_device = 500

from app import db as db_module
from app import device_monitor, service
from app.db import (
    LEGACY_MONITOR_TABLES,
    SessionLocal,
    cleanup_legacy_monitor_tables,
    engine,
    init_db,
)
from app.main import create_app
from app.models import (
    Base,
    DeviceDiagEvent,
    DeviceMonitorCheckpoint,
    DeviceMonitorEvent,
    DeviceMonitorGap,
    DeviceMonitorSample,
    Node,
    ReportedState,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text


def _utcnow() -> datetime:
    return datetime.now(UTC)

def _reset_db() -> None:
    Base.metadata.drop_all(bind=engine)
    init_db()
    device_monitor._cycles_since_cleanup = 0
    device_monitor._last_check_at = None

def test_new_schema_does_not_create_legacy_monitor_tables(
    tmp_path, monkeypatch
) -> None:
    new_engine = create_engine(f"sqlite:///{tmp_path / 'bootstrap.db'}")
    try:
        monkeypatch.setattr(db_module, "engine", new_engine)
        db_module.init_db()
        assert cleanup_legacy_monitor_tables(force=True) == ()
        tables = set(inspect(new_engine).get_table_names())
        assert "device_monitor_checkpoints" in tables
        assert not {
            "hub_monitor_samples",
            "hub_monitor_events",
            "hub_monitor_checkpoints",
            "public_monitor_samples",
            "public_monitor_events",
            "public_monitor_checkpoints",
            "public_monitor_transitions",
        } & tables
    finally:
        new_engine.dispose()

def test_legacy_monitor_upgrade_drops_only_allowlisted_tables() -> None:
    _reset_db()
    expected_tables = {
        "hub_monitor_samples",
        "hub_monitor_events",
        "hub_monitor_checkpoints",
        "public_monitor_samples",
        "public_monitor_events",
        "public_monitor_checkpoints",
        "public_monitor_transitions",
    }
    assert set(LEGACY_MONITOR_TABLES) == expected_tables
    db = SessionLocal()
    try:
        for table in sorted(expected_tables):
            db.execute(text(f'DROP TABLE IF EXISTS "{table}"'))
        db.commit()
        for table in sorted(expected_tables):
            if table == "hub_monitor_checkpoints":
                db.execute(
                    text(
                        "CREATE TABLE hub_monitor_checkpoints "
                        "(hub_id VARCHAR(64) PRIMARY KEY, last_check_at VARCHAR(40) NOT NULL)"
                    )
                )
                db.execute(
                    text(
                        "INSERT INTO hub_monitor_checkpoints (hub_id, last_check_at) "
                        "VALUES (:hub_id, :last_check_at)"
                    ),
                    {
                        "hub_id": settings.hub_id,
                        "last_check_at": _utcnow().isoformat(),
                    },
                )
                db.execute(
                    text(
                        "INSERT INTO hub_monitor_checkpoints (hub_id, last_check_at) "
                        "VALUES ('retired-hub', 'invalid')"
                    )
                )
            else:
                db.execute(
                    text(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY, hub_id TEXT)')
                )
            index_name = f"legacy_cleanup_idx_{table}"
            db.execute(
                text(f'CREATE INDEX "{index_name}" ON "{table}" (hub_id)')
            )
        db.execute(text("DROP TABLE IF EXISTS unrelated_archive"))
        db.execute(text("CREATE TABLE unrelated_archive (id INTEGER PRIMARY KEY)"))
        db.execute(text("INSERT INTO unrelated_archive (id) VALUES (7)"))

        observed_at = _utcnow()
        db.execute(
            text(
                "INSERT INTO device_monitor_samples "
                "(sample_id, hub_id, node_id, observed_at, overall_availability, "
                "overall_health, source) "
                "VALUES ('sample-kept', :hub_id, 'OUTKEEP', :observed_at, "
                "'available', 'unknown', 'hub_observed')"
            ),
            {"hub_id": settings.hub_id, "observed_at": observed_at.isoformat()},
        )
        db.execute(
            text(
                "INSERT INTO device_diag_state "
                "(node_id, hub_id, last_diag_json, has_diag_evidence, last_health, "
                "pending_ota_json, updated_at) "
                "VALUES ('OUTKEEP', :hub_id, '{}', 0, 'unknown', '{}', :updated_at)"
            ),
            {"hub_id": settings.hub_id, "updated_at": observed_at.isoformat()},
        )
        db.execute(
            text(
                "CREATE TABLE observations ("
                "observation_id VARCHAR(64) PRIMARY KEY, "
                "node_id VARCHAR(64) NOT NULL, "
                "sequence_number INTEGER NOT NULL, "
                "event_time_utc VARCHAR(40) NOT NULL, "
                "received_time_utc VARCHAR(40) NOT NULL, "
                "payload_json TEXT NOT NULL)"
            )
        )
        db.execute(
            text(
                "INSERT INTO observations "
                "(observation_id, node_id, sequence_number, event_time_utc, "
                "received_time_utc, payload_json) "
                "VALUES ('observation-kept', 'OUTKEEP', 1, :event_time, "
                ":received_time, '{}')"
            ),
            {
                "event_time": observed_at.isoformat(),
                "received_time": observed_at.isoformat(),
            },
        )
        db.commit()

        init_db()

        tables = set(inspect(engine).get_table_names())
        assert not expected_tables & tables
        assert "unrelated_archive" in tables
        assert {
            "device_monitor_samples",
            "device_monitor_events",
            "device_monitor_checkpoints",
            "device_diag_state",
            "device_diag_events",
            "observations",
        } <= tables
        assert db.scalar(
            text(
                "SELECT COUNT(*) FROM device_monitor_samples "
                "WHERE sample_id = 'sample-kept'"
            )
        ) == 1
        assert db.scalar(
            text("SELECT COUNT(*) FROM device_diag_state WHERE node_id = 'OUTKEEP'")
        ) == 1
        assert db.scalar(
            text(
                "SELECT COUNT(*) FROM observations "
                "WHERE observation_id = 'observation-kept'"
            )
        ) == 1
        assert db.scalar(text("SELECT COUNT(*) FROM unrelated_archive WHERE id = 7")) == 1
        assert db.scalar(
            text(
                "SELECT last_check_at FROM device_monitor_checkpoints "
                "WHERE hub_id = :hub_id"
            ),
            {"hub_id": settings.hub_id},
        )
        remaining_indexes = {
            name
            for name in (
                f"legacy_cleanup_idx_{table}" for table in expected_tables
            )
            if db.scalar(
                text("SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name=:name"),
                {"name": name},
            )
        }
        assert remaining_indexes == set()
        assert cleanup_legacy_monitor_tables(force=True) == ()
    finally:
        db.close()

def test_legacy_checkpoint_cleanup_waits_for_device_checkpoint() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        db.execute(text("DROP TABLE IF EXISTS hub_monitor_checkpoints"))
        db.execute(text("DROP TABLE IF EXISTS hub_monitor_samples"))
        db.commit()
        db.execute(
            text(
                "CREATE TABLE hub_monitor_checkpoints "
                "(hub_id VARCHAR(64) PRIMARY KEY, last_check_at VARCHAR(40) NOT NULL)"
            )
        )
        db.execute(
            text(
                "CREATE TABLE hub_monitor_samples "
                "(id INTEGER PRIMARY KEY, hub_id VARCHAR(64))"
            )
        )
        db.commit()

        init_db()

        assert inspect(engine).has_table("hub_monitor_checkpoints")
        assert not inspect(engine).has_table("hub_monitor_samples")

        now = _utcnow()
        _add_active_node(db, "OUTNEWCHECKPOINT", last_seen=now)
        device_monitor.run_monitor_cycle(db, observed_at=now)

        assert not inspect(engine).has_table("hub_monitor_checkpoints")
        assert db.scalar(
            select(DeviceMonitorCheckpoint.last_check_at)
        ) == now.isoformat()
    finally:
        if inspect(engine).has_table("hub_monitor_checkpoints"):
            db.execute(text("DROP TABLE IF EXISTS hub_monitor_checkpoints"))
            db.commit()
        db.close()

def _add_active_node(
    db, node_id: str, *, last_seen: datetime | None, lifecycle: str = "active"
) -> None:
    db.add(
        Node(
            node_id=node_id,
            node_type="output",
            hardware_revision="test",
            provisioning_state="provisioned",
            lifecycle_state=lifecycle,
        )
    )
    db.add(
        ReportedState(
            node_id=node_id,
            firmware_version="1.0.0",
            last_seen_at=last_seen,
        )
    )
    db.commit()

def test_node_detail_includes_monitoring_and_events_endpoint() -> None:
    _reset_db()
    client = TestClient(create_app())
    created = client.post(
        "/api/v1/nodes",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
        json={"node_type": "output", "hardware_revision": "rev-a"},
    )
    assert created.status_code == 200, created.text
    node_id = created.json()["node_id"]

    db = SessionLocal()
    try:
        service.apply_reported(db, node_id, {})
        device_monitor.sample_devices(db, observed_at=_utcnow())
        db.commit()
    finally:
        db.close()

    detail = client.get(
        f"/api/v1/devices/{node_id}",
        headers={"Authorization": f"Bearer {settings.viewer_token}"},
    )
    assert detail.status_code == 200
    body = detail.json()
    assert body["monitoring"] is not None
    assert body["monitoring"]["phase"] == "D2"
    assert body["monitoring"]["health"]["state"] in {
        "unknown",
        "healthy",
        "degraded",
        "unhealthy",
    }
    assert "24h" in body["monitoring"]["availability"]["windows"]
    assert isinstance(body["availability"], str)

    monitoring_url = body["monitoring"]["events_endpoint"].removesuffix("/events")
    assert client.get(monitoring_url).status_code == 401
    viewer_headers = {"Authorization": f"Bearer {settings.viewer_token}"}
    summary_response = client.get(monitoring_url, headers=viewer_headers)
    assert summary_response.status_code == 200
    assert summary_response.json()["events_endpoint"] == body["monitoring"]["events_endpoint"]
    assert client.get(monitoring_url.lower(), headers=viewer_headers).status_code == 200

    events = client.get(
        body["monitoring"]["events_endpoint"] + "?page_size=15",
        headers={"Authorization": f"Bearer {settings.viewer_token}"},
    )
    assert events.status_code == 200
    payload = events.json()
    assert payload["node_id"] == node_id
    assert payload["pagination"]["total_count"] >= 1
    assert payload["pagination"]["page_size"] == 15

def test_online_window_setting_drives_status(monkeypatch) -> None:
    _reset_db()
    monkeypatch.setattr(settings, "device_online_window_s", 30.0)
    client = TestClient(create_app())
    created = client.post(
        "/api/v1/nodes",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
        json={"node_type": "output", "hardware_revision": "rev-a"},
    )
    node_id = created.json()["node_id"]
    db = SessionLocal()
    try:
        service.apply_reported(db, node_id, {})
        reported = db.get(ReportedState, node_id)
        assert reported is not None
        reported.last_seen_at = _utcnow() - timedelta(seconds=31)
        db.commit()
    finally:
        db.close()

    devices = client.get(
        "/api/v1/devices/",
        headers={"Authorization": f"Bearer {settings.viewer_token}"},
    )
    device = next(item for item in devices.json()["items"] if item["device_id"] == node_id)
    assert device["status"] == "offline"

def test_device_checkpoint_seeds_from_legacy_hub_checkpoint() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        first_at = _utcnow()
        _add_active_node(db, "OUTLEGACY", last_seen=first_at)
        device_monitor.sample_devices(db, observed_at=first_at)
        db.commit()
        db.execute(
            text(
                "CREATE TABLE hub_monitor_checkpoints "
                "(hub_id VARCHAR(64) PRIMARY KEY, last_check_at VARCHAR(40) NOT NULL)"
            )
        )
        db.execute(
            text(
                "INSERT INTO hub_monitor_checkpoints (hub_id, last_check_at) "
                "VALUES (:hub_id, :last_check_at)"
            ),
            {"hub_id": settings.hub_id, "last_check_at": first_at.isoformat()},
        )
        db.commit()
        init_db()
        assert not inspect(engine).has_table("hub_monitor_checkpoints")
        assert db.scalar(
            select(DeviceMonitorCheckpoint.last_check_at)
        ) == first_at.isoformat()

        resumed_at = first_at + timedelta(seconds=15)
        reported = db.get(ReportedState, "OUTLEGACY")
        assert reported is not None
        reported.last_seen_at = resumed_at
        db.commit()

        device_monitor.run_monitor_cycle(db, observed_at=resumed_at)

        assert db.scalar(
            select(DeviceMonitorCheckpoint.last_check_at)
        ) == resumed_at.isoformat()
        assert db.scalars(
            select(DeviceMonitorSample.overall_availability)
            .where(DeviceMonitorSample.node_id == "OUTLEGACY")
            .order_by(DeviceMonitorSample.observed_at)
        ).all() == ["available"]
        assert db.scalar(select(func.count()).select_from(DeviceMonitorGap)) == 1
    finally:
        db.execute(text("DROP TABLE IF EXISTS hub_monitor_checkpoints"))
        db.commit()
        db.close()

def test_device_worker_cleanup_preserves_retention_and_diagnostic_pruning(
    monkeypatch,
) -> None:
    _reset_db()
    monkeypatch.setattr(settings, "device_monitor_retention_days", 30)
    db = SessionLocal()
    try:
        now = _utcnow()
        old_at = now - timedelta(days=31)
        db.add_all(
            [
                DeviceMonitorSample(
                    sample_id=str(uuid4()),
                    hub_id=settings.hub_id,
                    node_id="OUTPRUNE",
                    observed_at=old_at,
                    overall_availability="available",
                    overall_health="unknown",
                ),
                DeviceMonitorEvent(
                    event_id=str(uuid4()),
                    hub_id=settings.hub_id,
                    node_id="OUTPRUNE",
                    occurred_at=old_at,
                    observed_at=old_at,
                    event_type="monitoring_started",
                    new_state="available",
                ),
                DeviceDiagEvent(
                    event_id=str(uuid4()),
                    hub_id=settings.hub_id,
                    node_id="OUTPRUNE",
                    occurred_at=old_at,
                    observed_at=old_at,
                    first_at=old_at,
                    last_at=old_at,
                    event_type="health_changed",
                ),
            ]
        )
        db.commit()
        device_monitor._cycles_since_cleanup = device_monitor.CLEANUP_EVERY_CYCLES - 1

        device_monitor.run_monitor_cycle(db, observed_at=now)

        assert db.scalar(select(func.count()).select_from(DeviceMonitorSample)) == 1
        assert db.scalar(select(func.count()).select_from(DeviceMonitorEvent)) == 0
        assert db.scalar(select(func.count()).select_from(DeviceDiagEvent)) == 0
    finally:
        db.close()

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
    node = db.get(Node, node_id)
    assert node is not None
    node.lifecycle_state = "deactivated"
    db.commit()

def _enable(db, node_id: str, at: datetime) -> None:
    device_monitor.record_administrative_lifecycle(
        db, node_id=node_id, new_lifecycle="active", at=at, actor="local-admin",
    )
    node = db.get(Node, node_id)
    assert node is not None
    node.lifecycle_state = "active"
    db.commit()

def test_disabled_device_ignores_later_mqtt_and_monitor_cycles() -> None:
    _reset_db()
    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        _disable(db, "OUTAAAAA", start + timedelta(minutes=5))
        before = _counts(db, "OUTAAAAA")
        reported = db.get(ReportedState, "OUTAAAAA")
        assert reported is not None
        seen = reported.last_seen_at
        for hour in range(1, 25):
            service.apply_reported(db, "OUTAAAAA", {"firmware_version": "1.0.0", "uptime_s": hour})
            device_monitor.sample_devices(db, observed_at=start + timedelta(hours=hour))
            db.commit()
        assert reported.last_seen_at == seen
        assert _counts(db, "OUTAAAAA") == before
    finally:
        db.close()

def test_excluded_check_constraint_migration_preserves_rows() -> None:
    _reset_db()
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE device_monitor_samples")
        connection.exec_driver_sql(
            """
            CREATE TABLE device_monitor_samples (
                sample_id VARCHAR(36) NOT NULL PRIMARY KEY,
                hub_id VARCHAR(64) NOT NULL,
                node_id VARCHAR(64) NOT NULL,
                observed_at DATETIME NOT NULL,
                overall_availability VARCHAR(16) NOT NULL,
                overall_health VARCHAR(16) NOT NULL,
                source VARCHAR(32) NOT NULL,
                CHECK (overall_availability IN ('available', 'degraded', 'unavailable', 'unobserved')),
                CHECK (overall_health IN ('healthy', 'degraded', 'unhealthy', 'unknown'))
            )
            """
        )
        connection.exec_driver_sql(
            "INSERT INTO device_monitor_samples VALUES "
            "('kept', 'local-test', 'OUTAAAAA', '2026-06-01T00:00:00+00:00', "
            "'available', 'unknown', 'hub_observed')"
        )
        connection.exec_driver_sql(
            "CREATE TABLE device_monitor_samples_excluded (sample_id VARCHAR(36))"
        )
    from app.db import _migrate_device_monitor_excluded_state

    _migrate_device_monitor_excluded_state()
    _migrate_device_monitor_excluded_state()
    with engine.begin() as connection:
        retained = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM device_monitor_samples WHERE sample_id = 'kept'"
        ).scalar_one()
        assert retained == 1
        indexes = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND tbl_name = 'device_monitor_samples'"
            )
        }
        assert {
            "ix_device_monitor_samples_hub_id",
            "ix_device_monitor_samples_node_id",
            "ix_device_monitor_samples_observed_at",
            "ix_device_monitor_samples_node_observed",
        } <= indexes
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        connection.exec_driver_sql(
            "INSERT INTO device_monitor_samples VALUES "
            "('closed', 'local-test', 'OUTAAAAA', '2026-06-01T01:00:00+00:00', "
            "'excluded', 'unknown', 'hub_observed')"
        )

def test_repeated_lifecycle_requests_do_not_duplicate_boundaries() -> None:
    _reset_db()
    from app.schemas import NodeLifecycleBody

    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        body = NodeLifecycleBody(lifecycle_state="deactivated")
        service.set_node_lifecycle(db, "OUTAAAAA", body, actor="local-admin")
        after_disable = _counts(db, "OUTAAAAA")
        service.set_node_lifecycle(db, "OUTAAAAA", body, actor="local-admin")
        assert _counts(db, "OUTAAAAA") == after_disable
        assert db.get(Node, "OUTAAAAA").lifecycle_state == "deactivated"
        enabled = NodeLifecycleBody(lifecycle_state="active")
        service.set_node_lifecycle(db, "OUTAAAAA", enabled, actor="local-admin")
        after_enable = _counts(db, "OUTAAAAA")
        service.set_node_lifecycle(db, "OUTAAAAA", enabled, actor="local-admin")
        assert _counts(db, "OUTAAAAA") == after_enable
        assert _sample_states(db, "OUTAAAAA")[-1] == "unobserved"
    finally:
        db.close()

def test_failed_lifecycle_commit_keeps_the_previous_boundary() -> None:
    _reset_db()
    from app.schemas import NodeLifecycleBody

    db = SessionLocal()
    try:
        start = datetime(2026, 6, 1, tzinfo=UTC)
        _add_active_node(db, "OUTAAAAA", last_seen=start)
        device_monitor.sample_devices(db, observed_at=start)
        db.commit()
        original = db.commit

        def fail_commit():
            raise RuntimeError("commit failed")

        db.commit = fail_commit
        try:
            service.set_node_lifecycle(
                db, "OUTAAAAA", NodeLifecycleBody(lifecycle_state="deactivated"), actor="local-admin",
            )
        except RuntimeError:
            db.rollback()
        else:
            raise AssertionError("commit failure did not surface")
        db.commit = original
    finally:
        db.close()
    check = SessionLocal()
    try:
        assert check.get(Node, "OUTAAAAA").lifecycle_state == "active"
        assert _sample_states(check, "OUTAAAAA") == ["available"]
    finally:
        check.close()

def test_local_and_regional_lifecycle_routes_keep_authorization() -> None:
    _reset_db()
    client = TestClient(create_app())
    created = client.post(
        "/api/v1/nodes",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
        json={"node_type": "output", "hardware_revision": "rev-a"},
    )
    assert created.status_code == 200, created.text
    node_id = created.json()["node_id"]
    viewer = client.put(
        f"/api/v1/devices/{node_id}/lifecycle",
        headers={
            "Authorization": f"Bearer {settings.viewer_token}",
            "X-Dbmap-Actor": "regional-service:someone-else",
        },
        json={"lifecycle_state": "deactivated"},
    )
    assert viewer.status_code == 403
    admin = client.put(
        f"/api/v1/devices/{node_id}/lifecycle",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
        json={"lifecycle_state": "deactivated"},
    )
    assert admin.status_code == 200, admin.text
    assert admin.json()["lifecycle_state"] == "deactivated"
    forged = client.put(
        f"/api/v1/devices/{node_id}/lifecycle",
        headers={
            "Authorization": f"Bearer {settings.admin_token}",
            "X-Dbmap-Actor": "regional-service:someone-else",
        },
        json={"lifecycle_state": "deactivated"},
    )
    assert forged.status_code == 200, forged.text
    assert forged.json()["lifecycle_state"] == "deactivated"
    db = SessionLocal()
    try:
        assert _sample_states(db, node_id)[-1] == "excluded"
        reasons = list(db.scalars(
            select(DeviceMonitorEvent.reason).where(
                DeviceMonitorEvent.node_id == node_id,
                DeviceMonitorEvent.event_type == "lifecycle_disabled",
            )
        ))
        assert reasons == ["administrative lifecycle deactivated; actor=local-admin"]
    finally:
        db.close()
    settings.regional_token = "regional-test-token"
    try:
        denied = client.put(
            f"/api/v1/devices/{node_id}/installation",
            headers={"Authorization": "Bearer regional-test-token"},
            json={"latitude": 59.0, "longitude": 18.0},
        )
        assert denied.status_code == 200, denied.text
        reactivated = client.put(
            f"/api/v1/devices/{node_id}/lifecycle",
            headers={
                "Authorization": "Bearer regional-test-token",
                "X-Dbmap-Actor": "user-123",
            },
            json={"lifecycle_state": "active"},
        )
        assert reactivated.status_code == 200, reactivated.text
    finally:
        settings.regional_token = ""
    db = SessionLocal()
    try:
        reason = db.scalar(
            select(DeviceMonitorEvent.reason)
            .where(
                DeviceMonitorEvent.node_id == node_id,
                DeviceMonitorEvent.event_type == "lifecycle_enabled",
            )
            .order_by(DeviceMonitorEvent.occurred_at.desc())
        )
        assert reason is not None and "regional-service:user-123" in reason
    finally:
        db.close()
