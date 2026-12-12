"""Hub acceptance of optional acoustic.channels schema ear_mic_levels_v1."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.db import SessionLocal
from app.models import Node, Observation
from app.schemas import ObservationBody
from app.service import ingest_observation, list_observations
from pydantic import ValidationError


def _payload() -> dict:
    return {
        "protocol_version": 1,
        "message_type": "observation",
        "identity": {
            "observation_id": str(uuid4()),
            "node_id": "SIM-EAR-001",
            "hub_id": "",
            "sequence_number": 1,
        },
        "context": {
            "event_time_utc": datetime.now(UTC).isoformat(),
            "capture_timestamp_monotonic_us": 123456,
            "timing_quality": "estimated",
            "clock_offset_ms": None,
            "timestamp_uncertainty_ms": 10.0,
            "interval_duration_ms": 850.0,
            "episode_duration_ms": 850.0,
            "emission_kind": "periodic",
        },
        "acoustic": {
            "signal_level_dbfs": -34.0,
            "measurements": {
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
            },
            "signature": None,
            "classification": None,
        },
        "spatial": {"bearing": None, "position": None},
    }


def _channel(index: int, **overrides: object) -> dict:
    body = {
        "index": index,
        "valid_window_count": 1,
        "invalid_window_count": 0,
        "valid_sample_count": 16000,
        "clipped_window_count": 0,
        "rms_dbfs": -20.0,
        "peak_dbfs": -10.0,
    }
    body.update(overrides)
    return body


def _channels(coverage: str = "complete", count: int = 1, **overrides: object) -> dict:
    body = {
        "schema": "ear_mic_levels_v1",
        "version": 1,
        "coverage": coverage,
        "window_count": 1 if coverage == "complete" else 0,
        "first_window_end_mono_us": None,
        "last_window_end_mono_us": None,
        "microphones": [
            _channel(index) if coverage == "complete" else _channel(
                index,
                valid_window_count=0,
                valid_sample_count=0,
                rms_dbfs=None,
                peak_dbfs=None,
            )
            for index in range(count)
        ],
    }
    body.update(overrides)
    return body


def test_legacy_observation_without_channels_is_valid() -> None:
    body = ObservationBody.model_validate(_payload())
    assert body.acoustic.channels is None
    assert body.spatial.bearing is None


def test_accepts_one_through_four_microphones() -> None:
    for count in (1, 2, 3, 4):
        payload = _payload()
        payload["acoustic"]["channels"] = _channels(count=count)
        body = ObservationBody.model_validate(payload)
        assert body.acoustic.channels is not None
        assert len(body.acoustic.channels.microphones) == count
        assert body.acoustic.measurements.mic_index == 0


def test_partial_span_and_invalid_channel() -> None:
    payload = _payload()
    payload["acoustic"]["channels"] = _channels(
        coverage="partial",
        count=2,
        window_count=2,
        first_window_end_mono_us=1500,
        last_window_end_mono_us=2500,
        microphones=[
            _channel(0, valid_window_count=1, invalid_window_count=1, valid_sample_count=8000),
            _channel(
                1,
                valid_window_count=0,
                invalid_window_count=2,
                valid_sample_count=0,
                rms_dbfs=None,
                peak_dbfs=None,
            ),
        ],
    )
    body = ObservationBody.model_validate(payload)
    assert body.acoustic.channels is not None
    assert body.acoustic.channels.coverage == "partial"
    assert body.acoustic.channels.microphones[1].rms_dbfs is None


@pytest.mark.parametrize(
    "channels",
    [
        _channels(coverage="complete", window_count=0),
        _channels(
            coverage="complete",
            first_window_end_mono_us=1,
            last_window_end_mono_us=2,
        ),
        _channels(coverage="empty", window_count=1),
        {"schema": "ear_mic_levels_v1", "version": 1, "coverage": "complete", "window_count": 1},
    ],
)
def test_rejects_inconsistent_or_unknown_channel_fields(channels: dict) -> None:
    payload = _payload()
    payload["acoustic"]["channels"] = channels
    if "microphones" in channels:
        channels["microphones"][0]["share"] = 0.5
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_channels_are_stored_once_in_the_observation_payload() -> None:
    payload = _payload()
    payload["identity"]["node_id"] = "EAR-MIC-001"
    payload["identity"]["sequence_number"] = 7
    payload["acoustic"]["channels"] = _channels(count=2)
    body = ObservationBody.model_validate(payload)
    db = SessionLocal()
    try:
        db.add(
            Node(
                node_id="EAR-MIC-001",
                node_type="ear",
                hardware_revision="EAR-SIM-V1",
                provisioning_state="active",
                availability="OPERATIONAL",
            )
        )
        db.commit()
        assert ingest_observation(db, "EAR-MIC-001", body) is True
        row = db.query(Observation).filter_by(node_id="EAR-MIC-001").one()
        stored = json.loads(row.payload_json)
        assert list(stored) == [
            "protocol_version",
            "message_type",
            "identity",
            "context",
            "acoustic",
            "spatial",
        ]
        assert stored["acoustic"]["channels"]["schema"] == "ear_mic_levels_v1"
        assert row.payload_json.count("ear_mic_levels_v1") == 1
        assert not hasattr(row, "channels")
        listed = list_observations(db, "EAR-MIC-001", limit=10)
        assert len(listed) == 1
        assert listed[0].acoustic.channels is not None
        assert listed[0].acoustic.channels.levels_schema == "ear_mic_levels_v1"
        assert len(listed[0].acoustic.channels.microphones) == 2
        assert listed[0].acoustic.measurements.mic_index == 0
    finally:
        db.close()


def test_rejects_non_finite_level() -> None:
    payload = _payload()
    payload["acoustic"]["channels"] = _channels()
    payload["acoustic"]["channels"]["microphones"][0]["rms_dbfs"] = float("nan")
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)
