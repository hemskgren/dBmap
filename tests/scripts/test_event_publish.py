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
    monkeypatch.setenv("REGIONAL_ACCESS_TOKEN", "regional-session")
    parser = publish.build_parser()
    args = parser.parse_args([
        "--target", "local",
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
        publish, "validate_hub_connection", lambda *_: ("https://hub.local:8443", "local-token"),
    )
    assert publish.connection_for_target(args, parser, args.target) == (
        "https://hub.local:8443", "local.crt", "local-token",
    )
    assert publish.connection_for_target(args, parser, args.publish_target) == (
        "https://regional.test", "regional.crt", "regional-session",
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
    records = records_from_result(result, source_hub_id="se-sth-01")
    assert records[0]["state"] == "candidate"
    assert records[0]["members"] == [{"device_id": "EAR-1", "observation_id": "obs-1"}]
    assert records[0]["analysis"]["provenance"]["source_hub_id"] == "se-sth-01"
    assert "published_at" not in records[0]["analysis"]["provenance"]
    assert "localization" not in records[0]["analysis"]
    assert "payload" not in records[0]["analysis"]
