"""Pagination for GET /api/v1/observations (JSON envelope)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from app.config import settings
from fastapi.testclient import TestClient
from sqlalchemy import text

settings.database_url = "sqlite:///" + str(
    Path("/tmp/dbmap-bootstrap-obs-pagination-test.db")
)
settings.admin_token = "test-admin"
settings.viewer_token = "test-viewer"
settings.mqtt_enabled = False
settings.mqtt_host = "127.0.0.1"

from app.db import SessionLocal, engine, init_db
from app.main import create_app
from app.models import Base, Node
from app.schemas import ObservationBody
from app.service import (
    DEFAULT_OBSERVATION_PAGE_SIZE,
    MAX_OBSERVATION_PAGE_SIZE,
    ingest_observation,
    list_observations_page,
)


def setup_module() -> None:
    from app.models import RetiredObservationBase

    Base.metadata.drop_all(bind=engine)
    RetiredObservationBase.metadata.drop_all(bind=engine)
    init_db()
    RetiredObservationBase.metadata.create_all(bind=engine)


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


def _ensure_node(db, node_id: str = "EAR-PAG") -> None:
    if db.get(Node, node_id) is None:
        db.add(
            Node(
                node_id=node_id,
                node_type="ear",
                hardware_revision="EAR-SIM-V1",
                provisioning_state="active",
                availability="OPERATIONAL",
            )
        )
        db.commit()


def _seed_reports(
    n: int,
    *,
    node_id: str = "EAR-PAG",
    observation_id: str | None = None,
    same_received_time: bool = False,
) -> str:
    oid = observation_id or str(uuid4())
    db = SessionLocal()
    try:
        _ensure_node(db, node_id)
        base = datetime(2026, 11, 5, 12, 0, 0, tzinfo=UTC)
        shared_received = base + timedelta(hours=1)
        for i in range(n):
            event_time = base + timedelta(seconds=i)
            if i == 0:
                kind = "start"
            elif i == n - 1 and n > 1:
                kind = "end"
            else:
                kind = "periodic"
            body = ObservationBody.model_validate(
                _payload(
                    node_id,
                    observation_id=oid,
                    sequence_number=1000 + i,
                    event_time=event_time,
                    emission_kind=kind,
                )
            )
            assert ingest_observation(db, node_id, body) is True
            if same_received_time:
                db.execute(
                    text(
                        "UPDATE observations SET received_time_utc = :ts "
                        "WHERE node_id = :node AND sequence_number = :seq"
                    ),
                    {
                        "ts": shared_received.replace(tzinfo=None).isoformat(
                            sep=" ", timespec="microseconds"
                        ),
                        "node": node_id,
                        "seq": 1000 + i,
                    },
                )
                db.commit()
        return oid
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _clean_observations():
    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM observations"))
        db.execute(text("DELETE FROM nodes WHERE node_id = 'EAR-PAG'"))
        db.commit()
    finally:
        db.close()
    yield


def test_default_page_size_is_200() -> None:
    assert DEFAULT_OBSERVATION_PAGE_SIZE == 200
    oid = _seed_reports(5)
    db = SessionLocal()
    try:
        result = list_observations_page(db, "EAR-PAG", observation_id=oid)
        assert result.page_size == 200
        assert result.page == 1
        assert result.total == 5
        assert result.total_pages == 1
        assert len(result.items) == 5
    finally:
        db.close()


def test_max_page_size_500_and_reject_above() -> None:
    assert MAX_OBSERVATION_PAGE_SIZE == 500
    oid = _seed_reports(3)
    db = SessionLocal()
    try:
        ok = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page_size=500
        )
        assert ok.page_size == 500
        with pytest.raises(ValueError, match="page_size"):
            list_observations_page(
                db, "EAR-PAG", observation_id=oid, page_size=501
            )
    finally:
        db.close()


def test_total_and_page_counts_first_middle_last() -> None:
    oid = _seed_reports(7)
    db = SessionLocal()
    try:
        first = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page=1, page_size=3, order="newest"
        )
        assert first.total == 7
        assert first.total_pages == 3
        assert len(first.items) == 3
        middle = list_observations_page(
            db,
            "EAR-PAG",
            observation_id=oid,
            page=2,
            page_size=3,
            order="newest",
            snapshot_id=first.snapshot_id,
        )
        assert len(middle.items) == 3
        last = list_observations_page(
            db,
            "EAR-PAG",
            observation_id=oid,
            page=3,
            page_size=3,
            order="newest",
            snapshot_id=first.snapshot_id,
        )
        assert len(last.items) == 1
        ids = [
            item.identity.sequence_number
            for page in (first, middle, last)
            for item in page.items
        ]
        assert len(ids) == len(set(ids)) == 7
    finally:
        db.close()


def test_oldest_first_ordering() -> None:
    oid = _seed_reports(4)
    db = SessionLocal()
    try:
        page = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page_size=10, order="oldest"
        )
        seqs = [item.identity.sequence_number for item in page.items]
        assert seqs == sorted(seqs)
        assert page.order == "oldest"
    finally:
        db.close()


def test_deterministic_tiebreak_for_equal_timestamps() -> None:
    oid = _seed_reports(5, same_received_time=True)
    db = SessionLocal()
    try:
        newest = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page_size=5, order="newest"
        )
        oldest = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page_size=5, order="oldest"
        )
        newest_seqs = [i.identity.sequence_number for i in newest.items]
        oldest_seqs = [i.identity.sequence_number for i in oldest.items]
        assert newest_seqs == list(reversed(oldest_seqs))
        assert len(set(newest_seqs)) == 5
    finally:
        db.close()


def test_empty_result() -> None:
    db = SessionLocal()
    try:
        result = list_observations_page(db, "EAR-PAG", observation_id=str(uuid4()))
        assert result.total == 0
        assert result.total_pages == 0
        assert result.items == []
        assert result.snapshot_id is None
    finally:
        db.close()


def test_http_envelope_and_legacy_limit_alias() -> None:
    oid = _seed_reports(3)
    client = TestClient(create_app())
    response = client.get(
        f"/api/v1/observations?observation_id={oid}&page_size=2&page=1",
        headers={"Authorization": "Bearer test-admin"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["pagination"]["total_count"] == 3
    assert body["pagination"]["page"] == 1
    assert body["pagination"]["page_size"] == 2
    assert body["pagination"]["total_pages"] == 2
    assert body["pagination"]["order"] == "newest"
    assert body["pagination"]["snapshot_id"] is not None
    assert len(body["reports"]) == 2
    assert "identity" in body["reports"][0]
    assert "acoustic" in body["reports"][0]

    legacy = client.get(
        f"/api/v1/observations?observation_id={oid}&limit=2",
        headers={"Authorization": "Bearer test-admin"},
    )
    assert legacy.status_code == 200
    assert legacy.json()["pagination"]["page_size"] == 2
    assert len(legacy.json()["reports"]) == 2


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_http_received_period_filters_before_pagination(role: str) -> None:
    oid = _seed_reports(3, same_received_time=True)
    client = TestClient(create_app())
    params = {
        "node_id": "EAR-PAG",
        "observation_id": oid,
        "received_from": "2026-11-05T14:00:00+01:00",
        "received_before": "2026-11-05T13:00:01Z",
        "page_size": 1,
    }
    headers = {"Authorization": f"Bearer test-{role}"}
    path = "/api/v1/observations"
    response = client.get(path, params=params, headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result["pagination"]["total_count"] == 3
    assert len(result["reports"]) == 1
    params["received_from"] = "2026-11-05T12:00:00Z"
    params["received_before"] = "2026-11-05T13:00:00Z"
    excluded = client.get(path, params=params, headers=headers)
    assert excluded.status_code == 200
    assert excluded.json()["pagination"]["total_count"] == 0
    params["received_from"] = "2026-11-05T13:00:00Z"
    assert client.get(path, params=params, headers=headers).status_code == 422
    assert client.get(path).status_code == 401


def test_http_invalid_page_size() -> None:
    client = TestClient(create_app())
    response = client.get(
        "/api/v1/observations?page_size=501",
        headers={"Authorization": "Bearer test-admin"},
    )
    assert response.status_code == 422


def test_snapshot_prevents_duplicates_across_pages_when_inserts_arrive() -> None:
    oid = _seed_reports(4)
    db = SessionLocal()
    try:
        first = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page=1, page_size=2, order="newest"
        )
        snapshot = first.snapshot_id
        assert snapshot is not None
        body = ObservationBody.model_validate(
            _payload(
                "EAR-PAG",
                observation_id=oid,
                sequence_number=9999,
                event_time=datetime.now(UTC),
            )
        )
        assert ingest_observation(db, "EAR-PAG", body) is True
        second = list_observations_page(
            db,
            "EAR-PAG",
            observation_id=oid,
            page=2,
            page_size=2,
            order="newest",
            snapshot_id=snapshot,
        )
        first_seqs = {i.identity.sequence_number for i in first.items}
        second_seqs = {i.identity.sequence_number for i in second.items}
        assert first_seqs.isdisjoint(second_seqs)
        assert 9999 not in first_seqs | second_seqs
        assert first.total == 4
        assert second.total == 4
    finally:
        db.close()


def test_frozen_snapshot_immutable_when_late_report_extends_same_observation_id() -> None:
    """B2.7: late report for an existing observation_id must not enter a frozen snapshot.

    Hub stores one immutable row per MQTT report. A late report for the same
    observation_id is a *new* row with a higher autoincrement id, so
    ``Observation.id <= snapshot_id`` excludes it. There is no append/update of
    an existing report row's payload.
    """
    from app.models import Observation
    from sqlalchemy import select

    oid = _seed_reports(3, observation_id=str(uuid4()))
    db = SessionLocal()
    try:
        first = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page=1, page_size=2, order="oldest"
        )
        snapshot = first.snapshot_id
        assert snapshot is not None
        assert first.total == 3
        assert len(first.items) == 2

        # Capture payloads of rows at/below the freeze boundary.
        frozen_rows = db.scalars(
            select(Observation).where(
                Observation.observation_id == oid,
                Observation.id <= snapshot,
            )
        ).all()
        assert len(frozen_rows) == 3
        frozen_payloads = {row.id: row.payload_json for row in frozen_rows}
        frozen_ids = {row.id for row in frozen_rows}

        # Late report for the *same* observation_id (new sequence → new row).
        late_same = ObservationBody.model_validate(
            _payload(
                "EAR-PAG",
                observation_id=oid,
                sequence_number=5000,
                event_time=datetime(2026, 11, 5, 12, 0, 30, tzinfo=UTC),
                emission_kind="periodic",
            )
        )
        assert ingest_observation(db, "EAR-PAG", late_same) is True
        late_row = db.scalars(
            select(Observation).where(
                Observation.node_id == "EAR-PAG",
                Observation.sequence_number == 5000,
            )
        ).one()
        assert late_row.id > snapshot
        assert late_row.observation_id == oid

        # Remaining pages of the original snapshot must stay frozen.
        second = list_observations_page(
            db,
            "EAR-PAG",
            observation_id=oid,
            page=2,
            page_size=2,
            order="oldest",
            snapshot_id=snapshot,
        )
        assert second.snapshot_id == snapshot
        assert second.total == 3
        all_seqs = [
            item.identity.sequence_number
            for page in (first, second)
            for item in page.items
        ]
        assert 5000 not in all_seqs
        assert len(all_seqs) == 3
        assert len(set(all_seqs)) == 3

        # Existing frozen row contents are unchanged (no in-place append).
        for row in db.scalars(
            select(Observation).where(Observation.id.in_(frozen_ids))
        ).all():
            assert row.payload_json == frozen_payloads[row.id]

        # A newly created snapshot must include the late report.
        fresh = list_observations_page(
            db, "EAR-PAG", observation_id=oid, page=1, page_size=10, order="oldest"
        )
        assert fresh.total == 4
        assert fresh.snapshot_id is not None
        assert fresh.snapshot_id > snapshot
        fresh_seqs = {item.identity.sequence_number for item in fresh.items}
        assert 5000 in fresh_seqs
    finally:
        db.close()


def test_frozen_snapshot_excludes_late_new_observation_id_then_fresh_includes() -> None:
    """Late report that creates a new observation_id stays outside the freeze."""
    _seed_reports(3)
    oid_b = str(uuid4())
    db = SessionLocal()
    try:
        first = list_observations_page(
            db, "EAR-PAG", page=1, page_size=2, order="oldest"
        )
        snapshot = first.snapshot_id
        assert snapshot is not None
        assert first.total == 3

        late_new = ObservationBody.model_validate(
            _payload(
                "EAR-PAG",
                observation_id=oid_b,
                sequence_number=8000,
                event_time=datetime(2026, 11, 5, 13, 0, 0, tzinfo=UTC),
                emission_kind="complete",
            )
        )
        assert ingest_observation(db, "EAR-PAG", late_new) is True

        remaining = list_observations_page(
            db,
            "EAR-PAG",
            page=2,
            page_size=2,
            order="oldest",
            snapshot_id=snapshot,
        )
        snap_seqs = {
            item.identity.sequence_number
            for page in (first, remaining)
            for item in page.items
        }
        snap_oids = {
            str(item.identity.observation_id)
            for page in (first, remaining)
            for item in page.items
        }
        assert 8000 not in snap_seqs
        assert oid_b not in snap_oids
        assert remaining.total == 3

        fresh = list_observations_page(
            db, "EAR-PAG", page=1, page_size=20, order="oldest"
        )
        assert fresh.total == 4
        assert any(
            str(item.identity.observation_id) == oid_b for item in fresh.items
        )
        assert any(item.identity.sequence_number == 8000 for item in fresh.items)
    finally:
        db.close()


def test_duplicate_sequence_does_not_mutate_existing_report_row() -> None:
    """Re-delivery of the same (node_id, sequence_number) is a no-op."""
    from app.models import Observation
    from sqlalchemy import select

    oid = _seed_reports(1)
    db = SessionLocal()
    try:
        row = db.scalars(select(Observation).where(Observation.node_id == "EAR-PAG")).one()
        original_payload = row.payload_json
        original_id = row.id
        body = ObservationBody.model_validate(
            _payload(
                "EAR-PAG",
                observation_id=oid,
                sequence_number=1000,
                event_time=datetime(2026, 11, 5, 12, 0, 0, tzinfo=UTC),
                emission_kind="start",
            )
        )
        # Force a different signal level in the re-delivered body.
        mutated = body.model_dump(by_alias=True)
        mutated["acoustic"]["signal_level_dbfs"] = -10.0
        body2 = ObservationBody.model_validate(mutated)
        assert ingest_observation(db, "EAR-PAG", body2) is False
        row2 = db.get(Observation, original_id)
        assert row2 is not None
        assert row2.payload_json == original_payload
        assert "-10.0" not in row2.payload_json
    finally:
        db.close()


def test_out_of_range_page_returns_empty_reports_with_metadata() -> None:
    oid = _seed_reports(3)
    client = TestClient(create_app())
    response = client.get(
        f"/api/v1/observations?observation_id={oid}&page=9&page_size=2",
        headers={"Authorization": "Bearer test-admin"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["reports"] == []
    assert body["pagination"]["total_count"] == 3
    assert body["pagination"]["total_pages"] == 2
    assert body["pagination"]["page"] == 9


def test_listener_logs_replay_without_mutating_original(monkeypatch, caplog) -> None:
    import json
    import logging

    from app import mqtt_listener
    from app.models import Observation
    from sqlalchemy import select

    node = "EAR-LISTENER"
    oid = str(uuid4())
    payload = _payload(
        node, observation_id=oid, sequence_number=1, event_time=datetime.now(UTC)
    )
    monkeypatch.setattr(mqtt_listener, "SessionLocal", SessionLocal)
    with SessionLocal() as db:
        _ensure_node(db, node)
        assert ingest_observation(db, node, ObservationBody.model_validate(payload))
        query = select(Observation).where(Observation.node_id == node)
        original = db.scalars(query).one()
        original_id, original_json = original.id, original.payload_json

    payload["acoustic"]["signal_level_dbfs"] = -10.0
    with caplog.at_level(logging.INFO):
        mqtt_listener._ingest_observation(node, json.dumps(payload).encode())
        payload["identity"]["observation_id"] = str(uuid4())
        mqtt_listener._ingest_observation(node, json.dumps(payload).encode())

    diagnostics = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
        and "duplicate observation" in record.getMessage()
    ]
    assert diagnostics == [f"duplicate observation {oid} from {node} ignored"]
    assert "sequence_number already registered with a different observation_id" in caplog.text
    assert "failed to persist observation" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    with SessionLocal() as db:
        row = db.scalars(query).one()
        assert (row.id, row.payload_json) == (original_id, original_json)
