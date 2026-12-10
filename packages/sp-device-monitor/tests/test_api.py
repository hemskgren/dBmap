from datetime import timedelta

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from harness import HostDevice, SessionLocal, reset_db, utcnow
from sensor_platform.device_monitor import runtime
from sensor_platform.device_monitor.api import DeviceMonitoringAPI


def test_monitoring_api_uses_host_bindings_and_merges_events(monkeypatch):
    reset_db()
    node_id = "Device-MixedCase"
    observed = utcnow()
    monkeypatch.setattr(runtime, "_utcnow", lambda: observed)
    with SessionLocal() as db:
        db.add(HostDevice(device_id=node_id, last_seen_at=observed))
        db.commit()
        runtime.sample_devices(db, observed_at=observed)
        db.commit()

    def authorize(authorization: str | None = Header(default=None)):
        if authorization != "fixture":
            raise HTTPException(403, detail="host denied access")

    def get_db():
        with SessionLocal() as db:
            yield db

    def diag_events(db, device_id, *, limit):
        assert device_id == node_id
        return [
            {
                "event_id": f"diag-{index}",
                "node_id": device_id,
                "kind": "diag",
                "event_type": kind,
                "occurred_at": (observed + timedelta(seconds=2 - index)).isoformat(),
                "observed_at": observed.isoformat(),
                "first_at": observed.isoformat(),
                "last_at": observed.isoformat(),
                "count": 1,
                "reason": None,
                "detail": {"fixture": True},
                "source": "device_reported",
                "certainty": "confirmed",
            }
            for index, kind in enumerate(("ota_succeeded", "mqtt_reconnect"))
        ][:limit]

    monkeypatch.setattr(runtime, "list_diagnostic_events", diag_events)
    api = DeviceMonitoringAPI(prefix="/custom/devices")
    app = FastAPI()
    app.include_router(api.router(authorize=authorize, get_db=get_db))
    client = TestClient(app)
    headers = {"Authorization": "fixture"}
    url = f"/custom/devices/{node_id}/monitoring"
    event_url = url + "/events"
    assert api.events_url("other device") == "/custom/devices/other%20device/monitoring/events"
    assert client.get(url).status_code == 403
    assert client.get(event_url).status_code == 403
    assert client.get("/custom/devices/missing/monitoring", headers=headers).status_code == 404
    assert client.get("/custom/devices/missing/monitoring/events", headers=headers).status_code == 404
    assert client.get(event_url + "?limit=0", headers=headers).status_code == 422
    assert client.get(event_url + "?limit=51", headers=headers).status_code == 422

    response = client.get(url, headers=headers)
    assert response.status_code == 200
    summary = response.json()
    with SessionLocal() as db:
        assert summary == api.summary(db, node_id).model_dump()
    assert summary["events_endpoint"] == event_url
    assert summary["availability"]["current_state"] == "available"
    assert set(summary["availability"]["windows"]) == {"24h", "7d", "30d"}
    assert summary["sample_count"] == 1

    events = client.get(event_url, headers=headers).json()
    assert events["node_id"] == node_id
    assert events["limit"] == 30
    assert events["count"] == 3
    assert [event["kind"] for event in events["events"]] == ["diag", "diag", "monitor"]
    assert [event["event_type"] for event in events["events"][:2]] == ["ota_succeeded", "mqtt_reconnect"]
    limited = client.get(event_url + "?limit=1", headers=headers).json()
    assert limited["events"] == events["events"][:1]

    paths = app.openapi()["paths"]
    assert paths["/custom/devices/{node_id}/monitoring"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"].endswith("/DeviceMonitoringSummary")
    assert paths["/custom/devices/{node_id}/monitoring/events"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"].endswith("/DeviceMonitoringEvents")
