import sqlite3
from pathlib import Path

import pytest
from app.config import Settings
from app.db import assert_no_legacy_analysis_data
from app.main import create_app
from app.policy import PolicyUnavailable
from fastapi.testclient import TestClient
from sensor_platform.security.host import SecurityHost
from sqlalchemy import create_engine, text


def test_default_database_is_observations_db() -> None:
    assert Settings.model_fields["database_url"].default == "sqlite:////data/observations.db"


def test_empty_legacy_file_is_left_in_place(tmp_path: Path) -> None:
    current = tmp_path / "observations.db"
    legacy = tmp_path / "analysis.db"
    current.write_bytes(b"")
    connection = sqlite3.connect(legacy)
    connection.execute(
        "CREATE TABLE map_objects (id TEXT PRIMARY KEY)"
    )
    connection.commit()
    connection.close()
    assert_no_legacy_analysis_data(f"sqlite:///{current}")
    assert legacy.is_file()
    assert current.read_bytes() == b""


def test_legacy_rows_stop_startup_without_deletion(tmp_path: Path) -> None:
    current = tmp_path / "observations.db"
    legacy = tmp_path / "analysis.db"
    connection = sqlite3.connect(legacy)
    connection.execute("CREATE TABLE map_objects (id TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO map_objects (id) VALUES ('kept')")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="does not import analysis.db"):
        assert_no_legacy_analysis_data(f"sqlite:///{current}")
    assert legacy.is_file()
    left = sqlite3.connect(f"{legacy.resolve().as_uri()}?mode=ro", uri=True)
    try:
        assert left.execute("SELECT id FROM map_objects").fetchone()[0] == "kept"
    finally:
        left.close()


def test_security_is_a_separate_observations_participant(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.sp_security.policy_revision",
        lambda: {
            "policy_description_status": "active revision unavailable",
            "active_policy_revision": None,
            "described_policy_revision": None,
        },
    )
    admin_headers = {"Authorization": "Bearer test-admin-token-analysis-0001"}
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/security/observations/overview").status_code == 401
        assert client.get("/api/v1/security/overview").status_code == 404
        assert (
            client.get(
                "/api/v1/security/observations/overview",
                headers={"Authorization": "Bearer test-viewer-token-analysis-0001"},
            ).status_code
            == 403
        )
        admin = client.get("/api/v1/security/observations/overview", headers=admin_headers)
        assert admin.status_code == 200
        assert admin.headers["cache-control"] == "no-store"
        body = admin.json()
        assert body["service_id"] == "observations"
        assert body["domain"] == "test-observations"
        assert body["correlation"] == "unverified"
        assert body["participants"] == [
            {
                "service": "observations",
                "base_path": "/api/v1/security/observations",
            }
        ]
        assert "test-admin-token-analysis-0001" not in admin.text
        policies = "/api/v1/security/observations/policies"
        assert client.get(policies, headers={
            "Authorization": "Bearer test-viewer-token-analysis-0001",
        }).status_code == 403
        catalog = client.get(policies, headers=admin_headers)
        assert catalog.status_code == 200
        assert {
            row["id"] for row in catalog.json()["items"] if row["action"].startswith("map_objects.")
        } == {
            "admin/map_objects.read", "admin/map_objects.write", "admin/map_objects.delete",
            "viewer/map_objects.read",
        }
        listed = client.get(
            "/api/v1/security/observations/credentials", headers=admin_headers
        )
        assert listed.status_code == 200
        credential = next(
            row for row in listed.json()["items"] if row["principal_id"] == "local-admin"
        )
        assert credential["id"] == "observations.admin"
        from app.sp_security import security

        security.collector.flush_ready()
        usage = security.collector.store.get_generation(
            credential["id"], credential["generation"], credential["epoch"]
        )
        assert usage["last_success"] is not None

    other = create_engine("sqlite:////tmp/dbmap-observations-other.db")
    other_host = SecurityHost(other)
    with other_host.run():
        count = other.connect().execute(
            text("SELECT COUNT(*) FROM sp_security_usage")
        ).scalar_one()
    assert count == 0

    from app.db import engine

    with engine.connect() as connection:
        present = {
            row[0] for row in connection.execute(text("SELECT name FROM sqlite_master"))
        }
    assert "map_objects" in present
    assert "events" in present
    assert "event_members" in present
    assert "sp_security_usage" in present
    assert "sp_security_audit" in present
    assert "sp_security_key" in present
    assert "sp_security_mqtt_rotation" not in present


def test_policy_failure_stays_closed(monkeypatch) -> None:
    def unavailable(_input):
        raise PolicyUnavailable("authorization policy service is unavailable")

    monkeypatch.setattr("app.policy.evaluate", unavailable)
    with TestClient(create_app()) as client:
        response = client.get(
            "/api/v1/map-objects",
            headers={"Authorization": "Bearer test-admin-token-analysis-0001"},
        )
    assert response.status_code == 503


def test_observations_does_not_import_mqtt() -> None:
    import sys

    assert "paho" not in sys.modules
    assert "paho.mqtt" not in sys.modules
    assert "sensor_platform.security.mqtt" not in sys.modules
