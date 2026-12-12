"""Observation reports through analyze() and publish events into the Events API."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.main import create_app
from fastapi.testclient import TestClient

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location(
    "observation_publish_path", SCRIPTS / "observation_publish.py"
)
assert SPEC is not None and SPEC.loader is not None
publish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish)

ADMIN = {"Authorization": "Bearer test-admin-token-analysis-0001"}
SOURCE = ("https://source.test", "source.crt", "source-token")
DESTINATION = ("https://dest.test", "dest.crt", "dest-token")
EAR_A = "11111111-1111-4111-8111-111111111111"
EAR_B = "22222222-2222-4222-8222-222222222222"
EAR_C = "33333333-3333-4333-8333-333333333333"
NODES = {
    "SIM-EAR-001": {"installation": {"latitude": 59.3400, "longitude": 18.0500}},
    "SIM-EAR-002": {"installation": {"latitude": 59.3400, "longitude": 18.0600}},
    "SIM-EAR-003": {"installation": {"latitude": 59.3480, "longitude": 18.0550}},
}


def _report(node_id: str, observation_id: str, sequence: int, event_time: str, duration_ms: int) -> dict:
    return {
        "protocol_version": 1,
        "message_type": "observation",
        "identity": {
            "node_id": node_id,
            "observation_id": observation_id,
            "sequence_number": sequence,
        },
        "context": {
            "event_time_utc": event_time,
            "interval_duration_ms": duration_ms,
            "emission_kind": "start" if sequence == 1 else "periodic",
        },
        "acoustic": {},
    }


def _pair() -> list[dict]:
    return [
        _report("SIM-EAR-001", EAR_A, 1, "2026-11-05T18:00:00Z", 30000),
        _report("SIM-EAR-002", EAR_B, 1, "2026-11-05T18:00:02Z", 30000),
    ]


def _extended_pair() -> list[dict]:
    return [
        *_pair(),
        _report("SIM-EAR-001", EAR_A, 2, "2026-11-05T18:00:20Z", 30000),
    ]


def _promoted() -> list[dict]:
    return [
        *_extended_pair(),
        _report("SIM-EAR-003", EAR_C, 1, "2026-11-05T18:00:04Z", 30000),
    ]


def _args() -> SimpleNamespace:
    return SimpleNamespace(
        node_id=[],
        since=None,
        until=None,
        last=None,
        event_gap_seconds=30.0,
        max_association_distance_m=5000.0,
        allow_long_range_sim_ears=True,
        association_temporal_gap_seconds=15.0,
        min_ears_for_event=3,
        min_promote_score=4,
        detailed=False,
        publish_connection=DESTINATION,
    )


def test_publish_events_path_creates_promotes_and_repeats(monkeypatch: pytest.MonkeyPatch) -> None:
    reports: list[dict] = []
    fetched: list[str] = []

    def fetch_reports(base_url, ca_file, token, *_args, **_kwargs):
        assert (base_url, ca_file, token) == SOURCE
        fetched.append(base_url)
        return reports, {
            "complete_snapshot": True,
            "fetched_report_count": len(reports),
            "total_count": len(reports),
            "snapshot_id": 41,
        }

    def fetch_nodes(base_url, ca_file, token):
        assert (base_url, ca_file, token) == SOURCE
        return NODES

    monkeypatch.setattr(publish, "fetch_all_observation_reports", fetch_reports)
    monkeypatch.setattr(publish, "fetch_nodes", fetch_nodes)
    monkeypatch.setattr(publish, "fetch_environmental_context", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(publish, "source_installation_id", lambda *_args: "se-sth-01")

    with TestClient(create_app()) as client:
        def request_json(base_url, ca_file, token, method, path, payload=None):
            assert (base_url, ca_file, token) == DESTINATION
            response = client.request(
                method, path, headers=ADMIN, json=payload if payload is not None else None,
            )
            if response.status_code >= 400:
                raise publish.MapAnalysisError(f"{method} {path} -> {response.status_code}")
            return response.json()

        monkeypatch.setattr(publish, "request_json", request_json)

        def run(next_reports: list[dict]) -> str:
            reports[:] = next_reports
            assert publish.cmd_publish_events(*SOURCE, _args()) == 0
            body = client.get("/api/v1/events?page=1&page_size=50&order=oldest", headers=ADMIN)
            assert body.status_code == 200
            page = body.json()
            assert page["pagination"]["total_count"] == 1
            return page["events"][0]

        created = run(_pair())
        assert created["state"] == "candidate"
        assert {member["device_id"] for member in created["members"]} == {"SIM-EAR-001", "SIM-EAR-002"}
        assert created["analysis"]["provenance"]["source_hub_id"] == "se-sth-01"
        assert "latitude" not in created["analysis"].get("localization", {})
        event_id = created["event_id"]

        repeated = run(_pair())
        assert repeated["event_id"] == event_id
        assert repeated["updated_at"] == created["updated_at"]

        grown = run(_extended_pair())
        assert grown["event_id"] == event_id
        assert grown["state"] == "candidate"
        assert grown["interval_end_utc"] > created["interval_end_utc"]

        promoted = run(_promoted())
        assert promoted["event_id"] == event_id
        assert promoted["state"] == "promoted"
        assert len(promoted["members"]) == 3
        assert "latitude" not in promoted["analysis"].get("localization", {})

        again = run(_promoted())
        assert again["event_id"] == event_id
        assert again["state"] == "promoted"
        assert again["updated_at"] == promoted["updated_at"]

        observations = client.get("/api/v1/observations?page=1&page_size=1", headers=ADMIN)
        assert observations.status_code == 200
        assert observations.json()["pagination"]["total_count"] == 0
        assert fetched
