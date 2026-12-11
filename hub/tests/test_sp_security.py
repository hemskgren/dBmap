import json
from datetime import datetime
from time import sleep

from app.config import settings
from app.main import app
from app.sp_security import security
from fastapi.testclient import TestClient
from sensor_platform.security.audit import AuditStore
from sensor_platform.security.domain import DomainCollector
from sensor_platform.security.host import SecurityHost


def test_security_requires_administrator_and_records_existing_session(monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "synthetic-administrator")
    monkeypatch.setattr(settings, "viewer_token", "synthetic-viewer")
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer synthetic-administrator"}
        assert client.get("/api/v1/security/overview").status_code == 401
        assert client.get(
            "/api/v1/security/overview", headers={"Authorization": "Bearer synthetic-viewer"}
        ).status_code == 403
        assert client.get("/api/v1/session", headers=headers).status_code == 200
        response = client.get("/api/v1/security/credentials", headers=headers)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert settings.admin_token not in response.text
        credential = next(row for row in response.json()["items"] if row["principal_id"] == "local-admin")
        catalog = client.get("/api/v1/security/policies?page_size=500", headers=headers)
        assert catalog.status_code == 200
        assert all(not row["action"].startswith("map_objects.") for row in catalog.json()["items"])
    assert security.collector.store.get(credential["id"])["last_success"] is not None


def test_authentication_and_authorization_denials_stay_distinct(monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "synthetic-administrator")
    monkeypatch.setattr(settings, "viewer_token", "synthetic-viewer")
    assert isinstance(security, SecurityHost)
    assert isinstance(security.audit, AuditStore)
    assert isinstance(security.collector, DomainCollector)
    assert security.audit.engine.url.database.endswith("bootstrap.db")
    with TestClient(app) as client:
        assert client.get("/api/v1/device/desired-firmware").status_code == 401
        assert client.get(
            "/api/v1/security/overview", headers={"Authorization": "Bearer synthetic-viewer"}
        ).status_code == 403
        assert client.get(
            "/api/v1/security/overview", headers={"X-Forwarded-For": "198.51.100.50"}
        ).status_code == 401
        security.collector.flush_ready()
        admin = {"Authorization": "Bearer synthetic-administrator"}
        assert client.get(
            "/api/v1/security/audit?operation=GET%20/api/v1/nodes/EAR-001", headers=admin,
        ).status_code == 422
        listed = client.get(
            "/api/v1/security/audit?kind=authentication&context=recorded", headers=admin,
        )
        assert listed.status_code == 200
        assert listed.headers["cache-control"] == "no-store"
        device = next(
            row for row in listed.json()["items"] if row["operation"] == "device.desired_firmware.read"
        )
        denied = client.get("/api/v1/security/audit?kind=authorization", headers=admin).json()["items"]
    assert device["reason"] == "credential_missing"
    assert device["principal_id"] is None
    assert device["protocol"] == "https"
    assert device["context"] == "recorded"
    assert device["source_state"] == "unavailable"
    assert denied[0]["principal_id"] == "local-viewer"
    assert denied[0]["reason"] == "not_authorized"
    assert "198.51.100.50" not in {row.get("source") for row in listed.json()["items"]}


def test_configured_credential_reports_establishment_without_a_creation_time(monkeypatch, tmp_path):
    config = {
        "schema_version": 1,
        "domain": "local-01",
        "participants": [{"service": "hub", "base_path": "/api/v1/security"}],
        "credentials": [{
            "id": "local.admin",
            "principal_id": "local-admin",
            "generation": 1,
            "epoch": "local-admin-1",
            "secret_env": "DBMAP_ADMIN_TOKEN",
            "purpose": "administration",
            "method": "bearer",
            "direction": "inbound",
        }],
    }
    path = tmp_path / "sp-security.json"
    path.write_text(json.dumps(config))
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "synthetic-administrator")
    monkeypatch.setattr(settings, "admin_token", "synthetic-administrator")
    with TestClient(app) as client:
        listed = client.get(
            "/api/v1/security/credentials",
            headers={"Authorization": "Bearer synthetic-administrator"},
        )
        assert listed.status_code == 200
        credential = next(row for row in listed.json()["items"] if row["id"] == "local.admin")
        detail = client.get("/api/v1/security/credentials/local.admin", headers={
            "Authorization": "Bearer synthetic-administrator",
        })
    assert credential["binding_state"] == "initialized"
    assert credential["established_at"] is not None
    assert credential["created_at"] is None
    assert credential["rotated_at"] is None
    assert detail.status_code == 200
    assert datetime.fromisoformat(detail.json()["established_at"]) == datetime.fromisoformat(
        credential["established_at"]
    )
    assert detail.json()["created_at"] is None


def test_local_outbound_bridge_records_use_without_source_ip(monkeypatch, tmp_path):
    from sensor_platform.security.outbound import submit_outbound

    token = "synthetic-regional-peer"
    path = str(tmp_path / "peer.sock")
    monkeypatch.setattr(settings, "admin_token", "synthetic-administrator")
    monkeypatch.setattr(settings, "regional_hub_token", token)
    monkeypatch.setenv("SP_SECURITY_OUTBOUND_SOCKET", path)
    with TestClient(app) as client:
        assert submit_outbound(path, token)
        headers = {"Authorization": "Bearer synthetic-administrator"}
        response = client.get("/api/v1/security/credentials", headers=headers)
        assert response.status_code == 200
        rows = response.json()["items"]
        outbound = next(record for record in rows if record["direction"] == "outbound")
        assert outbound["tracking"] == "available"
        # The bridge consumes the datagram on its listener thread.
        for _ in range(100):
            if security.collector.queue.qsize() >= 2:
                break
            sleep(0.01)
    use = security.collector.store.get(outbound["id"])
    assert use["last_success"] is not None
    assert use["recent_source_ips"] == []
