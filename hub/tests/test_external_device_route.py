from pathlib import Path

from app.config import settings

settings.database_url = "sqlite:///" + str(Path("/tmp/dbmap-bootstrap-test.db"))
settings.admin_token = "test-admin"
settings.viewer_token = "test-viewer"
settings.mqtt_enabled = False

from app.main import create_app
from fastapi.testclient import TestClient


def _client() -> TestClient:
    return TestClient(create_app())


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_node(client: TestClient) -> tuple[str, str]:
    created = client.post(
        "/api/v1/nodes",
        json={"node_type": "output"},
        headers=_headers(settings.admin_token),
    )
    assert created.status_code == 200, created.text
    body = created.json()
    return body["node_id"], body["bootstrap_token"]


def test_status_integration_and_external_provision_share_one_route(monkeypatch):
    monkeypatch.setattr(settings, "public_hub_url", "https://dbmap.ddns.net:8443")
    monkeypatch.setattr(settings, "public_mqtt_host", "dbmap.ddns.net")
    monkeypatch.setattr(settings, "public_mqtt_port", 8884)
    monkeypatch.setattr(settings, "public_mqtt_use_tls", True)
    monkeypatch.setattr(settings, "local_mqtt_host", "lan.example")
    monkeypatch.setattr(settings, "local_mqtt_port", 8883)
    monkeypatch.setattr(settings, "regional_token", "fixture-regional-token")
    client = _client()
    admin = _headers(settings.admin_token)
    regional = _headers("fixture-regional-token")

    status = client.get("/api/v1/hub/status", headers=admin)
    assert status.status_code == 200, status.text
    addresses = status.json()["addresses"]
    assert addresses["local_mqtt"] == {"host": "lan.example", "port": 8883, "use_tls": True}
    assert addresses["external_hub_url"] == "https://dbmap.ddns.net:8443"
    assert addresses["external_mqtt"] == {
        "host": "dbmap.ddns.net",
        "port": 8884,
        "use_tls": True,
    }
    integration = client.get("/api/v1/regional/integration", headers=regional)
    assert integration.status_code == 200, integration.text
    assert integration.json()["principal"] == "regional-service"
    assert integration.json()["external_device_route"] == {
        "https_url": "https://dbmap.ddns.net:8443",
        "mqtt_host": "dbmap.ddns.net",
        "mqtt_port": 8884,
        "mqtt_use_tls": True,
    }
    assert client.get("/api/v1/hub/status", headers=regional).status_code == 403
    assert "lan.example" not in integration.text
    assert "bootstrap" not in integration.text

    _node_id, token = _create_node(client)
    external = client.post("/api/v1/provision", json={
        "bootstrap_token": token,
        "mqtt_profile": "external",
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "0.1.0",
    })
    assert external.status_code == 200, external.text
    assert external.json()["mqtt"]["host"] == "dbmap.ddns.net"
    assert external.json()["mqtt"]["port"] == 8884
    assert external.json()["mqtt"]["use_tls"] is True

    _node_id, local_token = _create_node(client)
    local = client.post("/api/v1/provision", json={
        "bootstrap_token": local_token,
        "mqtt_profile": "local",
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "0.1.0",
    })
    assert local.status_code == 200, local.text
    assert local.json()["mqtt"]["host"] == "lan.example"
    assert local.json()["mqtt"]["port"] == 8883
    assert local.json()["mqtt"]["use_tls"] is True


def test_invalid_external_route_is_not_replaced_with_the_lan_route(monkeypatch):
    monkeypatch.setattr(settings, "public_hub_url", "https://dbmap.ddns.net:8443")
    monkeypatch.setattr(settings, "public_mqtt_host", "hub.local")
    monkeypatch.setattr(settings, "public_mqtt_port", 8883)
    monkeypatch.setattr(settings, "public_mqtt_use_tls", True)
    monkeypatch.setattr(settings, "local_mqtt_host", "lan.example")
    monkeypatch.setattr(settings, "regional_token", "fixture-regional-token")
    client = _client()
    regional = _headers("fixture-regional-token")
    admin = _headers(settings.admin_token)
    integration = client.get("/api/v1/regional/integration", headers=regional).json()
    status = client.get("/api/v1/hub/status", headers=admin).json()["addresses"]
    assert integration["external_device_route"] is None
    assert status["external_hub_url"] is None
    assert status["external_mqtt"] is None
    assert status["local_mqtt"]["host"] == "lan.example"

    _node_id, token = _create_node(client)
    rejected = client.post("/api/v1/provision", json={
        "bootstrap_token": token,
        "mqtt_profile": "external",
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "0.1.0",
    })
    assert rejected.status_code == 400
    retained = client.post("/api/v1/provision", json={
        "bootstrap_token": token,
        "mqtt_profile": "local",
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "0.1.0",
    })
    assert retained.status_code == 200, retained.text
    assert retained.json()["mqtt"]["host"] == "lan.example"


def test_profile_local_and_omitted_profile_keep_their_existing_routes(monkeypatch):
    monkeypatch.setattr(settings, "public_hub_url", "")
    monkeypatch.setattr(settings, "public_mqtt_host", "hub.local")
    monkeypatch.setattr(settings, "public_mqtt_port", 8883)
    monkeypatch.setattr(settings, "public_mqtt_use_tls", True)
    monkeypatch.setattr(settings, "local_mqtt_host", "lan.example")
    monkeypatch.setattr(settings, "local_mqtt_port", 8883)
    client = _client()
    integration = client.get(
        "/api/v1/regional/integration",
        headers=_headers(settings.regional_token or "unused"),
    )
    if settings.regional_token:
        assert integration.json()["external_device_route"] is None

    _node_id, token = _create_node(client)
    omitted = client.post("/api/v1/provision", json={
        "bootstrap_token": token,
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "0.1.0",
    })
    assert omitted.status_code == 200, omitted.text
    assert omitted.json()["mqtt"]["host"] == "hub.local"
    assert omitted.json()["mqtt"]["port"] == 8883
    assert omitted.json()["mqtt"]["use_tls"] is True
