"""Publisher matching is conservative and does not treat a shared member as identity."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

SPEC = importlib.util.spec_from_file_location(
    "observation_publish_events", SCRIPTS / "observation_publish.py"
)
assert SPEC is not None and SPEC.loader is not None
publish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish)

from lib.event_publish import (
    match_publication,
    records_from_result,
    resolve_relative_window,
    stamp_persistent_event_refs,
)


def _event(event_id, members, **kwargs):
    return {
        "event_id": event_id,
        "state": kwargs.get("state", "candidate"),
        "analysis_ref": kwargs.get("analysis_ref"),
        "analysis": kwargs.get("analysis"),
        "members": [
            {"device_id": device, "observation_id": observation}
            for device, observation in members
        ],
    }


def _record(members, **kwargs):
    return {
        "state": kwargs.get("state", "candidate"),
        "analysis_ref": kwargs.get("analysis_ref", "cand-1"),
        "members": [
            {"device_id": device, "observation_id": observation}
            for device, observation in members
        ],
    }


def test_repeat_and_growth_update_the_same_event():
    stored = _event("persistent", [("ear-a", "obs-1"), ("ear-b", "obs-2")], analysis_ref="cand-1")
    same = match_publication(_record([("ear-a", "obs-1"), ("ear-b", "obs-2")]), [stored])
    assert same.action == "update"
    assert same.event_id == "persistent"
    grown = match_publication(
        _record([("ear-a", "obs-1"), ("ear-b", "obs-2"), ("ear-c", "obs-3")], state="promoted"),
        [stored],
    )
    assert grown.action == "update"
    assert grown.event_id == "persistent"


def test_shorter_window_and_promoted_candidate_do_not_rewrite():
    stored = _event(
        "persistent",
        [("ear-a", "obs-1"), ("ear-b", "obs-2"), ("ear-c", "obs-3")],
        state="promoted",
        analysis_ref="event-1",
    )
    shorter = match_publication(_record([("ear-a", "obs-1"), ("ear-b", "obs-2")], state="promoted"), [stored])
    assert shorter.action == "unchanged"
    candidate = match_publication(
        _record([("ear-a", "obs-1"), ("ear-b", "obs-2"), ("ear-c", "obs-3")]),
        [stored],
    )
    assert candidate.action == "unchanged"
    unrelated = _event("other", [("ear-z", "obs-9")])
    assert match_publication(_record([("ear-a", "obs-1"), ("ear-b", "obs-2")], state="promoted"), [stored, unrelated]).action == "unchanged"


def test_source_installation_scopes_matching():
    members = [("EAR-004", "obs-1")]
    stored = _event(
        "from-a", members, analysis_ref="cand-1",
        analysis={"provenance": {"source_hub_id": "local-a"}},
    )
    other = _record(members, analysis_ref="cand-1")
    other["analysis"] = {"provenance": {"source_hub_id": "local-b"}}
    assert match_publication(other, [stored]).action == "create"
    same = _record(members, analysis_ref="cand-1")
    same["analysis"] = {"provenance": {"source_hub_id": "local-a"}}
    matched = match_publication(same, [stored])
    assert matched.action == "update"
    assert matched.event_id == "from-a"


def test_partial_overlap_and_multiple_events_conflict():
    left = _event("left", [("ear-a", "obs-1"), ("ear-b", "obs-2")])
    right = _event("right", [("ear-b", "obs-2"), ("ear-c", "obs-3")])
    both = match_publication(_record([("ear-a", "obs-1"), ("ear-b", "obs-2"), ("ear-c", "obs-3")]), [left, right])
    assert both.action == "conflict"
    partial = match_publication(
        _record([("ear-a", "obs-1"), ("ear-d", "obs-4")]),
        [left],
    )
    assert partial.action == "conflict"
    assert match_publication(_record([("ear-a", "obs-1"), ("ear-b", "obs-2")]), []).action == "create"


def test_relative_window_is_resolved_once():
    since, until = resolve_relative_window("15m", now=datetime(2026, 5, 1, 12, 0, tzinfo=UTC))
    assert since == "2026-05-01T11:45:00Z"
    assert until == "2026-05-01T12:00:00Z"
    with pytest.raises(ValueError):
        resolve_relative_window("15", now=datetime(2026, 5, 1, tzinfo=UTC))


def test_parser_rejects_last_with_absolute_bounds():
    parser = publish.build_parser()
    args = parser.parse_args(["publish", "events", "--last", "2h"])
    assert args.last == "2h"
    conflicting = parser.parse_args([
        "publish", "events", "--last", "15m", "--since", "2026-05-01T00:00:00Z",
    ])
    with pytest.raises(SystemExit):
        publish._validate_shared_args(parser, conflicting)


def test_events_publish_target_is_independent_of_the_source(monkeypatch):
    monkeypatch.setattr(
        publish,
        "_connection_from_local_file",
        lambda *_args, **_kwargs: ("https://file", "file.crt", "r" * 32),
    )
    parser = publish.build_parser()
    args = parser.parse_args([
        "--target", "local-01",
        "--hub-host", "hub.local",
        "--ca", "local.crt",
        "--regional-url", "https://regional.test/",
        "--regional-ca", "regional.crt",
        "publish", "events",
        "--publish-target", "regional",
        "--last", "15m",
    ])
    assert args.destination == "events"
    assert args.publish_target == "regional"
    monkeypatch.setattr(
        publish, "validate_hub_connection", lambda *_args, **_kwargs: ("https://hub.local:8443", "local-token"),
    )
    assert publish.connection_for_target(args, parser, args.target) == (
        "https://hub.local:8443", "local.crt", "local-token",
    )
    assert publish.connection_for_target(args, parser, args.publish_target) == (
        "https://regional.test", "regional.crt", "r" * 32,
    )


def test_publish_target_can_select_another_local_installation(tmp_path, monkeypatch):
    from lib.installation import Installation

    certificate = tmp_path / "ca.crt"
    certificate.write_text("certificate", encoding="utf-8")
    environment = tmp_path / "local-02.env"
    environment.write_text(
        "\n".join([
            "DBMAP_LAN_IP=192.0.2.20",
            "DBMAP_HTTPS_PORT=8444",
            "DBMAP_PUBLIC_BASE_PATH=",
            f"DBMAP_ADMIN_TOKEN={'a' * 32}",
            f"DBMAP_CA_FILE={certificate}",
        ]) + "\n",
        encoding="utf-8",
    )
    source = Installation(
        "local-01", "local", tmp_path / "local-01.env", tmp_path / "compose.yaml",
        "DBMAP_HUB_ID", True,
    )
    destination = Installation(
        "local-02", "local", environment, tmp_path / "compose.yaml", "DBMAP_HUB_ID", False,
    )

    def selected(target):
        if target in {None, "local", "local-01"}:
            return source
        if target == "local-02":
            return destination
        raise AssertionError(target)

    monkeypatch.setattr(publish, "_selected_installation", selected)
    monkeypatch.setattr(
        publish, "validate_hub_connection",
        lambda *_args, **_kwargs: ("https://local-01.example:8443", "source-token"),
    )
    parser = publish.build_parser()
    args = parser.parse_args([
        "--target", "local-01",
        "--ca", "local.crt",
        "publish", "map",
        "--publish-target", "local-02",
        "--dataset", "site-a",
    ])
    assert args.target == "local-01"
    assert args.publish_target == "local-02"
    assert publish.connection_for_target(args, parser, args.target) == (
        "https://local-01.example:8443", "local.crt", "source-token",
    )
    assert publish.connection_for_target(args, parser, args.publish_target) == (
        "https://192.0.2.20:8444", str(certificate), "a" * 32,
    )


def test_records_include_candidates_without_position():
    member = SimpleNamespace(
        node_id="EAR-1", observation_id="obs-1",
        interval_start=datetime(2026, 5, 1, tzinfo=UTC),
        interval_end=datetime(2026, 5, 1, 0, 1, tzinfo=UTC),
    )
    candidate = SimpleNamespace(
        status="EventCandidate", candidate_id="cand-abc", event_id=None,
        members=[member], score=4, score_breakdown={"temporal": 2},
        qualitative_uncertainty="moderate", evidence_notes=["joined"],
        localization=None, updated_at=None,
    )
    result = SimpleNamespace(
        correlation=SimpleNamespace(candidates=[candidate], events=[], parameters={}),
        snapshot=SimpleNamespace(snapshot_id=7, fetch_meta={"complete_snapshot": True}),
    )
    records = records_from_result(result, source_hub_id="hub-a")
    assert records[0]["state"] == "candidate"
    assert records[0]["members"] == [{"device_id": "EAR-1", "observation_id": "obs-1"}]
    assert records[0]["analysis"]["provenance"]["source_hub_id"] == "hub-a"
    assert "published_at" not in records[0]["analysis"]["provenance"]
    assert "localization" not in records[0]["analysis"]
    assert "payload" not in records[0]["analysis"]
    assert records[0]["analysis"]["score"] == 4
    assert "assessment" not in records[0]["analysis"]


def test_assessment_is_preserved_without_changing_the_score():
    member = SimpleNamespace(
        node_id="SIM-EAR-004", observation_id="obs-1",
        interval_start=datetime(2026, 5, 1, tzinfo=UTC),
        interval_end=datetime(2026, 5, 1, 0, 2, tzinfo=UTC),
        report_count=4, lifecycle_complete=True, sequence_gaps=0,
        reports=[{"acoustic": {"assessment": {
            "schema": "ear_hyp_v2",
            "path": [{"id": "aircraft", "confidence": 0.4}, {"id": "helicopter", "confidence": 0.7}],
        }}}],
        classification={"source_family": "helicopter", "confidence": 0.9, "association_policy": "ignored"},
    )
    candidate = SimpleNamespace(
        status="Promoted", candidate_id="cand-1", event_id="event-1",
        members=[member], score=5, score_breakdown={"temporal": 2, "installation": 2, "bearing": 1},
        qualitative_uncertainty="moderate", evidence_notes=["joined"],
        localization=SimpleNamespace(
            status="weak", latitude=59.3, longitude=18.1, selection_method="consensus",
            quality_notes=["spread"], contributing_ears=["SIM-EAR-004", "SIM-EAR-005"],
            evaluation_time_utc=datetime(2026, 5, 1, tzinfo=UTC),
            calibrated_uncertainty_m=None,
            details={"bearing_selection_mode": "common_epoch", "position_withheld": False},
        ),
        updated_at=datetime(2026, 5, 1, tzinfo=UTC),
    )
    result = SimpleNamespace(
        correlation=SimpleNamespace(
            candidates=[candidate], events=[],
            parameters={"allow_long_range_sim_ears": False},
        ),
        snapshot=SimpleNamespace(snapshot_id=9, fetch_meta={"complete_snapshot": True}),
    )
    analysis = records_from_result(result, source_hub_id="hub-a")[0]["analysis"]
    assert analysis["score"] == 5
    assert analysis["score_breakdown"] == {"temporal": 2, "installation": 2, "bearing": 1}
    assert analysis["assessment"]["disagreement"] is False
    assert analysis["assessment"]["contributors"][0]["label"] == "aircraft > helicopter"
    assert analysis["assessment"]["association_policy"].startswith("assessment is not")
    assert analysis["members"][0]["classification"]["association_policy"] == "ignored"
    assert "reports" not in analysis["members"][0]
    assert analysis["duration_seconds"] == 120
    fractional = SimpleNamespace(
        node_id="EAR-1", observation_id="obs-1",
        interval_start=datetime(2026, 12, 12, 11, 53, 18, 79784, tzinfo=UTC),
        interval_end=datetime(2026, 12, 12, 11, 57, 33, 79784, tzinfo=UTC),
    )
    fractional_candidate = SimpleNamespace(
        status="EventCandidate", candidate_id="cand-frac", event_id=None,
        members=[fractional], score=1, score_breakdown={},
        qualitative_uncertainty="moderate", evidence_notes=[],
        localization=None, updated_at=None,
    )
    fractional_record = records_from_result(SimpleNamespace(
        correlation=SimpleNamespace(candidates=[fractional_candidate], events=[], parameters={}),
        snapshot=SimpleNamespace(snapshot_id=1, fetch_meta={}),
    ), source_hub_id="hub-a")[0]
    assert fractional_record["interval_end_utc"] == "2026-12-12T11:57:33.079784Z"
    assert analysis["localization"]["contributor_count"] == 2
    assert analysis["localization"]["calibrated_uncertainty_available"] is False
    content = {"events": [{"id": "event-1"}], "localizations": [{"event_id": "event-1"}]}
    stamp_persistent_event_refs(content, {})
    assert "persistent_event_id" not in content["events"][0]
    stamp_persistent_event_refs(content, {"event-1": {
        "event_id": "be51fdbb-2929-4681-a5f8-c213aab259c4",
        "weather_summary": "rain, 11°C",
    }})
    assert content["localizations"][0]["persistent_event_id"].startswith("be51fdbb")
    assert content["events"][0]["id"] == "event-1"
