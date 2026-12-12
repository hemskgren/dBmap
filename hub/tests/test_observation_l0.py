"""Hub Observation v1 hierarchical validation and round-trip."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from app.config import settings

settings.database_url = "sqlite:///" + str(Path("/tmp/dbmap-obs-l0-test.db"))
settings.admin_token = "test-admin"
settings.viewer_token = "test-viewer"
settings.mqtt_enabled = False

from app.db import engine, init_db
from app.models import Base
from app.schemas import ObservationBody
from pydantic import ValidationError


def setup_module() -> None:
    Base.metadata.drop_all(bind=engine)
    init_db()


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
        "bands": {"mean_dbfs": [None, None, None, None], "fraction": [None, None, None, None]},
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


def _flat_legacy(node_id: str = "TST-EAR-001") -> dict:
    return {
        "protocol_version": 1,
        "message_type": "observation",
        "observation_id": str(uuid4()),
        "node_id": node_id,
        "sequence_number": 1,
        "event_time_utc": datetime.now(UTC).isoformat(),
        "capture_timestamp_monotonic_us": 123456,
        "timing_quality": "estimated",
        "clock_offset_ms": None,
        "timestamp_uncertainty_ms": 10.0,
        "classification": None,
        "bearing": None,
        "signal_level_dbfs": -34.0,
        "duration_ms": 5100.0,
    }


def _measurements(**overrides) -> dict:
    base = {
        "schema": "l0",
        "version": 1,
        "band_plan_version": 1,
        "crest_threshold_version": 1,
        "crest_threshold_db": 12.0,
        "mic_index": 0,
        "sample_rate_hz": 16000,
        "analysis_window_ms": 1000,
        "window_count": 5,
        "clipped_window_count": 0,
        "n_crest": 5,
        "rms": {"mean_dbfs": -42.5, "min_dbfs": -50.0, "max_dbfs": -35.0},
        "bands": {
            "mean_dbfs": [-43.9794, -45.228787, -46.9897, -50.0],
            "fraction": [0.4, 0.3, 0.2, 0.1],
        },
        "hl": {"mean_db": -3.679768},
        "t1": {"rms_stdev_db": 2.0, "rms_range_db": 15.0},
        "t2": {"rms_slope_db_per_s": 0.25},
        "t3": {
            "crest_max_db": 14.0,
            "high_crest_count": 1,
            "high_crest_rate": 0.2,
        },
        "t6": {"hl_slope_db_per_s": -0.1},
    }
    base.update(overrides)
    return base


def _hierarchical(
    node_id: str = "TST-EAR-001",
    *,
    kind: str = "periodic",
    termination_reason: str | None = None,
    measurements: dict | None = None,
    observation_id: str | None = None,
    sequence_number: int = 1,
) -> dict:
    if kind in ("end", "complete") and termination_reason is None:
        termination_reason = "natural"
    context: dict = {
        "event_time_utc": datetime.now(UTC).isoformat(),
        "capture_timestamp_monotonic_us": 123456,
        "timing_quality": "estimated",
        "clock_offset_ms": None,
        "timestamp_uncertainty_ms": 10.0,
        "interval_duration_ms": 5100.0,
        "episode_duration_ms": 5100.0,
        "emission_kind": kind,
    }
    if termination_reason is not None:
        context["termination_reason"] = termination_reason
    return {
        "protocol_version": 1,
        "message_type": "observation",
        "identity": {
            "observation_id": observation_id or str(uuid4()),
            "node_id": node_id,
            "hub_id": "",
            "sequence_number": sequence_number,
        },
        "context": context,
        "acoustic": {
            "signal_level_dbfs": -34.0,
            "measurements": measurements if measurements is not None else _empty_l0(),
            "signature": None,
            "classification": None,
        },
        "spatial": {"bearing": None, "position": None},
    }


def _extended(node_id: str = "TST-EAR-001", kind: str = "periodic") -> dict:
    return _hierarchical(node_id, kind=kind, measurements=_measurements())


def test_flat_payload_rejected() -> None:
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(_flat_legacy())


def test_hierarchical_with_l0_validates() -> None:
    body = ObservationBody.model_validate(_extended())
    assert body.context.emission_kind == "periodic"
    assert body.acoustic.measurements is not None
    assert body.acoustic.measurements.measurement_schema == "l0"
    assert body.protocol_version == 1
    assert body.acoustic.signature is None


def _empty_l1() -> dict:
    null_stats = {"mean": None, "stdev": None}
    return {
        "schema": "l1",
        "version": 1,
        "sample_rate_hz": 16000,
        "analysis_window_ms": 1000,
        "fft_size": 1024,
        "freq_min_hz": 80.0,
        "freq_max_hz": 7600.0,
        "window_count": 0,
        "invalid_window_count": 0,
        "centroid_hz": dict(null_stats),
        "bandwidth_hz": dict(null_stats),
        "dominant_hz": dict(null_stats),
        "flatness": dict(null_stats),
    }


def _populated_l1() -> dict:
    return {
        "schema": "l1",
        "version": 1,
        "sample_rate_hz": 16000,
        "analysis_window_ms": 1000,
        "fft_size": 1024,
        "freq_min_hz": 80.0,
        "freq_max_hz": 7600.0,
        "window_count": 5,
        "invalid_window_count": 1,
        "centroid_hz": {"mean": 1840.2, "stdev": 210.5},
        "bandwidth_hz": {"mean": 960.0, "stdev": 120.0},
        "dominant_hz": {"mean": 1720.0, "stdev": 85.0},
        "flatness": {"mean": 0.18, "stdev": 0.04},
    }


def test_l1_signature_null_populated_and_empty() -> None:
    null_body = ObservationBody.model_validate(_extended())
    assert null_body.acoustic.signature is None

    populated = _extended()
    populated["acoustic"]["signature"] = _populated_l1()
    body = ObservationBody.model_validate(populated)
    assert body.acoustic.signature is not None
    assert body.acoustic.signature.signature_schema == "l1"
    assert body.acoustic.signature.centroid_hz.mean == pytest.approx(1840.2)
    assert body.acoustic.signature.flatness.stdev == pytest.approx(0.04)

    empty = _extended()
    empty["acoustic"]["signature"] = _empty_l1()
    empty_body = ObservationBody.model_validate(empty)
    assert empty_body.acoustic.signature is not None
    assert empty_body.acoustic.signature.window_count == 0
    assert empty_body.acoustic.signature.centroid_hz.mean is None


def test_l1_signature_rejects_unknown_fields() -> None:
    payload = _extended()
    bad = _populated_l1()
    bad["rolloff_hz"] = {"mean": 3000.0, "stdev": 1.0}
    payload["acoustic"]["signature"] = bad
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_flat_only_emission_kind() -> None:
    payload = _flat_legacy()
    payload["emission_kind"] = "start"
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_flat_only_measurements() -> None:
    payload = _flat_legacy()
    payload["measurements"] = _measurements()
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_invalid_emission_kind() -> None:
    payload = _extended()
    payload["context"]["emission_kind"] = "middle"
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_end_without_termination_reason_rejected() -> None:
    payload = _extended(kind="end")
    payload["context"].pop("termination_reason", None)
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_end_with_termination_reasons_accepted() -> None:
    for reason in ("natural", "invalid_hold", "ota_reboot", "report_rotation"):
        payload = _extended(kind="end")
        payload["context"]["termination_reason"] = reason
        body = ObservationBody.model_validate(payload)
        assert body.context.termination_reason == reason


def test_complete_with_termination_reason_accepted() -> None:
    payload = _hierarchical(kind="complete", measurements=_measurements())
    body = ObservationBody.model_validate(payload)
    assert body.context.emission_kind == "complete"
    assert body.context.termination_reason == "natural"


def test_reject_termination_reason_on_non_end() -> None:
    for kind in ("start", "periodic"):
        payload = _extended(kind=kind)
        payload["context"]["termination_reason"] = "natural"
        with pytest.raises(ValidationError):
            ObservationBody.model_validate(payload)


def test_reject_unknown_termination_reason() -> None:
    payload = _extended(kind="end")
    payload["context"]["termination_reason"] = "power_loss"
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_context_origin_critical_path_accepted() -> None:
    payload = _extended(kind="start")
    payload["context"]["origin"] = "critical_path"
    body = ObservationBody.model_validate(payload)
    assert body.context.origin == "critical_path"


def test_context_origin_omitted_is_none() -> None:
    payload = _extended(kind="periodic")
    assert "origin" not in payload["context"]
    body = ObservationBody.model_validate(payload)
    assert body.context.origin is None


def test_context_origin_null_accepted() -> None:
    payload = _extended(kind="periodic")
    payload["context"]["origin"] = None
    body = ObservationBody.model_validate(payload)
    assert body.context.origin is None


def test_reject_unknown_context_origin() -> None:
    payload = _extended(kind="start")
    payload["context"]["origin"] = "ce_path"
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_unknown_context_field_with_origin_present() -> None:
    payload = _extended(kind="start")
    payload["context"]["origin"] = "critical_path"
    payload["context"]["extra_hint"] = "nope"
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_flat_termination_reason_without_hierarchy() -> None:
    payload = _flat_legacy()
    payload["termination_reason"] = "natural"
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_unknown_nested_measurement_field() -> None:
    payload = _extended()
    payload["acoustic"]["measurements"]["extra_field"] = 1
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_reject_malformed_bands_length() -> None:
    payload = _extended()
    payload["acoustic"]["measurements"]["bands"]["mean_dbfs"] = [-40.0]
    with pytest.raises(ValidationError):
        ObservationBody.model_validate(payload)


def test_null_metrics_preserved() -> None:
    payload = _extended(kind="start")
    payload["acoustic"]["measurements"] = _measurements(
        window_count=0,
        clipped_window_count=0,
        n_crest=0,
        rms={"mean_dbfs": None, "min_dbfs": None, "max_dbfs": None},
        bands={
            "mean_dbfs": [None, None, None, None],
            "fraction": [None, None, None, None],
        },
        hl={"mean_db": None},
        t1={"rms_stdev_db": None, "rms_range_db": None},
        t2={"rms_slope_db_per_s": None},
        t3={
            "crest_max_db": None,
            "high_crest_count": None,
            "high_crest_rate": None,
        },
        t6={"hl_slope_db_per_s": None},
    )
    body = ObservationBody.model_validate(payload)
    assert body.acoustic.measurements is not None
    assert body.acoustic.measurements.hl.mean_db is None
    assert body.acoustic.measurements.t2.rms_slope_db_per_s is None


def test_interleaved_same_observation_id_different_sequences() -> None:
    shared_id = str(uuid4())
    first = _hierarchical(
        sequence_number=10,
        observation_id=shared_id,
        kind="start",
        measurements=_empty_l0(),
    )
    second = _hierarchical(
        sequence_number=11,
        observation_id=shared_id,
        kind="periodic",
        measurements=_measurements(),
    )
    body_a = ObservationBody.model_validate(first)
    body_b = ObservationBody.model_validate(second)
    assert body_a.identity.observation_id == body_b.identity.observation_id
    assert body_a.identity.sequence_number != body_b.identity.sequence_number
