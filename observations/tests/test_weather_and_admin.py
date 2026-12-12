"""Weather identity, shared Event references, and administrative deletion."""

from datetime import UTC, datetime

from app.db import SessionLocal
from app.main import create_app
from app.models import EventWeatherRef, Observation, WeatherRecord, WeatherSupplier
from app.reports import store
from app.weather_service import weather_store
from fastapi.testclient import TestClient
from sensor_platform.weather.provider import WeatherSample
from sqlalchemy import func, select

ADMIN = {"Authorization": "Bearer test-admin-token-analysis-0001"}
VIEWER = {"Authorization": "Bearer test-viewer-token-analysis-0001"}
WHEN = datetime(2026, 6, 1, 12, 30, tzinfo=UTC)


class FixedAdapter:
    def __init__(self) -> None:
        self.calls = 0

    def fetch(self, **_kwargs) -> WeatherSample:
        self.calls += 1
        return WeatherSample(61, "rain", 11.0, 70.0, 3.0, 180.0, 4.0, 1010.0, 0.2)


def _client(monkeypatch) -> TestClient:
    adapter = FixedAdapter()
    store_ = weather_store()
    monkeypatch.setattr(store_, "adapter", adapter)
    monkeypatch.setattr(store_, "cell_km", 10.0)
    client = TestClient(create_app())
    client.adapter = adapter
    return client


def _event(analysis_ref: str, **extra) -> dict:
    body = {
        "state": "candidate",
        "members": [{"device_id": "EAR-1", "observation_id": "obs-1"}],
        "interval_start_utc": "2026-06-01T12:00:00Z",
        "interval_end_utc": "2026-06-01T12:10:00Z",
        "analysis_ref": analysis_ref,
        "analysis": {"score": 1},
    }
    body.update(extra)
    return body


def test_grid_size_and_distinct_areas_do_not_share_records(monkeypatch):
    with _client(monkeypatch) as client:
        stockholm = client.get(
            "/api/v1/weather", headers=ADMIN,
            params={"latitude": 59.33, "longitude": 18.07, "at": WHEN.isoformat(), "ensure": "true"},
        )
        sodertalje = client.get(
            "/api/v1/weather", headers=ADMIN,
            params={"latitude": 59.20, "longitude": 17.63, "at": WHEN.isoformat(), "ensure": "true"},
        )
        assert stockholm.status_code == 200
        assert sodertalje.status_code == 200
        assert stockholm.json()["cell_id"].startswith("10000:")
        assert stockholm.json()["record_id"] != sodertalje.json()["record_id"]
        assert stockholm.json()["cell_id"] != sodertalje.json()["cell_id"]
        denied = client.delete("/api/v1/events/missing", headers=VIEWER)
        assert denied.status_code == 403
        calls = client.adapter.calls
        stored = client.get(
            "/api/v1/weather", headers=VIEWER,
            params={"record_id": stockholm.json()["record_id"]},
        )
        assert stored.status_code == 200
        assert stored.json()["record_id"] == stockholm.json()["record_id"]
        assert stored.json()["condition"] == "rain"
        assert client.adapter.calls == calls
        missing = client.get("/api/v1/weather", headers=ADMIN, params={"record_id": "missing"})
        assert missing.status_code == 404


def test_shared_weather_survives_one_event_and_leaves_with_the_last(monkeypatch):
    with _client(monkeypatch) as client:
        weather = client.get(
            "/api/v1/weather", headers=ADMIN,
            params={"latitude": 59.33, "longitude": 18.07, "at": WHEN.isoformat(), "ensure": "true"},
        ).json()
        unrelated = client.get(
            "/api/v1/weather", headers=ADMIN,
            params={"latitude": 59.20, "longitude": 17.63, "at": WHEN.isoformat(), "ensure": "true"},
        ).json()
        record_id = weather["record_id"]
        first = client.post(
            "/api/v1/events", headers=ADMIN,
            json=_event("run-a", weather_record_ids=[record_id]),
        )
        second = client.post(
            "/api/v1/events", headers=ADMIN,
            json=_event("run-b", weather_record_ids=[record_id]),
        )
        assert first.status_code == 201
        assert second.status_code == 201
        again = client.put(
            f"/api/v1/events/{first.json()['event']['event_id']}", headers=ADMIN,
            json=_event("run-a", weather_record_ids=[record_id]),
        )
        assert again.json()["event"]["weather_record_ids"] == [record_id]
        with SessionLocal() as db:
            db.add(Observation(
                node_id="EAR-1", sequence_number=1, observation_id="obs-1",
                event_time_utc=WHEN, received_time_utc=WHEN, payload_json="{}",
            ))
            db.commit()
            report_count = store.count(db)
        deleted = client.delete(
            f"/api/v1/events/{first.json()['event']['event_id']}", headers=ADMIN,
        )
        assert deleted.status_code == 200
        with SessionLocal() as db:
            assert db.scalar(select(WeatherRecord).where(WeatherRecord.record_id == record_id)) is not None
            assert store.count(db) == report_count
        client.delete(f"/api/v1/events/{second.json()['event']['event_id']}", headers=ADMIN)
        with SessionLocal() as db:
            assert db.scalar(select(WeatherRecord).where(WeatherRecord.record_id == record_id)) is None
            assert db.scalar(
                select(WeatherRecord).where(WeatherRecord.record_id == unrelated["record_id"])
            ) is not None
            assert db.scalar(select(func.count()).select_from(WeatherSupplier)) == 1
            assert db.scalar(select(func.count()).select_from(EventWeatherRef)) == 0
            assert store.count(db) == report_count


def test_event_publication_without_weather_and_without_duplicate_refs(monkeypatch):
    with _client(monkeypatch) as client:
        created = client.post("/api/v1/events", headers=ADMIN, json=_event("plain"))
        assert created.status_code == 201
        assert created.json()["event"]["weather_record_ids"] == []
        weather = client.get(
            "/api/v1/weather", headers=VIEWER,
            params={"latitude": 59.33, "longitude": 18.07, "at": WHEN.isoformat(), "ensure": "true"},
        ).json()
        event_id = created.json()["event"]["event_id"]
        linked = client.put(
            f"/api/v1/events/{event_id}", headers=ADMIN,
            json=_event("plain", weather_record_ids=[weather["record_id"], weather["record_id"]]),
        )
        assert linked.json()["event"]["weather_record_ids"] == [weather["record_id"]]
        repeated = client.put(
            f"/api/v1/events/{event_id}", headers=ADMIN,
            json=_event("plain", weather_record_ids=[weather["record_id"]]),
        )
        assert repeated.json()["outcome"] == "unchanged"
        assert repeated.json()["event"]["weather_record_ids"] == [weather["record_id"]]
