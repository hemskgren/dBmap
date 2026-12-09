"""Observations joins the existing Operations inventory only when configured."""

from app import api as api_module
from app.config import settings
from app.db import init_db
from app.main import create_app
from fastapi.testclient import TestClient


def _status_components(*ids: str) -> dict:
    return {
        "health": {
            "components": [
                {"id": component_id, "state": "ok"} for component_id in ids
            ]
        }
    }


def test_disabled_observations_is_absent_from_inventory(monkeypatch) -> None:
    monkeypatch.setattr(settings, "observations_probe_enabled", False)
    monkeypatch.setattr(
        api_module.core_monitor,
        "build_status",
        lambda _db: _status_components("api", "database", "nginx_local"),
    )
    monkeypatch.setattr(api_module, "_database_healthy", lambda _db: (True, None))
    monkeypatch.setattr(api_module, "_self_worker_healthy", lambda: (True, []))

    services = {item["id"]: item for item in api_module._service_inventory(None)}

    assert "observations" not in services
    assert services["hub-api"]["name"] == "Hub API"
    assert services["hub-api"]["logs"] is True
    assert services["hub-api"]["database"]["name"] == "Hub database"


def test_enabled_observations_uses_sampled_health(monkeypatch) -> None:
    monkeypatch.setattr(settings, "observations_probe_enabled", True)
    monkeypatch.setattr(
        api_module.core_monitor,
        "build_status",
        lambda _db: _status_components(
            "api",
            "database",
            "nginx_local",
            "observations",
            "observations_database",
        ),
    )
    monkeypatch.setattr(api_module, "_database_healthy", lambda _db: (True, None))
    monkeypatch.setattr(api_module, "_self_worker_healthy", lambda: (True, []))

    services = {item["id"]: item for item in api_module._service_inventory(None)}

    assert services["observations"]["name"] == "Observations API"
    assert services["observations"]["state"] == "ok"
    assert services["observations"]["logs"] is True
    assert services["observations"]["database"] == {
        "name": "Observations database",
        "state": "ok",
    }


def test_observations_details_and_logs_follow_existing_authorization(monkeypatch) -> None:
    monkeypatch.setattr(settings, "observations_probe_enabled", True)
    monkeypatch.setattr(settings, "admin_token", "a" * 32)
    monkeypatch.setattr(settings, "viewer_token", "v" * 32)
    monkeypatch.setattr(api_module.probes, "probe_observations", lambda: ("offline", "HTTP 503"))
    monkeypatch.setattr(
        api_module.probes,
        "observations_database_details",
        lambda: (
            {
                "service": "Observations database",
                "status": "online",
                "path_owned": "observations.db",
                "engine": "sqlite",
            },
            None,
        ),
    )
    monkeypatch.setattr(
        api_module.probes,
        "probe_runtime",
        lambda service: ({"compose_service": service, "restart_count": 0}, None),
    )
    monkeypatch.setattr(
        api_module.probes,
        "fetch_service_logs",
        lambda service: (
            {"service": service, "lines": ["observations ready"], "line_limit": 30},
            None,
        ),
    )

    def evaluate(decision):
        return decision["subject"]["role"] == "viewer" and decision["action"] in {
            "operations.details.read",
            "operations.logs.read",
        }

    monkeypatch.setattr(api_module, "evaluate", evaluate)
    init_db()
    headers = {"Authorization": "Bearer " + "v" * 32}
    with TestClient(create_app()) as client:
        details = client.get(
            "/api/v1/operations/services/observations/details",
            headers=headers,
        )
        logs = client.get(
            "/api/v1/operations/services/observations/logs",
            headers=headers,
        )
        denied = client.get(
            "/api/v1/operations/services/observations/details",
            headers={"Authorization": "Bearer " + "a" * 32},
        )
        anonymous = client.get("/api/v1/operations/services/observations/logs")

    assert details.status_code == 200
    body = details.json()
    assert body["service"] == "Observations API"
    assert body["status"] == "offline"
    assert body["measurement"] == "internal_service_health"
    assert body["via_nginx"] is False
    assert body["external_vantage"] is False
    assert body["database_source"] == "observations"
    assert body["database"]["status"] == "online"
    assert body["database"]["path_owned"] == "observations.db"
    assert body["health_check"].endswith("/health")
    assert "nginx" not in body["health_check"]
    assert logs.status_code == 200
    assert logs.json()["source"] == "Operations Docker runtime"
    assert logs.json()["lines"] == ["observations ready"]
    assert denied.status_code == 403
    assert anonymous.status_code == 401


def test_disabled_observations_details_and_logs_are_not_offered(monkeypatch) -> None:
    monkeypatch.setattr(settings, "observations_probe_enabled", False)
    monkeypatch.setattr(settings, "viewer_token", "v" * 32)
    monkeypatch.setattr(api_module, "evaluate", lambda _decision: True)
    init_db()
    headers = {"Authorization": "Bearer " + "v" * 32}
    with TestClient(create_app()) as client:
        details = client.get(
            "/api/v1/operations/services/observations/details",
            headers=headers,
        )
        logs = client.get(
            "/api/v1/operations/services/observations/logs",
            headers=headers,
        )
    assert details.status_code == 404
    assert logs.status_code == 404


def test_probe_observations_database_reports_diagnostic_status(monkeypatch) -> None:
    from app import probes

    monkeypatch.setattr(
        probes,
        "observations_database_details",
        lambda: ({"status": "unavailable"}, None),
    )
    assert probes.probe_observations_database()[0] == "offline"
    monkeypatch.setattr(
        probes,
        "observations_database_details",
        lambda: (None, "Observations database diagnostic is unavailable"),
    )
    assert probes.probe_observations_database() == (
        "unknown",
        "Observations database diagnostic is unavailable",
    )
    monkeypatch.setattr(
        probes,
        "observations_database_details",
        lambda: ({"status": "online", "path_owned": "observations.db"}, None),
    )
    assert probes.probe_observations_database() == ("ok", None)
