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
    monkeypatch.setattr(settings, "public_api_url", "https://hub.my-public-name.com:8443")
    monkeypatch.setattr(settings, "public_mqtt_host", "mqtt.my-public-name.com")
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
    assert addresses["external_hub_url"] == "https://hub.my-public-name.com:8443"
    assert addresses["external_mqtt"] == {
        "host": "mqtt.my-public-name.com",
        "port": 8884,
        "use_tls": True,
    }
    integration = client.get("/api/v1/regional/integration", headers=regional)
    assert integration.status_code == 200, integration.text
    assert integration.json()["principal"] == "regional-service"
    assert integration.json()["external_device_route"] == {
        "https_url": "https://hub.my-public-name.com:8443",
        "mqtt_host": "mqtt.my-public-name.com",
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
    assert external.json()["mqtt"]["host"] == "mqtt.my-public-name.com"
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
    monkeypatch.setattr(settings, "public_api_url", "https://hub.my-public-name.com:8443")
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
    monkeypatch.setattr(settings, "public_api_url", "")
    monkeypatch.setattr(settings, "public_mqtt_host", "")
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
    assert omitted.json()["mqtt"]["host"] == "lan.example"
    assert omitted.json()["mqtt"]["port"] == 8883
    assert omitted.json()["mqtt"]["use_tls"] is True

    monkeypatch.setattr(settings, "public_mqtt_host", "mqtt.my-public-name.com")
    monkeypatch.setattr(settings, "public_api_url", "https://hub.my-public-name.com:8443")
    explicit = client.post("/api/v1/provision", json={
        "bootstrap_token": _create_node(client)[1],
        "hardware_revision": "OUTPUT-DEV-V1",
        "firmware_version": "0.1.0",
    })
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["mqtt"]["host"] == "mqtt.my-public-name.com"


def test_installation_profiles_keep_independent_https_and_mqtt_endpoints(monkeypatch):
    client = _client()
    cases = (
        {
            "https_port": 8443,
            "public_base_path": "",
            "local_mqtt_host": "192.0.2.10",
            "local_mqtt_port": 8883,
            "public_api_url": "https://hub.my-public-name.com:8443",
            "public_mqtt_host": "mqtt.my-public-name.com",
            "public_mqtt_port": 8883,
            "local_url": "https://192.0.2.10:8443",
            "external_url": "https://hub.my-public-name.com:8443",
        },
        {
            "https_port": 8444,
            "public_base_path": "",
            "local_mqtt_host": "192.0.2.20",
            "local_mqtt_port": 8884,
            "public_api_url": "https://hub.my-public-name.com:8444",
            "public_mqtt_host": "mqtt.my-public-name.com",
            "public_mqtt_port": 8884,
            "local_url": "https://192.0.2.20:8444",
            "external_url": "https://hub.my-public-name.com:8444",
        },
    )
    for case in cases:
        for key in (
            "https_port",
            "public_base_path",
            "local_mqtt_host",
            "local_mqtt_port",
            "public_api_url",
            "public_mqtt_host",
            "public_mqtt_port",
        ):
            monkeypatch.setattr(settings, key, case[key])
        monkeypatch.setattr(settings, "public_mqtt_use_tls", True)
        addresses = client.get(
            "/api/v1/hub/status",
            headers=_headers(settings.admin_token),
        ).json()["addresses"]
        assert addresses["local_hub_url"] == case["local_url"]
        assert addresses["local_mqtt"] == {
            "host": case["local_mqtt_host"],
            "port": case["local_mqtt_port"],
            "use_tls": True,
        }
        assert addresses["external_hub_url"] == case["external_url"]
        assert addresses["external_mqtt"] == {
            "host": case["public_mqtt_host"],
            "port": case["public_mqtt_port"],
            "use_tls": True,
        }


def test_public_route_preserves_url_path_and_rejects_local_names(monkeypatch):
    monkeypatch.setattr(settings, "public_api_url", "https://hub.my-public-name.com:8443/dbmap")
    monkeypatch.setattr(settings, "public_mqtt_host", "mqtt.my-public-name.com")
    monkeypatch.setattr(settings, "public_mqtt_port", 8883)
    monkeypatch.setattr(settings, "public_mqtt_use_tls", True)
    monkeypatch.setattr(settings, "https_port", 8443)
    monkeypatch.setattr(settings, "public_base_path", "/edge")
    monkeypatch.setattr(settings, "local_mqtt_host", "192.0.2.10")
    client = _client()
    addresses = client.get(
        "/api/v1/hub/status",
        headers=_headers(settings.admin_token),
    ).json()["addresses"]
    assert addresses["external_hub_url"] == "https://hub.my-public-name.com:8443/dbmap"
    assert addresses["local_hub_url"] == "https://192.0.2.10:8443/edge"

    monkeypatch.setattr(settings, "public_mqtt_host", "hub-b.local")
    hidden = client.get(
        "/api/v1/hub/status",
        headers=_headers(settings.admin_token),
    ).json()["addresses"]
    assert hidden["external_hub_url"] is None
    assert hidden["external_mqtt"] is None
    assert hidden["local_hub_url"] == "https://192.0.2.10:8443/edge"
