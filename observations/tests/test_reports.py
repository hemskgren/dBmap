"""The Observations service preserves admission and the public report contract."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.config import settings
from app.db import SessionLocal
from app.main import create_app
from app.reports import accept_report, admissions
from fastapi.testclient import TestClient

TOPIC = "esp-ear/local/ear-001/observation"


def _empty_l0() -> dict:
    return {
        "schema": "l0",
        "version": 1,
        "band_plan_version": 1,
        "crest_threshold_version": 1,
        "crest_threshold_db": 12.0,
        "mic_index": 0,
        "sample_rate_hz": 16000,
        "analysis_window_ms": 1000,
        "window_count": 0,
        "clipped_window_count": 0,
        "n_crest": 0,
        "rms": {"mean_dbfs": None, "min_dbfs": None, "max_dbfs": None},
        "bands": {
            "mean_dbfs": [None, None, None, None],
            "fraction": [None, None, None, None],
        },
        "hl": {"mean_db": None},
        "t1": {"rms_stdev_db": None, "rms_range_db": None},
        "t2": {"rms_slope_db_per_s": None},
        "t3": {
            "crest_max_db": None,
            "high_crest_count": None,
            "high_crest_rate": None,
        },
        "t6": {"hl_slope_db_per_s": None},
    }


def _payload(
    node_id: str,
    *,
    observation_id: str,
    sequence_number: int,
    event_time: datetime,
    emission_kind: str = "periodic",
) -> dict:
    ctx = {
        "event_time_utc": event_time.isoformat(),
        "capture_timestamp_monotonic_us": sequence_number,
        "timing_quality": "estimated",
        "clock_offset_ms": None,
        "timestamp_uncertainty_ms": 10.0,
        "interval_duration_ms": 1000.0,
        "episode_duration_ms": float(sequence_number * 1000),
        "emission_kind": emission_kind,
    }
    if emission_kind in ("end", "complete"):
        ctx["termination_reason"] = "natural"
    return {
        "protocol_version": 1,
        "message_type": "observation",
        "identity": {
            "observation_id": observation_id,
            "node_id": node_id,
            "hub_id": "local-01",
            "sequence_number": sequence_number,
        },
        "context": ctx,
        "acoustic": {
            "signal_level_dbfs": -50.0,
            "measurements": _empty_l0(),
            "signature": None,
            "classification": None,
        },
        "spatial": {"bearing": None, "position": None},
    }


def test_acceptance_and_paginated_views() -> None:
    begin = datetime(2026, 1, 1, tzinfo=UTC)
    identity = str(uuid4())

    def report(sequence, node="EAR-001", oid=identity):
        return json.dumps(_payload(
            node, observation_id=oid, sequence_number=sequence, event_time=begin,
        )).encode()

    def ingest(db, sequence, *, body=None, topic=TOPIC, retained=False):
        return accept_report(
            db, topic=topic, payload=report(sequence) if body is None else body,
            received_at=begin + timedelta(seconds=sequence), retained=retained,
        )

    with SessionLocal.begin() as db:
        assert ingest(db, 1)
        assert not ingest(db, 1)
        with pytest.raises(ValueError, match="different observation_id"):
            ingest(db, 1, body=report(1, oid=str(uuid4())))
        with pytest.raises(ValueError, match="does not match topic"):
            ingest(db, 2, body=report(2, node="EAR-002"))
        with pytest.raises(ValueError, match="retained"):
            ingest(db, 2, retained=True)
        with pytest.raises(ValueError, match="invalid Observation topic"):
            ingest(db, 2, topic="esp-output/local/out-001/observation")
        with pytest.raises(ValueError):
            ingest(db, 2, body=b"invalid")
        for sequence in range(2, 502):
            assert ingest(db, sequence)

    with TestClient(create_app()) as client:
        endpoint = "/api/v1/observations"
        viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
        admin = {"Authorization": f"Bearer {settings.admin_token}"}
        assert client.get(endpoint).status_code == 401
        first = client.get(endpoint, params={"page_size": 500}, headers=viewer).json()
        assert len(first["reports"]) == 500
        assert first["pagination"]["total_count"] == 501
        assert first["reports"][0]["identity"]["sequence_number"] == 501
        assert "acoustic_start_utc" not in first["reports"][0]["context"]
        with SessionLocal.begin() as db:
            assert ingest(db, 502)
        second = client.get(endpoint, params={
            "page": 2, "page_size": 500, "snapshot_id": first["pagination"]["snapshot_id"],
        }, headers=viewer).json()
        assert [row["identity"]["sequence_number"] for row in second["reports"]] == [1]
        assert second["pagination"]["total_count"] == 501
        assert client.get(endpoint + "/count", headers=admin, params={"node_id": "ear-001"}).json() == {
            "total": 502, "unique_observations": 1,
        }
        assert client.get(endpoint, headers=admin, params={
            "received_from": (begin + timedelta(seconds=501)).isoformat(),
            "received_before": (begin + timedelta(seconds=502)).isoformat(),
        }).json()["pagination"]["total_count"] == 1
        assert client.get(endpoint, headers=viewer, params={"page_size": 501}).status_code == 422
        beyond = client.get(endpoint, headers=viewer, params={"page": 1000, "page_size": 2})
        assert beyond.status_code == 200
        assert beyond.json()["reports"] == []
        assert beyond.json()["pagination"]["total_count"] == 502


def test_admission_statistics_endpoint_is_readable_by_admin_and_viewer() -> None:
    node_id = f"EAR-ADMISSION-{uuid4().hex[:8].upper()}"
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        admissions.record(db, node_id, "accepted", now)
        admissions.record(db, node_id, "duplicates", now + timedelta(seconds=1))
        admissions.record(db, node_id, "rejected", now + timedelta(seconds=2))

    with TestClient(create_app()) as client:
        endpoint = f"/api/v1/observations/components/reports/{node_id}/admission"
        admin = {"Authorization": f"Bearer {settings.admin_token}"}
        viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
        assert client.get(endpoint).status_code == 401
        for headers in (admin, viewer):
            response = client.get(endpoint, headers=headers)
            assert response.status_code == 200
            body = response.json()
            assert body["server_measured"] == {
                "received": 3,
                "accepted": 1,
                "rejected": 1,
                "duplicates": 1,
            }
            assert body["aggregations"][0]["buckets"][0]["server_measured"] == body["server_measured"]
