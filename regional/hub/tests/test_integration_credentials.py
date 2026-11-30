import json
from time import monotonic, sleep

from app.sp_security import security, track_outbound


def _wait_owner() -> None:
    end = monotonic() + 2
    while monotonic() < end:
        if security.collector.is_owner:
            return
        sleep(0.02)
    raise AssertionError(security.collector.coverage())
from conftest import _auth, _create_hub, _login


def test_enrollment_authentication_records_the_issued_generation(client):
    admin_token, _user = _login(client, "test-admin", "secure-test-admin-password")
    _hub, credential = _create_hub(client, admin_token)
    listed = client.get("/api/v1/security/credentials", headers=_auth(admin_token))
    assert listed.status_code == 200, listed.text
    issued = [
        row for row in listed.json()["items"] if row["id"] == "regional.inbound.hub-test"
    ]
    assert len(issued) == 1
    assert issued[0]["generation"] == 1
    assert issued[0]["epoch"] == "hub-test-1"
    assert issued[0]["direction"] == "inbound"
    assert credential not in listed.text
    synced = client.get("/api/v1/local-hubs/hub-test/sync", headers=_auth(credential))
    assert synced.status_code == 200, synced.text
    security.collector.stop()
    usage = security.collector.store.get_generation("regional.inbound.hub-test", 1, "hub-test-1")
    assert usage["last_success"] is not None
    assert usage["recent_source_ips"] == []
    assert credential not in json.dumps(usage)


def test_regional_outbound_callback_updates_the_configured_credential(monkeypatch, tmp_path):
    path = tmp_path / "regional.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "domain": "regional",
        "participants": [{"service": "regional", "base_path": "/api/v1/security"}],
        "credentials": [{
            "id": "regional.outbound.se-sth-01",
            "principal_id": "se-sth-01",
            "generation": 1,
            "epoch": "se-sth-01-api-1",
            "secret_env": "SE_STH_01_API_TOKEN",
            "purpose": "peer API client",
            "method": "bearer",
            "direction": "outbound",
            "optional": True,
        }],
        "bootstrap_principals": [],
    }))
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "regional")
    monkeypatch.delenv("SE_STH_01_API_TOKEN", raising=False)
    with security.run():
        absent = security.configured_view(security.configured_credentials()[0])
        assert absent.status == "absent"
    monkeypatch.setenv("SE_STH_01_API_TOKEN", "synthetic-callback")
    with security.run():
        configured = security.configured_view(security.configured_credentials()[0])
        assert configured.status == "configured"
        assert configured.id == "regional.outbound.se-sth-01"
        _wait_owner()
        track_outbound("se-sth-01", "synthetic-callback")
    usage = security.collector.store.get_generation(
        "regional.outbound.se-sth-01", 1, "se-sth-01-api-1",
    )
    assert usage["last_success"] is not None
    assert usage["recent_source_ips"] == []
    assert "synthetic-callback" not in json.dumps(usage)
