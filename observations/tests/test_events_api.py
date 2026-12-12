"""Events API authorization, identity, and revision rules."""

from app.main import create_app
from fastapi.testclient import TestClient

ADMIN = {"Authorization": "Bearer test-admin-token-analysis-0001"}
VIEWER = {"Authorization": "Bearer test-viewer-token-analysis-0001"}


def _body(**overrides):
    body = {
        "state": "candidate",
        "members": [
            {"device_id": "thermometer", "observation_id": "cycle"},
        ],
        "interval_start_utc": "2026-05-01T00:00:00Z",
        "interval_end_utc": "2026-05-01T00:05:00Z",
        "analysis_ref": "run-1",
        "analysis": {"score": 4, "score_breakdown": {"temporal": 2, "ear_diversity": 2}},
    }
    body.update(overrides)
    return body


def test_events_round_trip_keeps_identity_and_omits_reports():
    with TestClient(create_app()) as client:
        created = client.post("/api/v1/events", headers=ADMIN, json=_body())
        assert created.status_code == 201
        event_id = created.json()["event"]["event_id"]
        assert created.json()["outcome"] == "created"

        again = client.put(f"/api/v1/events/{event_id}", headers=ADMIN, json=_body())
        assert again.status_code == 200
        assert again.json()["outcome"] == "unchanged"
        assert again.json()["event"]["event_id"] == event_id

        grown = _body(
            analysis_ref="run-2",
            members=[
                {"device_id": "thermometer", "observation_id": "cycle"},
                {"device_id": "thermometer", "observation_id": "follow-up"},
            ],
            analysis={"score": 4, "score_breakdown": {"temporal": 2, "ear_diversity": 2}},
        )
        updated = client.put(f"/api/v1/events/{event_id}", headers=ADMIN, json=grown)
        assert updated.status_code == 200
        assert updated.json()["outcome"] == "updated"
        assert updated.json()["event"]["event_id"] == event_id
        assert len(updated.json()["event"]["members"]) == 2

        promoted = client.put(
            f"/api/v1/events/{event_id}",
            headers=ADMIN,
            json={**grown, "state": "promoted", "analysis_ref": "run-3"},
        )
        assert promoted.status_code == 200
        assert promoted.json()["previous_state"] == "candidate"
        assert promoted.json()["event"]["state"] == "promoted"
        assert promoted.json()["event"]["event_id"] == event_id
        assert promoted.json()["event"]["promoted_at"]

        demoted = client.put(f"/api/v1/events/{event_id}", headers=ADMIN, json=grown)
        assert demoted.status_code == 409
        shrunk = client.put(
            f"/api/v1/events/{event_id}",
            headers=ADMIN,
            json=_body(state="promoted"),
        )
        assert shrunk.status_code == 409

        listed = client.get("/api/v1/events?device_id=thermometer&observation_id=cycle", headers=VIEWER)
        assert listed.status_code == 200
        assert listed.json()["pagination"]["total_count"] == 1
        assert listed.json()["events"][0]["event_id"] == event_id
        assert "payload_json" not in listed.json()["events"][0]["analysis"]
        denied = client.post("/api/v1/events", headers=VIEWER, json=_body(analysis_ref="other"))
        assert denied.status_code == 403
        missing = client.get("/api/v1/events", headers={})
        assert missing.status_code == 401

        from app.db import SessionLocal
        from app.models import Event, Observation

        with SessionLocal() as db:
            assert db.query(Observation).count() == 0
            assert db.query(Event).count() == 1
