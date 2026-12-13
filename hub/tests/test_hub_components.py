from pathlib import Path

import pytest
from app.config import Settings, settings
from pydantic import ValidationError

settings.database_url = "sqlite:///" + str(Path("/tmp/dbmap-bootstrap-test.db"))
settings.admin_token = "test-admin"
settings.viewer_token = "test-viewer"
settings.mqtt_enabled = False

from app.main import create_app
from fastapi.testclient import TestClient

HUB_APP = Path(__file__).resolve().parents[1] / "app"
APPLICATION_COMPONENTS = {"hub-api", "database", "opa", "mosquitto"}
INFRASTRUCTURE_COMPONENTS = {"nginx", "web", "firmware-builder"}


def test_hub_status_lists_application_components_only() -> None:
    client = TestClient(create_app())
    response = client.get(
        "/api/v1/hub/status",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )

    assert response.status_code == 200, response.text
    components = response.json()["components"]
    assert {item["id"] for item in components} == APPLICATION_COMPONENTS
    assert INFRASTRUCTURE_COMPONENTS.isdisjoint(item["id"] for item in components)


def test_hub_does_not_expose_infrastructure_component_details() -> None:
    client = TestClient(create_app())
    for component in sorted(INFRASTRUCTURE_COMPONENTS):
        response = client.get(
            f"/api/v1/hub/components/{component}/details",
            headers={"Authorization": f"Bearer {settings.admin_token}"},
        )
        assert response.status_code == 404, component

    database = client.get(
        "/api/v1/hub/components/database/details",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    assert database.status_code == 200
    assert database.json()["status"] == "online"
    assert database.json()["engine"] == "sqlite"


def test_hub_source_does_not_own_infrastructure_probes() -> None:
    forbidden = (
        "edge_status",
        "nginx_probe",
        "web_probe",
        "firmware_probe",
        "firmware-builder",
    )
    for path in HUB_APP.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for term in forbidden:
            assert term not in text, f"{path.name} contains {term}"


def test_public_api_names_match_without_rewriting_the_url(monkeypatch) -> None:
    monkeypatch.delenv("DBMAP_PUBLIC_API_URL", raising=False)
    monkeypatch.delenv("DBMAP_PUBLIC_API_HOST", raising=False)
    accepted = Settings(
        public_api_host="hub.my-public-name.com.",
        public_api_url="https://HUB.MY-PUBLIC-NAME.COM:8443/dbmap",
    )
    assert accepted.public_api_url == "https://HUB.MY-PUBLIC-NAME.COM:8443/dbmap"
    assert accepted.public_api_host == "hub.my-public-name.com"
    with pytest.raises(ValidationError):
        Settings(
            public_api_host="other.example",
            public_api_url="https://hub.my-public-name.com:8443",
        )
    with pytest.raises(ValidationError):
        Settings(public_api_url="https://hub-b.local:8444")
    with pytest.raises(ValidationError):
        Settings(public_api_host="Hub.Local.")
    with pytest.raises(ValidationError):
        Settings(public_mqtt_host="hub.local")
    lan_only = Settings(public_mqtt_host="", public_api_url="", public_api_host="")
    assert lan_only.public_mqtt_host == ""
    assert lan_only.https_port == 8443
    assert lan_only.public_mqtt_port == 8883


def test_hub_status_leaves_observation_counts_to_observations() -> None:
    response = TestClient(create_app()).get(
        "/api/v1/hub/status",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    assert response.status_code == 200, response.text
    summary = response.json()["summary"]
    assert summary["observation_count"] is None
    assert summary["latest_observation_at"] is None
    assert "observation_limit" not in summary


def test_hub_mqtt_connection_failures_endpoint_is_retired() -> None:
    client = TestClient(create_app())
    response = client.get(
        "/api/v1/hub/components/mosquitto/connection-failures",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )

    assert response.status_code == 404


def test_hub_component_logs_endpoint_is_retired() -> None:
    client = TestClient(create_app())
    admin = client.get(
        "/api/v1/hub/components/web/logs",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    viewer = client.get(
        "/api/v1/hub/components/web/logs",
        headers={"Authorization": f"Bearer {settings.viewer_token}"},
    )
    missing = client.get(
        "/api/v1/hub/components/database/logs",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    operations = client.get(
        "/api/v1/hub/components/operations/logs",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )

    assert admin.status_code == 404
    assert viewer.status_code == 404
    assert missing.status_code == 404
    assert operations.status_code == 404
