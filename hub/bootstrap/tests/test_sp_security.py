from time import sleep

from app.config import settings
from app.main import app
from app.sp_security import security
from fastapi.testclient import TestClient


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
    assert security.collector.store.get(credential["id"])["last_success"] is not None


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
