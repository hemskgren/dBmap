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
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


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
        analysis: dict[str, Any] = {
            "analysis_ref": analysis_ref,
            "score": candidate.score,
            "score_breakdown": dict(candidate.score_breakdown),
            "qualitative_uncertainty": candidate.qualitative_uncertainty,
            "evidence_notes": [note for note in candidate.evidence_notes if isinstance(note, str)],
            "provenance": provenance,
        }
        localization = _finite_position(candidate.localization)
        if localization is not None:
            analysis["localization"] = localization
        records.append({
            "state": state,
            "members": members,
            "interval_start_utc": _iso(min(starts) if starts else None),
            "interval_end_utc": _iso(max(ends) if ends else None),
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
