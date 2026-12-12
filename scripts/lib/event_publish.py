"""Match dBmap analysis results to persistent Events.

SP Event stores an Event and refuses demotion or membership removal. This
module decides which stored Event a `CorrelationResult` candidate belongs to.
It does not merge Events and it does not delete them.

Matching rule
-------------

Members are `(device_id, observation_id)`. In this product `device_id` is the
existing Local device id carried on the analysis object as `node_id`. No new
identifier is created.

For one analysis candidate, consider stored Events with the same
`provenance.source_hub_id` that share a member or the same `analysis_ref`.
An Event from another source installation is not a match, even when a device
id, Observation id, or analysis reference coincides.

- No stored Event intersects the members, and the analysis reference is unused:
  create an Event.
- The reference belongs to a different Event than the membership match, or the
  members intersect more than one Event: conflict. Do not write.
- The members intersect one Event, but each set contains a member the other
  lacks: conflict. A shared member is not identity.
- The analysis members are a proper subset of the stored members: leave that
  Event unchanged. A shorter window must not drop members.
- The stored members are the same as, or a subset of, the analysis members:
  update that Event, including promotion. A promoted Event is not rewritten by
  a later candidate result.
- Repeating an identical revision is unchanged.

`analysis_ref` is the transient `cand-` or `event-` id from the current run.
It is recorded for diagnosis. It is not the persistent Event id.

`provenance.source_hub_id` is the source installation. `device_id` stays the
existing Local device id and is unique within that installation. The same
device id string from another installation is not rewritten into a new
identifier.

This match-then-POST/PUT sequence does not lock the destination. Two
overlapping executions can both observe no Event and both create one.
Sequential manual publication is the supported execution model.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from lib.map_analysis_layer import localization_is_published

_LAST = re.compile(r"^(\d+)([smhd])$")
_LAST_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class PublicationDecision:
    action: str
    event_id: str | None = None
    reason: str = ""
    event_ids: tuple[str, ...] = ()


def resolve_relative_window(last: str, *, now: datetime) -> tuple[str, str]:
    """Resolve one relative window to inclusive UTC bounds for this execution."""
    match = _LAST.fullmatch(last.strip())
    amount = int(match.group(1)) if match else 0
    if match is None or amount < 1:
        raise ValueError("--last must be a positive duration such as 15m, 2h, 90s, or 1d")
    until = now.astimezone(UTC).replace(microsecond=0)
    since = until - timedelta(seconds=amount * _LAST_UNITS[match.group(2)])
    return _iso(since), _iso(until)


def _iso(value: datetime | None) -> str | None:
    """UTC timestamp at whole seconds, for values that are not report times."""
    exact = _iso_exact(value)
    if exact is None:
        return None
    if "." in exact:
        exact = exact.split(".", 1)[0] + "Z"
    return exact


def _iso_exact(value: datetime | None) -> str | None:
    """UTC timestamp keeping sub-second precision from a report time."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


_LOCALIZATION_FIELDS = (
    "bearing_selection_mode",
    "common_epoch_utc",
    "common_epoch_participating_ears",
    "common_epoch_excluded_ears",
    "forward_pair_count",
    "aligned_forward_pair_count",
    "consensus_pair_count",
    "consensus_selected_ears",
    "association_member_ears",
    "ears_with_usable_bearing",
    "forward_intersection_ears",
    "outlier_pairs",
    "outlier_pair_ears",
    "intra_ear_bearing_conflicts",
    "min_intersection_angle_deg",
    "best_intersection_angle_deg",
    "network_geometric_sensitivity_m",
    "geometric_sensitivity_definition",
    "pair_geometry_sensitivity",
    "network_class",
)


def _json_ready(value: Any) -> Any:
    """Keep analysis JSON finite and free of live report payloads."""
    if value is None or isinstance(value, str | bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    return None


def _report_assessment(report: Any) -> dict[str, Any] | None:
    if not isinstance(report, dict):
        return None
    acoustic = report.get("acoustic")
    if isinstance(acoustic, dict) and isinstance(acoustic.get("assessment"), dict):
        return acoustic["assessment"]
    assessment = report.get("assessment")
    return assessment if isinstance(assessment, dict) else None


def _compact_assessment(raw: dict[str, Any]) -> dict[str, Any] | None:
    schema = raw.get("schema")
    if schema == "ear_hyp_v2" and isinstance(raw.get("path"), list):
        path = []
        for node in raw["path"]:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
                continue
            entry: dict[str, Any] = {"id": node["id"]}
            confidence = node.get("confidence")
            if (
                isinstance(confidence, int | float)
                and not isinstance(confidence, bool)
                and math.isfinite(float(confidence))
            ):
                entry["confidence"] = float(confidence)
            path.append(entry)
        if not path:
            return None
        body: dict[str, Any] = {"schema": schema, "path": path}
        if "confidence" in path[-1]:
            body["reported_confidence"] = path[-1]["confidence"]
        return body
    primary = raw.get("primary")
    if schema == "ear_hyp_v1" and isinstance(primary, dict):
        family = primary.get("family")
        if not isinstance(family, str) or not family:
            return None
        body = {"schema": schema, "primary": family}
        tier = primary.get("tier")
        if isinstance(tier, str) and tier:
            body["tier"] = tier
        confidence = primary.get("confidence")
        if (
            isinstance(confidence, int | float)
            and not isinstance(confidence, bool)
            and math.isfinite(float(confidence))
        ):
            body["reported_confidence"] = float(confidence)
        return body
    return None


def _member_assessment(member: Any) -> dict[str, Any] | None:
    chosen = None
    for report in getattr(member, "reports", None) or []:
        compact = _compact_assessment(_report_assessment(report) or {})
        if compact is not None:
            chosen = compact
    return chosen


def _assessment_label(compact: dict[str, Any]) -> str:
    path = compact.get("path")
    if isinstance(path, list) and path:
        return " > ".join(str(node.get("id")) for node in path if isinstance(node, dict))
    primary = compact.get("primary")
    tier = compact.get("tier")
    if isinstance(primary, str) and isinstance(tier, str) and tier:
        return f"{primary} ({tier})"
    return primary if isinstance(primary, str) else ""


def assessment_summary(members: list[Any]) -> dict[str, Any] | None:
    """Event-level view of assessments the devices already reported.

    This is not an association score and it does not combine confidences.
    """
    rows = []
    labels: list[str] = []
    for member in members:
        compact = _member_assessment(member)
        if compact is None:
            continue
        label = _assessment_label(compact)
        row = {
            "device_id": member.node_id,
            "observation_id": member.observation_id,
            "label": label,
            "schema": compact.get("schema"),
        }
        if "reported_confidence" in compact:
            row["reported_confidence"] = compact["reported_confidence"]
        if "path" in compact:
            row["path"] = compact["path"]
        if "primary" in compact:
            row["primary"] = compact["primary"]
        rows.append(row)
        if label:
            labels.append(label)
    if not rows:
        return None
    distinct = sorted(set(labels))
    return {
        "contributors": rows,
        "labels": distinct,
        "disagreement": len(distinct) > 1,
        "association_policy": "assessment is not an acoustic association input",
    }


def assessment_text(members: list[Any]) -> str | None:
    summary = assessment_summary(members)
    if summary is None:
        return None
    parts = []
    for row in summary["contributors"]:
        confidence = row.get("reported_confidence")
        suffix = f" ({confidence:.2f})" if isinstance(confidence, float) else ""
        parts.append(f"{row['device_id']}: {row['label']}{suffix}")
    if summary["disagreement"]:
        parts.append("disagreement")
    return "; ".join(parts)


def _member_summary(member: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "device_id": member.node_id,
        "observation_id": member.observation_id,
    }
    for name in ("report_count", "sequence_gaps"):
        value = getattr(member, name, None)
        if isinstance(value, int) and not isinstance(value, bool):
            body[name] = value
    if isinstance(getattr(member, "lifecycle_complete", None), bool):
        body["lifecycle_complete"] = member.lifecycle_complete
    start = _iso_exact(getattr(member, "interval_start", None))
    end = _iso_exact(getattr(member, "interval_end", None))
    if start is not None:
        body["interval_start_utc"] = start
    if end is not None:
        body["interval_end_utc"] = end
    classification = getattr(member, "classification", None)
    if isinstance(classification, dict) and classification:
        body["classification"] = _json_ready(classification)
    assessment = _member_assessment(member)
    if assessment is not None:
        body["assessment"] = assessment
    return body


def _finite_position(localization: Any) -> dict[str, Any] | None:
    if localization is None:
        return None
    published = localization_is_published(localization)
    body: dict[str, Any] = {
        "status": localization.status,
        "position_withheld": not published,
    }
    if published:
        body["latitude"] = float(localization.latitude)
        body["longitude"] = float(localization.longitude)
    method = getattr(localization, "selection_method", None)
    if isinstance(method, str) and method:
        body["selection_method"] = method
    notes = [
        note for note in (getattr(localization, "quality_notes", None) or [])
        if isinstance(note, str) and note
    ]
    if notes:
        body["quality_notes"] = notes
    contributors = [
        ear for ear in (getattr(localization, "contributing_ears", None) or [])
        if isinstance(ear, str) and ear
    ]
    body["contributing_ears"] = contributors
    body["contributor_count"] = len(contributors)
    evaluated = _iso(getattr(localization, "evaluation_time_utc", None))
    if evaluated is not None:
        body["evaluation_time_utc"] = evaluated
    calibrated = getattr(localization, "calibrated_uncertainty_m", None)
    body["calibrated_uncertainty_available"] = (
        isinstance(calibrated, int | float)
        and not isinstance(calibrated, bool)
        and math.isfinite(float(calibrated))
    )
    if body["calibrated_uncertainty_available"]:
        body["calibrated_uncertainty_m"] = float(calibrated)
    details = getattr(localization, "details", None)
    if isinstance(details, dict):
        selected = {
            key: _json_ready(details.get(key))
            for key in _LOCALIZATION_FIELDS
            if key in details
        }
        if selected:
            body["diagnostics"] = selected
    return body


def _members(candidate: Any) -> list[dict[str, str]]:
    members = []
    seen: set[tuple[str, str]] = set()
    for item in candidate.members:
        device_id = item.node_id
        observation_id = item.observation_id
        if not isinstance(device_id, str) or not isinstance(observation_id, str):
            continue
        key = (device_id, observation_id)
        if key in seen:
            continue
        seen.add(key)
        members.append({"device_id": device_id, "observation_id": observation_id})
    return members


def records_from_result(result: Any, *, source_hub_id: str) -> list[dict[str, Any]]:
    """Open candidates and promoted Events from one CorrelationResult."""
    correlation = result.correlation
    if correlation is None:
        return []
    if not isinstance(source_hub_id, str) or not source_hub_id.strip():
        raise ValueError("source_hub_id is required")
    promoted_at = {
        event.event_id: event.promoted_at
        for event in correlation.events
        if getattr(event, "event_id", None)
    }
    snapshot = result.snapshot
    provenance = {
        "source_hub_id": source_hub_id.strip(),
        "snapshot_id": snapshot.snapshot_id,
        "complete_snapshot": (snapshot.fetch_meta or {}).get("complete_snapshot"),
        "parameters": dict(getattr(correlation, "parameters", {}) or {}),
    }
    records = []
    for candidate in correlation.candidates:
        if candidate.status == "EventCandidate":
            state = "candidate"
            analysis_ref = candidate.candidate_id
            promotion_time = None
        elif candidate.status == "Promoted" and candidate.event_id:
            state = "promoted"
            analysis_ref = candidate.event_id
            promotion_time = promoted_at.get(candidate.event_id) or candidate.updated_at
        else:
            continue
        members = _members(candidate)
        if not members:
            continue
        starts = [item.interval_start for item in candidate.members if item.interval_start is not None]
        ends = [item.interval_end for item in candidate.members if item.interval_end is not None]
        summaries = [_member_summary(item) for item in candidate.members]
        report_count = sum(
            item["report_count"] for item in summaries if isinstance(item.get("report_count"), int)
        )
        analysis: dict[str, Any] = {
            "analysis_ref": analysis_ref,
            "score": candidate.score,
            "score_breakdown": dict(candidate.score_breakdown),
            "qualitative_uncertainty": candidate.qualitative_uncertainty,
            "evidence_notes": [note for note in candidate.evidence_notes if isinstance(note, str)],
            "member_count": len(summaries),
            "observation_count": len(summaries),
            "members": summaries,
            "provenance": provenance,
        }
        if any("report_count" in item for item in summaries):
            analysis["report_count"] = report_count
        interval_start = _iso_exact(min(starts) if starts else None)
        interval_end = _iso_exact(max(ends) if ends else None)
        if interval_start is not None and interval_end is not None:
            analysis["duration_seconds"] = int(
                (max(ends) - min(starts)).total_seconds()
            )
        summary = assessment_summary(list(candidate.members))
        if summary is not None:
            analysis["assessment"] = summary
        bearings = [
            item for item in candidate.members
            if getattr(item, "bearing_deg", None) is not None
        ]
        if any(hasattr(item, "bearing_deg") for item in candidate.members):
            analysis["available_bearing_count"] = len(bearings)
        localization = _finite_position(candidate.localization)
        if localization is not None:
            analysis["localization"] = localization
        records.append({
            "state": state,
            "members": members,
            "interval_start_utc": interval_start,
            "interval_end_utc": interval_end,
            "analysis_ref": analysis_ref,
            "analysis": analysis,
            "promoted_at": _iso(promotion_time) if state == "promoted" else None,
        })
    return records


def _keys(members: list[dict[str, str]]) -> set[tuple[str, str]]:
    return {(item["device_id"], item["observation_id"]) for item in members}


def _source_hub_id(body: dict[str, Any]) -> str | None:
    analysis = body.get("analysis")
    provenance = analysis.get("provenance") if isinstance(analysis, dict) else None
    hub_id = provenance.get("source_hub_id") if isinstance(provenance, dict) else None
    if isinstance(hub_id, str) and hub_id.strip():
        return hub_id.strip()
    return None


def match_publication(record: dict[str, Any], events: list[dict[str, Any]]) -> PublicationDecision:
    """Return create, update, unchanged, or conflict for one analysis result."""
    source = _source_hub_id(record)
    if source is not None:
        events = [event for event in events if _source_hub_id(event) == source]
    incoming = _keys(record["members"])
    ref = record.get("analysis_ref")
    intersecting = []
    referenced = []
    for event in events:
        stored = _keys(event.get("members") or [])
        if incoming & stored:
            intersecting.append(event)
        if ref and event.get("analysis_ref") == ref:
            referenced.append(event)
    referenced_ids = {event["event_id"] for event in referenced}
    if len(intersecting) > 1:
        return PublicationDecision(
            "conflict",
            reason="analysis members intersect more than one Event",
            event_ids=tuple(event["event_id"] for event in intersecting),
        )
    if len(intersecting) == 1:
        event = intersecting[0]
        if referenced_ids - {event["event_id"]}:
            return PublicationDecision(
                "conflict",
                reason="analysis reference points at a different Event",
                event_ids=tuple(sorted(referenced_ids | {event["event_id"]})),
            )
        stored = _keys(event["members"])
        if stored <= incoming:
            if event.get("state") == "promoted" and record["state"] != "promoted":
                return PublicationDecision(
                    "unchanged",
                    event_id=event["event_id"],
                    reason="promoted Event is not rewritten by a candidate result",
                )
            return PublicationDecision("update", event_id=event["event_id"])
        if incoming < stored:
            return PublicationDecision(
                "unchanged",
                event_id=event["event_id"],
                reason="shorter analysis window left the Event unchanged",
            )
        return PublicationDecision(
            "conflict",
            event_id=event["event_id"],
            reason="shared members do not identify a single Event",
            event_ids=(event["event_id"],),
        )
    if referenced:
        return PublicationDecision(
            "conflict",
            reason="analysis reference matches an Event with different members",
            event_ids=tuple(event["event_id"] for event in referenced),
        )
    return PublicationDecision("create")


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def representative_location(
    record: dict[str, Any],
    nodes: dict[str, Any],
    fallback: tuple[float, float] | None,
) -> tuple[float, float] | None:
    """Published estimate, else the mean of contributing installations, else fallback."""
    analysis = record.get("analysis") if isinstance(record.get("analysis"), dict) else {}
    localization = analysis.get("localization") if isinstance(analysis.get("localization"), dict) else {}
    latitude = localization.get("latitude")
    longitude = localization.get("longitude")
    if localization.get("position_withheld") is not True and _coordinate(latitude, longitude):
        return float(latitude), float(longitude)
    points = []
    for member in record.get("members") or []:
        if not isinstance(member, dict):
            continue
        node = nodes.get(str(member.get("device_id") or ""))
        installation = node.get("installation") if isinstance(node, dict) else None
        if not isinstance(installation, dict):
            continue
        if _coordinate(installation.get("latitude"), installation.get("longitude")):
            points.append((float(installation["latitude"]), float(installation["longitude"])))
    if points:
        return (
            sum(point[0] for point in points) / len(points),
            sum(point[1] for point in points) / len(points),
        )
    return fallback


def validity_hours(record: dict[str, Any], *, now: datetime) -> list[datetime]:
    """UTC hours overlapping the Event interval. A missing interval uses the current hour."""
    start = _parse_utc(record.get("interval_start_utc"))
    end = _parse_utc(record.get("interval_end_utc"))
    if start is None and end is None:
        return [now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)]
    if start is None:
        start = end
    if end is None:
        end = start
    assert start is not None and end is not None
    cursor = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    last = end.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    if last < cursor:
        cursor, last = last, cursor
    hours = []
    while cursor <= last:
        hours.append(cursor)
        cursor += timedelta(hours=1)
    return hours


def _coordinate(latitude: Any, longitude: Any) -> bool:
    return (
        isinstance(latitude, (int, float)) and isinstance(longitude, (int, float))
        and not isinstance(latitude, bool) and not isinstance(longitude, bool)
        and -90 <= float(latitude) <= 90 and -180 <= float(longitude) <= 180
    )


def stamp_persistent_event_refs(
    content: dict[str, Any], matches: dict[str, dict[str, Any]],
) -> None:
    """Attach an already stored Event id to map markers. Does not create Events."""
    markers = list(content.get("events") or []) + list(content.get("localizations") or [])
    for marker in markers:
        if not isinstance(marker, dict):
            continue
        ref = marker.get("event_id") if isinstance(marker.get("event_id"), str) else marker.get("id")
        match = matches.get(ref) if isinstance(ref, str) else None
        if not isinstance(match, dict):
            continue
        event_id = match.get("event_id")
        if isinstance(event_id, str) and event_id:
            marker["persistent_event_id"] = event_id
        summary = match.get("weather_summary")
        if isinstance(summary, str) and summary:
            marker["weather_summary"] = summary


def summarize_outcomes(rows: list[dict[str, str]]) -> list[str]:
    counts = {name: 0 for name in ("created", "updated", "unchanged", "promoted", "conflict")}
    lines = []
    for row in rows:
        kind = row["outcome"]
        if kind in counts:
            counts[kind] += 1
        if row.get("promoted"):
            counts["promoted"] += 1
        if kind == "conflict":
            refs = row.get("event_ids") or ""
            lines.append(
                f"  conflict {row.get('analysis_ref') or '(no analysis ref)'}"
                f": {row.get('reason')}"
                + (f" [{refs}]" if refs else "")
            )
    summary = (
        f"  created={counts['created']} updated={counts['updated']} "
        f"unchanged={counts['unchanged']} promoted={counts['promoted']} "
        f"conflicts={counts['conflict']}"
    )
    return [summary, *lines]
