#!/usr/bin/env python3
"""Fetch Hub Observations, run analyze(), optionally publish analysis-only map layers.

Uses the public Hub and Map Objects HTTPS APIs only (no SQLite). Map object uploads are
ephemeral Analysis overlays — not durable Event history.

Commands:
  analyze  — complete snapshot → AnalysisSnapshot → analyze() → print summary
  publish map — same, then replace the prior analysis layer for --dataset
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

from hub_event_track import (
    DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS,
    DEFAULT_EVENT_GAP_SECONDS,
    DEFAULT_MAX_ASSOCIATION_DISTANCE_M,
    DEFAULT_MIN_EARS_FOR_EVENT,
    DEFAULT_MIN_PROMOTE_SCORE,
    MAX_OBSERVATION_PAGE_SIZE,
    AnalysisConfig,
    AnalysisSnapshot,
    HubApiError,
    analyze,
    fetch_all_observation_reports,
    fetch_environmental_context,
    fetch_nodes,
    filter_observations,
    filter_reports_by_event_time,
    format_brief_report,
    format_environmental_context_lines,
    format_filter_status,
    installation_distance_m,
    is_sim_ear,
    observation_fields,
    observation_time,
    parse_positive_interval,
    parse_utc_time_range,
    report_time_span,
)
from lib.event_publish import (
    match_publication,
    records_from_result,
    representative_location,
    resolve_relative_window,
    stamp_persistent_event_refs,
    summarize_outcomes,
    validity_hours,
)
from lib.hub_cli import (
    add_hub_connection_arguments,
    format_hub_http_error,
    load_project_env,
    print_help_without_arguments,
    validate_hub_connection,
)
from lib.map_analysis_layer import (
    MAP_DEMO_NAMESPACE,
    IncompleteSnapshotError,
    counts_from_result,
    format_run_counts,
    require_complete_snapshot,
    serialize_analysis_map_layer,
)

DEFAULT_TTL_S = 3600
MAX_TTL_S = 7200


class MapAnalysisError(RuntimeError):
    pass


def request_json(
    base_url: str,
    ca_file: str,
    token: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    context = ssl.create_default_context(cafile=ca_file)
    try:
        with urllib.request.urlopen(request, context=context, timeout=60) as response:
            if response.status == 204 or response.length == 0:
                return None
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise MapAnalysisError(
            format_hub_http_error(exc.code, exc.read(2048), path=path)
        ) from exc
    except urllib.error.URLError as exc:
        raise MapAnalysisError(f"could not reach Hub or Map Objects API: {exc.reason}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MapAnalysisError(f"invalid JSON for {path}") from exc


def build_analysis_config(args: argparse.Namespace) -> AnalysisConfig:
    return AnalysisConfig(
        event_gap_seconds=args.event_gap_seconds,
        max_association_distance_m=args.max_association_distance_m,
        allow_long_range_sim_ears=bool(args.allow_long_range_sim_ears),
        association_temporal_gap_seconds=args.association_temporal_gap_seconds,
        min_ears_for_event=args.min_ears_for_event,
        min_promote_score=args.min_promote_score,
        include_cross_ear_correlation=True,
        include_cross_ear_geometry=True,
        cross_ear_geometry_detail=False,
        include_site_context=True,
        include_observation_details=False,
        presentation=(
            "list"
            if getattr(args, "detailed", False)
            or getattr(args, "command", "analyze") == "publish"
            else "brief"
        ),
    )


def fetch_and_analyze(
    base_url: str,
    ca_file: str,
    token: str,
    args: argparse.Namespace,
) -> tuple[Any, dict[str, Any], list[str]]:
    """Complete Hub snapshot → optional client filters → analyze().

    Returns (AnalysisResult, fetch_meta, summary_lines).
    """
    node_ids = {item for item in (args.node_id or []) if item}
    fetch_node_id = next(iter(node_ids)) if len(node_ids) == 1 else None
    since, until = parse_utc_time_range(
        getattr(args, "since", None),
        getattr(args, "until", None),
    )

    fetched, fetch_meta = fetch_all_observation_reports(
        base_url,
        ca_file,
        token,
        fetch_node_id,
        page_size=MAX_OBSERVATION_PAGE_SIZE,
        order="oldest",
    )
    require_complete_snapshot(fetch_meta)

    node_filtered_reports = filter_observations(fetched, node_ids=node_ids)
    missing_event_time_count = (
        sum(observation_time(item) is None for item in node_filtered_reports)
        if since is not None or until is not None
        else None
    )
    reports = filter_reports_by_event_time(
        node_filtered_reports,
        since=since,
        until=until,
    )
    time_start, time_end, missing_retained_time_count = report_time_span(reports)

    nodes = fetch_nodes(base_url, ca_file, token)
    reference_times = [
        observation_time(item)
        for item in reports
        if observation_time(item) is not None
    ]
    weather_at = max(reference_times) if reference_times else None
    weather = fetch_environmental_context(
        base_url,
        ca_file,
        token,
        at=weather_at,
        ensure=True,
    )

    config = build_analysis_config(args)
    filter_status_lines = format_filter_status(
        node_ids=node_ids,
        fetched_count=len(fetched),
        filtered_count=len(reports),
        since=since,
        until=until,
        retained_time_span=(
            (time_start, time_end) if since is not None or until is not None else None
        ),
        missing_event_time_count=missing_event_time_count,
    )
    snapshot = AnalysisSnapshot(
        reports=reports,
        nodes=nodes,
        config=config,
        snapshot_id=(
            int(fetch_meta["snapshot_id"])
            if fetch_meta.get("snapshot_id") is not None
            else None
        ),
        environmental_context=weather,
        filter_status_lines=filter_status_lines,
        fetch_meta={
            **fetch_meta,
            "reports_after_node_filter": len(node_filtered_reports),
            "reports_after_filter": len(reports),
            "client_node_ids": sorted(node_ids),
            "client_since_utc": since.isoformat() if since else None,
            "client_until_utc": until.isoformat() if until else None,
            "time_filter_applied": since is not None or until is not None,
            "reports_excluded_missing_event_time": missing_event_time_count or 0,
            "reports_missing_event_time_after_filter": missing_retained_time_count,
        },
    )
    result = analyze(snapshot)
    counts = counts_from_result(
        result,
        reports_fetched=int(fetch_meta.get("fetched_report_count") or len(fetched)),
        reports_after_filter=len(reports),
        observations_after_filter=(
            len(result.correlation.observations)
            if result.correlation is not None
            else 0
        ),
    )
    summary = [
        f"hub_snapshot_id={snapshot.snapshot_id}",
        f"complete_snapshot={fetch_meta.get('complete_snapshot')}",
        f"allow_long_range_sim_ears={config.allow_long_range_sim_ears}",
        *format_run_counts(counts),
    ]
    return result, fetch_meta, summary


def _utc_iso(value: datetime | None, *, empty: str = "unknown") -> str:
    if value is None:
        return empty
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _compact_map_summary_lines(
    result: Any,
    args: argparse.Namespace,
) -> list[str]:
    snapshot = result.snapshot
    fetch_meta = snapshot.fetch_meta
    reports = snapshot.reports
    reports_fetched = int(fetch_meta.get("fetched_report_count") or len(reports))
    counts = counts_from_result(
        result,
        reports_fetched=reports_fetched,
        reports_after_filter=len(reports),
    )
    start, end, missing_time_count = report_time_span(reports)
    node_ids = sorted(
        {
            fields["node_id"]
            for report in reports
            for fields in [observation_fields(report)]
            if isinstance(fields.get("node_id"), str)
        }
    )
    selected_nodes = sorted(item for item in (args.node_id or []) if item)
    filter_parts = []
    if selected_nodes:
        filter_parts.append(f"Node ID: {', '.join(selected_nodes)}")
    since = fetch_meta.get("client_since_utc")
    until = fetch_meta.get("client_until_utc")
    if since is not None or until is not None:
        filter_parts.append(
            "event_time_utc (inclusive): "
            f"{_utc_iso(datetime.fromisoformat(since)) if since else 'unbounded'} to "
            f"{_utc_iso(datetime.fromisoformat(until)) if until else 'unbounded'}"
        )
    total_count = fetch_meta.get("total_count")
    snapshot_label = (
        f"Hub snapshot {snapshot.snapshot_id}; complete; "
        f"retained total={total_count if total_count is not None else 'unknown'}"
    )
    lines = [
        "Hub Map Analysis — script-local analysis; not Hub-persisted Events.",
        snapshot_label,
        f"Applied filters: {'; '.join(filter_parts) if filter_parts else 'none'}",
        f"Reports: {reports_fetched} fetched; {len(reports)} matched",
        (
            f"Unique observations: {result.unique_observation_count} "
            "(identity: node_id + observation_id); "
            f"assembled: {counts.observations_assembled}"
        ),
        (
            "Matched report event_time_utc span: "
            f"{_utc_iso(start)} to {_utc_iso(end)}; "
            f"matched reports without valid event_time_utc: {missing_time_count}"
        ),
        (
            "Localization outcomes: "
            f"{counts.localizations_published} published; "
            f"{counts.localizations_withheld} withheld"
        ),
    ]
    if fetch_meta.get("time_filter_applied"):
        lines.extend(
            [
                (
                    "Reports excluded for missing/invalid event_time_utc: "
                    f"{fetch_meta.get('reports_excluded_missing_event_time', 0)}"
                ),
                (
                    "Lifecycle caveat: filtering is report-level; observation "
                    "lifecycles may be partial, affecting association and promotion."
                ),
            ]
        )

    installed: dict[str, dict[str, Any]] = {}
    for node_id in node_ids:
        node = snapshot.nodes.get(node_id)
        installation = node.get("installation") if isinstance(node, dict) else None
        if not isinstance(installation, dict):
            continue
        if installation_distance_m(installation, installation) is not None:
            installed[node_id] = installation
    within_radius = 0
    beyond_radius = 0
    unknown_distance = 0
    long_range_sim_pairs = 0
    for first_id, second_id in combinations(node_ids, 2):
        first = installed.get(first_id)
        second = installed.get(second_id)
        distance = (
            installation_distance_m(first, second)
            if first is not None and second is not None
            else None
        )
        if distance is None:
            unknown_distance += 1
        elif distance <= args.max_association_distance_m:
            within_radius += 1
        else:
            beyond_radius += 1
            if (
                args.allow_long_range_sim_ears
                and is_sim_ear(first_id)
                and is_sim_ear(second_id)
            ):
                long_range_sim_pairs += 1
    lines.append(
        f"Site context: {len(installed)}/{len(node_ids)} observed Ears have "
        "valid installation coordinates; site-distance pairs "
        f"within/outside/unknown {args.max_association_distance_m:g}m="
        f"{within_radius}/{beyond_radius}/{unknown_distance} "
        "(context/eligibility only, not association evidence)."
    )
    if args.allow_long_range_sim_ears and long_range_sim_pairs:
        lines.append(
            "Warning: long-range SIM-EAR pairs remain eligible beyond the "
            f"{args.max_association_distance_m:g}m radius "
            f"({long_range_sim_pairs} pair(s)); this is not an association decision."
        )

    lines.extend(format_environmental_context_lines(snapshot.environmental_context))
    return lines


def replace_dataset_analysis_layer(
    base_url: str,
    ca_file: str,
    token: str,
    *,
    content: dict[str, Any],
    ttl_seconds: int,
    namespace: str = MAP_DEMO_NAMESPACE,
) -> dict[str, Any]:
    """Publish one layer and replace its earlier versions in the same dataset."""
    result = request_json(
        base_url, ca_file, token, "PUT", "/api/v1/map-objects",
        {"namespace": namespace, "content": content, "ttl_seconds": ttl_seconds},
    )
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("created"), dict)
        or not isinstance(result["created"].get("id"), str)
        or not isinstance(result.get("deleted_prior_ids"), list)
    ):
        raise MapAnalysisError("unexpected Map Objects replacement response")
    return {**result, "namespace": namespace, "dataset": content["dataset"]}


def cmd_analyze(base_url: str, ca_file: str, token: str, args: argparse.Namespace) -> int:
    result, _fetch_meta, summary = fetch_and_analyze(base_url, ca_file, token, args)
    if getattr(args, "detailed", False):
        print("Hub → analyze() summary")
        for line in summary:
            print(f"  {line}")
        print()
        lines = result.lines
    else:
        lines = format_brief_report(
            result.snapshot,
            result.correlation,
            include_per_ear_episodes=True,
            compact_summary_lines=_compact_map_summary_lines(result, args),
        )
    for line in lines:
        print(line)
    return 0


def _stored_weather_summary(
    destination: tuple[str, str, str], record_ids: list[str],
) -> str:
    """Read stored weather records. Does not ask the supplier for a new sample."""
    parts = []
    for record_id in record_ids:
        if not isinstance(record_id, str) or not record_id:
            continue
        try:
            payload = request_json(
                *destination, "GET",
                "/api/v1/weather?" + urllib.parse.urlencode({"record_id": record_id}),
            )
        except (MapAnalysisError, HubApiError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("availability") == "unavailable":
            continue
        condition = payload.get("condition") or "unknown"
        temperature = payload.get("temperature_c")
        wind = payload.get("wind_speed_ms")
        text = condition
        if isinstance(temperature, int | float) and not isinstance(temperature, bool):
            text += f", {temperature:g}°C"
        if isinstance(wind, int | float) and not isinstance(wind, bool):
            text += f", wind {wind:g} m/s"
        parts.append(text)
    return " | ".join(parts)


def _attach_existing_event_refs(
    content: dict[str, Any],
    result: Any,
    *,
    source: tuple[str, str, str],
    destination: tuple[str, str, str],
) -> None:
    """Name a stored Event on the map overlay. Ordinary map publication does not write Events."""
    correlation = getattr(result, "correlation", None)
    if correlation is None or not getattr(correlation, "candidates", None):
        return
    source_hub_id = source_installation_id(*source)
    records = records_from_result(result, source_hub_id=source_hub_id)
    if not records:
        return
    known = _related_events(*destination, records)
    matches: dict[str, dict[str, Any]] = {}
    for record in records:
        decision = match_publication(record, known)
        if decision.action not in {"update", "unchanged"} or not decision.event_id:
            continue
        stored = next(
            (event for event in known if event.get("event_id") == decision.event_id),
            None,
        )
        if stored is None:
            continue
        summary = _stored_weather_summary(
            destination, list(stored.get("weather_record_ids") or []),
        )
        matches[str(record.get("analysis_ref") or "")] = {
            "event_id": decision.event_id,
            "weather_summary": summary,
        }
    stamp_persistent_event_refs(content, matches)


def cmd_publish_map(base_url: str, ca_file: str, token: str, args: argparse.Namespace) -> int:
    result, _fetch_meta, summary = fetch_and_analyze(base_url, ca_file, token, args)
    print("Hub → analyze() summary")
    for line in summary:
        print(f"  {line}")

    run_id = str(uuid.uuid4())
    run_timestamp = datetime.now(UTC)
    dataset_title = args.dataset_title or args.dataset
    content = serialize_analysis_map_layer(
        result,
        dataset=args.dataset,
        dataset_title=dataset_title,
        run_id=run_id,
        run_timestamp=run_timestamp,
    )
    destination = getattr(args, "publish_connection", None) or (base_url, ca_file, token)
    _attach_existing_event_refs(
        content, result, source=(base_url, ca_file, token), destination=destination,
    )
    publish_result = replace_dataset_analysis_layer(
        *destination,
        content=content,
        ttl_seconds=args.ttl_seconds,
    )
    created = publish_result["created"]
    print()
    print(
        f"published analysis map layer "
        f"namespace={publish_result['namespace']!r} "
        f"dataset={publish_result['dataset']!r} "
        f"id={created['id']} "
        f"deleted_prior={len(publish_result['deleted_prior_ids'])} "
        f"ttl_remaining_s={created.get('ttl_remaining_s')} "
        f"run_id={run_id}"
    )
    print("The published map layer expires according to its TTL.")
    print(
        json.dumps(
            {
                "namespace": publish_result["namespace"],
                "dataset": publish_result["dataset"],
                "run_id": run_id,
                "map_object_id": created["id"],
                "deleted_prior_ids": publish_result["deleted_prior_ids"],
                "provenance": content["provenance"],
                "localizations": len(content["localizations"]),
                "events": len(content["events"]),
                "observations": len(content["observations"]),
            },
            indent=2,
            default=str,
        )
    )
    return 0


def _event_pages(base_url: str, ca_file: str, token: str, query: dict[str, str]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    page = 1
    snapshot: str | None = None
    while True:
        params = {"page": str(page), "page_size": "500", "order": "oldest", **query}
        if snapshot is not None:
            params["snapshot_id"] = snapshot
        body = request_json(
            base_url, ca_file, token, "GET",
            "/api/v1/events?" + urllib.parse.urlencode(params),
        )
        if not isinstance(body, dict) or not isinstance(body.get("events"), list):
            raise MapAnalysisError("unexpected Events list response")
        found.extend(item for item in body["events"] if isinstance(item, dict))
        pagination = body.get("pagination") or {}
        snapshot_id = pagination.get("snapshot_id")
        if snapshot_id is not None:
            snapshot = str(snapshot_id)
        total_pages = int(pagination.get("total_pages") or 0)
        if page >= total_pages:
            return found
        page += 1


def _related_events(
    base_url: str, ca_file: str, token: str, records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    queries: list[dict[str, str]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    for record in records:
        for member in record["members"]:
            query = {
                "device_id": member["device_id"],
                "observation_id": member["observation_id"],
            }
            key = tuple(sorted(query.items()))
            if key not in seen:
                seen.add(key)
                queries.append(query)
        if record.get("analysis_ref"):
            query = {"analysis_ref": str(record["analysis_ref"])}
            key = tuple(sorted(query.items()))
            if key not in seen:
                seen.add(key)
                queries.append(query)
    found: dict[str, dict[str, Any]] = {}
    for query in queries:
        for event in _event_pages(base_url, ca_file, token, query):
            event_id = event.get("event_id")
            if isinstance(event_id, str):
                found[event_id] = event
    return list(found.values())


def source_installation_id(base_url: str, ca_file: str, token: str) -> str:
    """Read the source Hub's configured installation id."""
    status = request_json(base_url, ca_file, token, "GET", "/api/v1/hub/status")
    hub_id = status.get("hub_id") if isinstance(status, dict) else None
    if not isinstance(hub_id, str) or not hub_id.strip():
        raise MapAnalysisError("source Hub status did not include hub_id")
    return hub_id.strip()


def _publication_connection(
    base_url: str, ca_file: str, token: str, args: argparse.Namespace,
) -> tuple[str, str, str]:
    return getattr(args, "publish_connection", None) or (base_url, ca_file, token)


def _attach_publication_weather(
    records: list[dict[str, Any]],
    *,
    args: argparse.Namespace,
    destination: tuple[str, str, str],
    nodes: dict[str, Any],
) -> None:
    """Attach destination weather identities. A different installation omits them."""
    source_target = getattr(args, "target", "local")
    destination_target = getattr(args, "publish_target", None) or source_target
    if destination_target != source_target:
        return
    fallback = (
        float(os.environ.get("DBMAP_WEATHER_REGION_LATITUDE", "59.337926")),
        float(os.environ.get("DBMAP_WEATHER_REGION_LONGITUDE", "18.076283")),
    )
    now = datetime.now(UTC)
    for record in records:
        point = representative_location(record, nodes, fallback)
        if point is None:
            continue
        identities = []
        for hour in validity_hours(record, now=now):
            query = urllib.parse.urlencode({
                "latitude": point[0],
                "longitude": point[1],
                "at": hour.isoformat().replace("+00:00", "Z"),
                "ensure": "true",
            })
            try:
                payload = request_json(*destination, "GET", f"/api/v1/weather?{query}")
            except (MapAnalysisError, HubApiError, ValueError):
                continue
            record_id = payload.get("record_id") if isinstance(payload, dict) else None
            if isinstance(record_id, str) and record_id not in identities:
                identities.append(record_id)
        if identities:
            record["weather_record_ids"] = identities


def cmd_publish_events(base_url: str, ca_file: str, token: str, args: argparse.Namespace) -> int:
    result, _fetch_meta, summary = fetch_and_analyze(base_url, ca_file, token, args)
    destination = _publication_connection(base_url, ca_file, token, args)
    source_hub_id = source_installation_id(base_url, ca_file, token)
    print("Hub → analyze() summary")
    for line in summary:
        print(f"  {line}")
    if getattr(args, "last", None):
        print(f"  window_utc={args.since} to {args.until}")
    print(f"  source_hub_id={source_hub_id}")
    records = records_from_result(result, source_hub_id=source_hub_id)
    nodes = getattr(getattr(result, "snapshot", None), "nodes", None) or {}
    _attach_publication_weather(records, args=args, destination=destination, nodes=nodes)
    known = _related_events(*destination, records)
    outcomes: list[dict[str, str]] = []
    for record in records:
        decision = match_publication(record, known)
        analysis_ref = str(record.get("analysis_ref") or "")
        if decision.action == "conflict":
            outcomes.append({
                "outcome": "conflict",
                "analysis_ref": analysis_ref,
                "reason": decision.reason,
                "event_ids": ",".join(decision.event_ids),
            })
            continue
        if decision.action == "unchanged":
            outcomes.append({
                "outcome": "unchanged",
                "analysis_ref": analysis_ref,
                "reason": decision.reason,
            })
            continue
        if decision.action == "create":
            written = request_json(*destination, "POST", "/api/v1/events", record)
        else:
            written = request_json(
                *destination, "PUT",
                f"/api/v1/events/{decision.event_id}", record,
            )
        if not isinstance(written, dict) or not isinstance(written.get("event"), dict):
            raise MapAnalysisError("unexpected Events write response")
        event = written["event"]
        known = [item for item in known if item.get("event_id") != event.get("event_id")]
        known.append(event)
        if written.get("outcome") == "unchanged":
            outcomes.append({"outcome": "unchanged", "analysis_ref": analysis_ref})
            continue
        row = {
            "outcome": "updated" if decision.action == "update" else "created",
            "analysis_ref": analysis_ref,
        }
        if written.get("previous_state") == "candidate" and event.get("state") == "promoted":
            row["promoted"] = "1"
        outcomes.append(row)
    print("Events publication")
    for line in summarize_outcomes(outcomes):
        print(line)
    return 1 if any(row["outcome"] == "conflict" for row in outcomes) else 0


def add_shared_analysis_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--node-id",
        action="append",
        default=[],
        metavar="NODE_ID",
        help="Optional client-side Node ID filter (repeatable; applied after complete fetch)",
    )
    parser.add_argument(
        "--since",
        metavar="ISO_DATETIME",
        help=(
            "Optional client-side lower bound on report event_time_utc "
            "(timezone required; applied after complete fetch)"
        ),
    )
    parser.add_argument(
        "--until",
        metavar="ISO_DATETIME",
        help=(
            "Optional client-side upper bound on report event_time_utc "
            "(timezone required; applied after complete fetch)"
        ),
    )
    parser.add_argument(
        "--event-gap-seconds",
        type=float,
        default=DEFAULT_EVENT_GAP_SECONDS,
        help=f"Per-Ear episode gap (default: {DEFAULT_EVENT_GAP_SECONDS:g})",
    )
    parser.add_argument(
        "--max-association-distance-m",
        type=float,
        default=DEFAULT_MAX_ASSOCIATION_DISTANCE_M,
        help=(
            "Cross-EAR association radius "
            f"(default: {DEFAULT_MAX_ASSOCIATION_DISTANCE_M:g})"
        ),
    )
    parser.add_argument(
        "--allow-long-range-sim-ears",
        action="store_true",
        default=False,
        help=(
            "Opt-in: keep SIM-EAR pairs eligible beyond association radius. "
            "Default false for real EAR data."
        ),
    )
    parser.add_argument(
        "--association-temporal-gap-seconds",
        type=float,
        default=DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS,
        help=(
            "Max Observation interval gap for association "
            f"(default: {DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS:g})"
        ),
    )
    parser.add_argument(
        "--min-ears-for-event",
        type=int,
        default=DEFAULT_MIN_EARS_FOR_EVENT,
        help=f"Minimum Ears for Event promotion (default: {DEFAULT_MIN_EARS_FOR_EVENT})",
    )
    parser.add_argument(
        "--min-promote-score",
        type=int,
        default=DEFAULT_MIN_PROMOTE_SCORE,
        help=f"Minimum score to promote an Event (default: {DEFAULT_MIN_PROMOTE_SCORE})",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run Cross-EAR analyze() on a complete Hub Observation snapshot. "
            "publish map writes a temporary analysis overlay. "
            "publish events writes persistent Events through the Observations API. "
            f"Map objects use namespace {MAP_DEMO_NAMESPACE} and expire."
        )
    )
    add_hub_connection_arguments(parser)
    parser.add_argument("--regional-url", default=os.environ.get("REGIONAL_HUB_URL"))
    parser.add_argument(
        "--regional-ca", default=os.environ.get("DBMAP_REGIONAL_CA_FILE", "deployments/regional/shared/trust/ca.crt"),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    analyze_parser = sub.add_parser(
        "analyze",
        help=(
            "Fetch complete snapshot and analyze (compact output by default; "
            "no map object write)"
        ),
    )
    add_shared_analysis_arguments(analyze_parser)
    analyze_parser.add_argument(
        "--detailed",
        action="store_true",
        help="Print the full diagnostic analysis report",
    )

    publish = sub.add_parser("publish", help="Analyze and publish to a destination")
    destinations = publish.add_subparsers(dest="destination", required=True)
    publish_parser = destinations.add_parser(
        "map", help="Replace the analysis layer within the selected map dataset",
    )
    publish_parser.add_argument(
        "--publish-target",
        help="Destination installation (defaults to the analysis source selected by --target)",
    )
    add_shared_analysis_arguments(publish_parser)
    publish_parser.add_argument(
        "--dataset",
        required=True,
        help="Dataset id for map selector grouping (replaced on re-run)",
    )
    publish_parser.add_argument(
        "--dataset-title",
        help="Display title in the map dataset selector (defaults to --dataset)",
    )
    publish_parser.add_argument(
        "--ttl-seconds",
        type=int,
        default=DEFAULT_TTL_S,
        help=f"Map object TTL seconds (default {DEFAULT_TTL_S}, max {MAX_TTL_S})",
    )
    events_parser = destinations.add_parser(
        "events",
        help="Publish open candidates and promoted Events through the Events API",
    )
    events_parser.add_argument(
        "--publish-target",
        help="Destination installation (defaults to the analysis source selected by --target)",
    )
    add_shared_analysis_arguments(events_parser)
    events_parser.add_argument(
        "--last",
        metavar="DURATION",
        help=(
            "Relative event_time window resolved once to UTC, for example 15m or 2h. "
            "Cannot be combined with --since or --until."
        ),
    )
    return parser


def _validate_shared_args(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    for label, value in (
        ("event gap", args.event_gap_seconds),
        ("max association distance", args.max_association_distance_m),
        ("association temporal gap", args.association_temporal_gap_seconds),
    ):
        try:
            parse_positive_interval(value)
        except ValueError as exc:
            parser.error(f"{label} {exc}")
    if args.min_ears_for_event < 2:
        parser.error("min-ears-for-event must be at least 2")
    if args.min_promote_score < 1:
        parser.error("min-promote-score must be at least 1")
    if args.command == "publish" and args.destination == "map":
        if args.ttl_seconds < 1 or args.ttl_seconds > MAX_TTL_S:
            parser.error(f"ttl-seconds must be between 1 and {MAX_TTL_S}")
        if not args.dataset.strip():
            parser.error("--dataset must be non-empty")
    if args.command == "publish" and args.destination == "events":
        if args.last and (args.since or args.until):
            parser.error("--last cannot be combined with --since or --until")
        if args.last:
            try:
                args.since, args.until = resolve_relative_window(
                    args.last, now=datetime.now(UTC)
                )
            except ValueError as exc:
                parser.error(str(exc))


def _selected_installation(target: str | None):
    from lib.hub_cli import active_installation
    from lib.installation import InstallationError, resolve_installation

    if target is None:
        selected = active_installation()
        if selected is not None:
            return selected
    root = Path(__file__).resolve().parents[1]
    try:
        return resolve_installation(root, explicit=target, interactive=False)
    except InstallationError as exc:
        raise ValueError(str(exc)) from exc


def _connection_from_local_file(
    installation, parser: argparse.ArgumentParser, *, privilege: str = "admin"
) -> tuple[str, str, str]:
    from lib.installation import parse_env_file

    try:
        values = parse_env_file(installation.env_file)
    except OSError as exc:
        parser.error(f"could not read {installation.env_file}: {exc}")
    host = values.get("DBMAP_LAN_IP", "").strip()
    if not host:
        parser.error(
            f"Hub address not configured in {installation.env_file}; set DBMAP_LAN_IP"
        )
    port = values.get("DBMAP_HTTPS_PORT", "8443").strip() or "8443"
    base_path = values.get("DBMAP_PUBLIC_BASE_PATH", "").strip().rstrip("/")
    if base_path and (
        not base_path.startswith("/")
        or "//" in base_path
        or any(part in {".", ".."} for part in base_path.split("/"))
    ):
        parser.error("DBMAP_PUBLIC_BASE_PATH must be empty or a normalized absolute path")
    credential = "DBMAP_VIEWER_TOKEN" if privilege == "read" else "DBMAP_ADMIN_TOKEN"
    token = values.get(credential, "")
    if len(token) < 32:
        parser.error(f"{credential} must be configured in {installation.env_file}")
    ca_file = values.get("DBMAP_CA_FILE", "shared/trust/ca.crt")
    if not Path(ca_file).is_file():
        parser.error(f"CA file does not exist: {ca_file}")
    return f"https://{host}:{port}{base_path}", ca_file, token


def connection_for_target(
    args: argparse.Namespace, parser: argparse.ArgumentParser, target: str | None,
) -> tuple[str, str, str]:
    try:
        selected = _selected_installation(target)
    except ValueError as exc:
        parser.error(str(exc))
    source = None
    source_name = getattr(args, "target", None)
    if selected.role == "local" and source_name:
        try:
            source = _selected_installation(source_name)
        except ValueError as exc:
            parser.error(str(exc))
    privilege = "read" if getattr(args, "command", None) == "analyze" else "admin"
    if selected.role == "local" and (source is None or source.name == selected.name):
        base_url, token = validate_hub_connection(args, parser, privilege=privilege)
        return base_url, args.ca, token
    if selected.role == "local":
        return _connection_from_local_file(selected, parser, privilege=privilege)

    base_url, _ca_file, token = _connection_from_local_file(selected, parser, privilege=privilege)
    if args.regional_url:
        url = urllib.parse.urlsplit(args.regional_url)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.query or url.fragment):
            parser.error("--regional-url must be an HTTPS base URL without credentials, query, or fragment")
        base_url = args.regional_url.rstrip("/")
    return base_url, args.regional_ca, token


def main(argv: list[str] | None = None) -> int:
    try:
        load_project_env()
    except ValueError as exc:
        print(f"Hub configuration failed: {exc}", file=sys.stderr)
        return 1
    parser = build_parser()
    if argv is None and print_help_without_arguments(parser):
        return 0
    args = parser.parse_args(argv)
    _validate_shared_args(parser, args)
    base_url, ca_file, token = connection_for_target(args, parser, args.target)
    if args.command == "publish" and getattr(args, "publish_target", None):
        args.publish_connection = connection_for_target(args, parser, args.publish_target)
    try:
        if args.command == "analyze":
            return cmd_analyze(base_url, ca_file, token, args)
        if args.command == "publish" and args.destination == "map":
            return cmd_publish_map(base_url, ca_file, token, args)
        if args.command == "publish" and args.destination == "events":
            return cmd_publish_events(base_url, ca_file, token, args)
        parser.error(f"unknown command {args.command}")
    except IncompleteSnapshotError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (MapAnalysisError, HubApiError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
