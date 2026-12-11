import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app import mqtt_listener, observation_stats
from app.models import (
    Base,
    DeviceObservationBucket,
    InstallationMetadata,
    Node,
    Observation,
)
from app.schemas import InstallationMetadataBody
from app.service import node_view, set_installation
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)
NODE = "EAR-OBS-STATS"


def _engine(path):
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        if db.get(Node, NODE) is None:
            db.add(Node(node_id=NODE, node_type="ear"))
            db.commit()
    return engine


def _report(boot, seq, uptime, *, created=0, published=0, dropped=0):
    return {
        "node_id": NODE,
        "uptime_s": uptime,
        "diag": {
            "ear_p8": 1, "ear_p8_boot": boot, "ear_p8_seq": seq,
            "om_promote_commit_bound": created, "obs_start_publish_accepted": published,
            "obs_start_pre_mqtt_fail": dropped,
        },
    }


def test_device_snapshot_deltas_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "counts.db"
    engine = _engine(path)
    with Session(engine) as db:
        observation_stats.record_device(db, NODE, {"diag": {"ear_p8": 1}}, NOW)
        assert observation_stats.device_view(db, NODE, now=NOW)["device_reported"] is None

    first = _report(7, 10, 100, created=3, published=4, dropped=1)
    with Session(engine) as db:
        observation_stats.record_device(db, NODE, first, datetime.now(UTC) - timedelta(seconds=100))
        db.commit()
    engine.dispose()

    engine = _engine(path)
    monkeypatch.setattr(mqtt_listener, "SessionLocal", sessionmaker(bind=engine))
    # Health and keepalive carry the same snapshot. The next sequence also
    # includes counter increments from a period without delivered reports.
    newer = _report(7, 12, 200, created=9, published=5, dropped=8)
    for channel, payload in (("health", first), ("keepalive", newer), ("health", newer), ("health", first)):
        mqtt_listener._on_message(None, None, SimpleNamespace(
            topic=f"esp-ear/local/{NODE.lower()}/{channel}", retain=False, payload=json.dumps(payload).encode(),
        ))
    with Session(engine) as db:
        current = datetime.now(UTC)
        lookup = observation_stats.device_view(db, NODE, now=current)
        assert lookup["device_reported"] == {
            "created": 9, "published": 5, "publish_failures": 8, "saturated": False,
        }
        assert lookup["hub_measured"] is None
        observation_stats.record_device(db, NODE, _report(8, 1, 1, created=2), current + timedelta(seconds=2))
        db.commit()
        observation_stats.record_device(db, NODE, _report(7, 13, 201, created=99), current + timedelta(seconds=3))
        db.commit()
        observation_stats.record_device(db, NODE, _report(8, 2, 4, created=1), current + timedelta(seconds=5))
        db.commit()
        assert observation_stats.device_view(db, NODE)["device_reported"]["created"] == 12


def test_active_owner_detail_exposes_device_counters_without_hub_history(tmp_path, monkeypatch):
    from app.config import settings

    engine = _engine(tmp_path / "active-owner.db")
    monkeypatch.setattr(settings, "observations_owns_reports", True)
    with Session(engine) as db:
        observation_stats.record_hub(db, NODE, "accepted", NOW - timedelta(days=1))
        observation_stats.record_device(
            db, NODE, _report(7, 1, 10, created=3, published=4), NOW
        )
        db.commit()
        view = node_view(db, db.get(Node, NODE), include_monitoring=True)
        statistics = view.observation_statistics

    assert statistics["device_reported"] == {
        "created": 3, "published": 4, "publish_failures": 0, "saturated": False,
    }
    assert statistics["server_measured_source"] == "observations"
    assert "server_measured" not in statistics
    assert statistics["started_at"] == NOW.isoformat()
    assert statistics["updated_at"] == NOW.isoformat()
    assert all("hub_measured" not in window for window in statistics["aggregations"])
    assert all("server_measured" not in window for window in statistics["aggregations"])
    assert all(
        "hub_measured" not in bucket
        for window in statistics["aggregations"]
        for bucket in window["buckets"]
    )


def test_hub_owned_detail_uses_server_measured_contract(tmp_path, monkeypatch):
    from app.config import settings

    engine = _engine(tmp_path / "hub-owner.db")
    monkeypatch.setattr(settings, "observations_owns_reports", False)
    with Session(engine) as db:
        observation_stats.record_hub(db, NODE, "accepted", NOW)
        observation_stats.record_device(
            db, NODE, _report(7, 1, 10, created=3, published=4), NOW
        )
        db.commit()
        statistics = node_view(
            db, db.get(Node, NODE), include_monitoring=True
        ).observation_statistics

    assert statistics["server_measured_source"] == "hub"
    assert statistics["server_measured"] == {
        "received": 1, "accepted": 1, "rejected": 0, "duplicates": 0,
    }
    assert "hub_measured" not in statistics
    assert all(
        "server_measured" in bucket and "hub_measured" not in bucket
        for window in statistics["aggregations"]
        for bucket in window["buckets"]
    )


def test_wraparound_and_fixed_bucket_budget(tmp_path):
    engine = _engine(tmp_path / "counters.db")
    with Session(engine) as db:
        observation_stats.record_device(db, NODE, _report(7, 2**32 - 1, 40, created=2**32 - 2), NOW)
        db.commit()
        observation_stats.record_device(db, NODE, _report(7, 0, 41, created=2), NOW + timedelta(seconds=1))
        db.commit()
        assert observation_stats.device_view(db, NODE)["device_reported"]["created"] == 2**32 + 2
        for hour in range(24 * 32):
            observation_stats.record_hub(db, NODE, "rejected", NOW + timedelta(hours=hour))
        db.commit()
        assert db.scalar(select(func.count()).select_from(DeviceObservationBucket)) == 78
        result = observation_stats.device_view(db, NODE, now=NOW + timedelta(days=32, hours=-1))
        assert result["hub_measured"]["received"] == 768
        assert [len(item["buckets"]) for item in result["aggregations"]] == [48, 30]


def test_mqtt_counts_survive_observation_deletion(tmp_path, monkeypatch):
    from test_service import valid_observation_payload

    engine = _engine(tmp_path / "mqtt.db")
    monkeypatch.setattr(mqtt_listener, "SessionLocal", sessionmaker(bind=engine))
    payload = valid_observation_payload()
    payload["identity"]["node_id"] = NODE
    payload["identity"]["observation_id"] = str(uuid4())
    message = json.dumps(payload).encode()
    for raw, retained in ((message, False), (message, False), (b"bad json", False), (message, True)):
        mqtt_listener._on_message(None, None, SimpleNamespace(
            topic=f"esp-ear/local/{NODE.lower()}/observation", retain=retained, payload=raw,
        ))
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Observation)) == 1
        db.execute(delete(Observation))
        db.commit()
        result = observation_stats.device_view(db, NODE)
        assert result["hub_measured"] == {"received": 4, "accepted": 1, "rejected": 2, "duplicates": 1}
        assert result["device_reported"] is None


def test_installation_timestamps_preserve_unknown_legacy_first_completion(tmp_path, monkeypatch):
    engine = _engine(tmp_path / "installation.db")
    with Session(engine) as db:
        body = InstallationMetadataBody(latitude=59.3, longitude=18)
        first = set_installation(db, NODE, body)
        assert first.created_at
        assert first.first_installation_completed_at == first.installation_updated_at
        second = set_installation(db, NODE, InstallationMetadataBody(latitude=60, longitude=18))
        assert second.first_installation_completed_at == first.first_installation_completed_at
        assert second.installation_updated_at >= first.installation_updated_at
        old_update = second.installation_updated_at

    from app import db as db_module

    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE installation_metadata DROP COLUMN first_completed_at")
    monkeypatch.setattr(db_module, "engine", engine)
    db_module.init_db()
    db_module.init_db()
    with Session(engine) as db:
        assert db.get(InstallationMetadata, NODE).first_completed_at is None
        assert node_view(db, db.get(Node, NODE)).installation_updated_at == old_update
        assert set_installation(db, NODE, body).first_installation_completed_at is None


def test_device_deactivation_retains_report_rows_and_lifetime_statistics(tmp_path, monkeypatch):
    from test_service import valid_observation_payload

    engine = _engine(tmp_path / "deactivation.db")
    monkeypatch.setattr(mqtt_listener, "SessionLocal", sessionmaker(bind=engine))
    payload = valid_observation_payload()
    payload["identity"]["node_id"] = NODE
    raw = json.dumps(payload).encode()
    mqtt_listener._ingest_observation(NODE, raw)
    with Session(engine) as db:
        node = db.get(Node, NODE)
        node.lifecycle_state = "deactivated"
        db.commit()
    mqtt_listener._ingest_observation(NODE, raw)
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Observation)) == 1
        assert observation_stats.device_view(db, NODE)["hub_measured"] == {
            "received": 2, "accepted": 1, "rejected": 1, "duplicates": 0,
        }
