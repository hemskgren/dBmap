import asyncio
from datetime import timedelta

from fastapi import FastAPI, Header, HTTPException
from harness import HostDevice, SessionLocal, reset_db, utcnow
from httpx import ASGITransport, AsyncClient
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

    def diag_events(db, device_id, *, snapshot_id):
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
        ]

    monkeypatch.setattr(runtime, "list_diagnostic_events", diag_events)
    api = DeviceMonitoringAPI(prefix="/custom/devices")
    app = FastAPI()
    app.include_router(api.router(authorize=authorize, get_db=get_db))
    headers = {"Authorization": "fixture"}
    url = f"/custom/devices/{node_id}/monitoring"
    event_url = url + "/events"
    assert api.events_url("other device") == "/custom/devices/other%20device/monitoring/events"
    async def exercise_routes():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get(url)).status_code == 403
            assert (await client.get(event_url)).status_code == 403
            assert (
                await client.get("/custom/devices/missing/monitoring", headers=headers)
            ).status_code == 404
            assert (
                await client.get(
                    "/custom/devices/missing/monitoring/events", headers=headers
                )
            ).status_code == 404
            assert (await client.get(event_url + "?page=0", headers=headers)).status_code == 422
            assert (
                await client.get(event_url + "?page_size=501", headers=headers)
            ).status_code == 422

            response = await client.get(url, headers=headers)
            assert response.status_code == 200
            summary = response.json()
            with SessionLocal() as db:
                assert summary == api.summary(db, node_id).model_dump()
            assert summary["events_endpoint"] == event_url
            assert summary["availability"]["current_state"] == "available"
            assert set(summary["availability"]["windows"]) == {"24h", "7d", "30d"}
            assert summary["sample_count"] == 1

            events = (await client.get(event_url, headers=headers)).json()
            assert events["node_id"] == node_id
            assert events["pagination"]["total_count"] == 3
            assert events["pagination"]["page_size"] == 30
            assert [event["kind"] for event in events["items"]] == [
                "diag",
                "diag",
                "monitor",
            ]
            assert [event["event_type"] for event in events["items"][:2]] == [
                "ota_succeeded",
                "mqtt_reconnect",
            ]
            first = (await client.get(event_url + "?page_size=1", headers=headers)).json()
            second = (
                await client.get(
                    event_url
                    + f"?page=2&page_size=1&snapshot_id={first['pagination']['snapshot_id']}",
                    headers=headers,
                )
            ).json()
            assert first["items"] + second["items"] == events["items"][:2]

    asyncio.run(exercise_routes())

    paths = app.openapi()["paths"]
    assert paths["/custom/devices/{node_id}/monitoring"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"].endswith("/DeviceMonitoringSummary")
    assert paths["/custom/devices/{node_id}/monitoring/events"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["$ref"].endswith("/DeviceMonitoringEvents")


def test_monitoring_events_openapi_uses_canonical_collection_parameters():
    api = DeviceMonitoringAPI(prefix="/custom/devices")
    app = FastAPI()
    app.include_router(
        api.router(
            authorize=lambda: None,
            get_db=lambda: None,
        )
    )

    operation = app.openapi()["paths"][
        "/custom/devices/{node_id}/monitoring/events"
    ]["get"]
    parameters = {parameter["name"]: parameter for parameter in operation["parameters"]}
    assert {"page", "page_size", "order", "snapshot_id"} <= parameters.keys()
    assert "limit" not in parameters
    assert operation["responses"]["200"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("/DeviceMonitoringEvents")
