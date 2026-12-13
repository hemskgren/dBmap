#!/usr/bin/env python3
import argparse
import json
import math
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import combinations, pairwise
from typing import Any, Literal

from lib.cross_ear_bearing_geometry import (
    analyze_cross_ear_geometry,
    format_cross_ear_geometry_lines,
)
from lib.cross_ear_event_correlation import (
    DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS,
    DEFAULT_MIN_EARS_FOR_EVENT,
    DEFAULT_MIN_PROMOTE_SCORE,
    AssembledObservation,
    CorrelationResult,
    assemble_observations,
    correlate_cross_ear_events,
    format_join_attempt_lines,
    format_membership_trace_lines,
)
from lib.cross_ear_localization import (
    EVALUATION_TARGET_DENSE_M,
    EVALUATION_TARGET_SPARSE_M,
    GroundTruthEvaluation,
    format_dilution_m,
)
from lib.hub_cli import (
    HubCliError,
    add_hub_connection_arguments,
    fetch_device_items,
    format_display_datetime,
    format_hub_http_error,
    load_project_env,
    print_help_without_arguments,
    require_installation_role,
    validate_hub_connection,
)
from lib.localization_epoch_diagnostic import (
    evaluate_event_localization_epochs,
    format_event_epoch_localization_report,
)
from lib.observation_timing import (
    acoustic_start_label,
    episode_label,
    statement,
)

EARTH_RADIUS_M = 6_371_000
DEFAULT_EVENT_GAP_SECONDS = 30.0
DEFAULT_MAX_ASSOCIATION_DISTANCE_M = 500.0
DEFAULT_OBSERVATION_PAGE_SIZE = 200
MAX_OBSERVATION_PAGE_SIZE = 500
WATCH_OBSERVATION_PAGE_SIZE = 500


PresentationLevel = Literal["summary", "brief", "list"]


@dataclass
class AnalysisConfig:
    """Deterministic analysis parameters shared by list, brief, and watch (B2.7 Phase A)."""

    event_gap_seconds: float = DEFAULT_EVENT_GAP_SECONDS
    max_association_distance_m: float = DEFAULT_MAX_ASSOCIATION_DISTANCE_M
    allow_long_range_sim_ears: bool = False
    association_temporal_gap_seconds: float = DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS
    min_ears_for_event: int = DEFAULT_MIN_EARS_FOR_EVENT
    min_promote_score: int = DEFAULT_MIN_PROMOTE_SCORE
    include_cross_ear_correlation: bool = True
    include_cross_ear_geometry: bool = True
    cross_ear_geometry_detail: bool = False
    include_site_context: bool = True
    include_observation_details: bool = False
    include_temporal_localization: bool = False
    presentation: PresentationLevel = "list"


@dataclass
class AnalysisSnapshot:
    """Complete report set + nodes + config for deterministic analysis.

    Distinguishes acoustic ``event_time_utc`` (in report payloads) from Hub
    ``received_time_utc`` (ingestion). Association uses acoustic chronology.
    """

    reports: list[dict[str, Any]]
    nodes: dict[str, dict[str, Any]]
    config: AnalysisConfig
    snapshot_id: int | None = None
    environmental_context: dict[str, Any] | None = None
    filter_status_lines: list[str] = field(default_factory=list)
    fetch_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class AnalysisResult:
    """Structured output of ``analyze(AnalysisSnapshot)``."""

    snapshot: AnalysisSnapshot
    correlation: CorrelationResult | None
    report_count: int
    unique_observation_count: int
    lines: list[str]


def is_sim_ear(node_id: str) -> bool:
    return node_id.startswith("SIM-EAR-")


class HubApiError(RuntimeError):
    pass


def admin_request(url: str, admin_token: str) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {admin_token}"},
    )


def parse_positive_int(value: int | str, *, label: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a positive integer") from exc
    if parsed < 1:
        raise ValueError(f"{label} must be a positive integer")
    return parsed


def format_pagination_summary(
    *,
    total_count: int,
    page: int,
    page_size: int,
    total_pages: int,
    order: str,
) -> str:
    order_label = "newest first" if order == "newest" else "oldest first"
    if total_pages <= 0:
        return f"{total_count} reports | 0 pages | page {page}/0 | {order_label}"
    return (
        f"{total_count} reports | {total_pages} pages | "
        f"page {page}/{total_pages} | {order_label}"
    )


def format_observation_envelope_json(envelope: dict[str, Any]) -> str:
    """Pretty-print the Hub observation list envelope for --json."""
    return json.dumps(envelope, indent=2, sort_keys=False, ensure_ascii=False)


def parse_observation_list_envelope(payload: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate Hub observation list envelope; return (reports, pagination)."""
    if not isinstance(payload, dict):
        raise HubApiError("hub observations response must be a JSON object envelope")
    pagination = payload.get("pagination")
    reports = payload.get("reports")
    if not isinstance(pagination, dict):
        raise HubApiError("hub observations response missing pagination object")
    if not isinstance(reports, list) or not all(
        isinstance(observation, dict) for observation in reports
    ):
        raise HubApiError("hub observations response missing reports array")

    def require_int(key: str) -> int:
        value = pagination.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            raise HubApiError(f"hub pagination.{key} must be an integer")
        return value

    order = pagination.get("order")
    if order not in ("newest", "oldest"):
        raise HubApiError("hub pagination.order must be 'newest' or 'oldest'")
    snapshot_id = pagination.get("snapshot_id")
    if snapshot_id is not None and (
        not isinstance(snapshot_id, int) or isinstance(snapshot_id, bool)
    ):
        raise HubApiError("hub pagination.snapshot_id must be an integer or null")

    meta = {
        "total_count": require_int("total_count"),
        "page": require_int("page"),
        "page_size": require_int("page_size"),
        "total_pages": require_int("total_pages"),
        "order": order,
        "snapshot_id": snapshot_id,
    }
    return reports, meta


def fetch_observations(
    base_url: str,
    ca_file: str,
    admin_token: str,
    node_id: str | None = None,
    *,
    observation_id: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_OBSERVATION_PAGE_SIZE,
    order: str = "newest",
    snapshot_id: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """
    Fetch one page of observation reports.

    Returns (reports, pagination_meta, full_envelope).
    """
    if page_size < 1 or page_size > MAX_OBSERVATION_PAGE_SIZE:
        raise HubApiError(
            f"page_size must be between 1 and {MAX_OBSERVATION_PAGE_SIZE}"
        )
    if order not in ("newest", "oldest"):
        raise HubApiError("order must be 'newest' or 'oldest'")
    query: dict[str, str | int] = {
        "page": page,
        "page_size": page_size,
        "order": order,
    }
    if node_id is not None:
        query["node_id"] = node_id
    if observation_id is not None:
        query["observation_id"] = observation_id
    if snapshot_id is not None:
        query["snapshot_id"] = snapshot_id
    path = "/api/v1/observations?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(
        f"{base_url}{path}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    context = ssl.create_default_context(cafile=ca_file)
    try:
        with urllib.request.urlopen(request, context=context, timeout=15) as response:
            envelope = json.load(response)
    except urllib.error.HTTPError as exc:
        raise HubApiError(
            format_hub_http_error(exc.code, exc.read(1024), path=path)
        ) from exc
    except urllib.error.URLError as exc:
        raise HubApiError(f"could not reach the hub API: {exc.reason}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HubApiError("hub returned invalid observation JSON") from exc

    reports, meta = parse_observation_list_envelope(envelope)
    return reports, meta, envelope


def fetch_all_observation_reports(
    base_url: str,
    ca_file: str,
    admin_token: str,
    node_id: str | None = None,
    *,
    observation_id: str | None = None,
    page_size: int = MAX_OBSERVATION_PAGE_SIZE,
    order: str = "oldest",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch every matching report page under a frozen Hub snapshot_id.

    Uses ``order=oldest`` by default so pagination is stable; analysis sorts by
    acoustic event time and does not treat page order as chronology.

    Completeness / immutability contract (Hub):
    - Each MQTT report is one immutable ``observations`` row (new autoincrement
      ``id``). There is no in-place append of reports onto an existing row.
    - Hub freezes the set at ``Observation.id <= snapshot_id`` from page 1.
    - A late report for an already-known ``observation_id`` still creates a
      *new* row with a higher ``id``, so it is excluded from the frozen snapshot
      and only appears after a later rebuild (new snapshot / watch re-fetch).
    - This helper sets ``complete_snapshot`` only when the fetched row count
      matches Hub ``total_count`` for that frozen snapshot.
    """
    if page_size < 1 or page_size > MAX_OBSERVATION_PAGE_SIZE:
        raise HubApiError(
            f"page_size must be between 1 and {MAX_OBSERVATION_PAGE_SIZE}"
        )
    first, meta, _envelope = fetch_observations(
        base_url,
        ca_file,
        admin_token,
        node_id,
        observation_id=observation_id,
        page=1,
        page_size=page_size,
        order=order,
    )
    snapshot_id = meta.get("snapshot_id")
    total_pages = int(meta.get("total_pages") or 1)
    total_count = int(meta.get("total_count") or len(first))
    all_reports = list(first)
    for page in range(2, total_pages + 1):
        if snapshot_id is None:
            raise HubApiError(
                "Hub pagination meta omitted snapshot_id; cannot guarantee a "
                "complete frozen snapshot across pages"
            )
        page_reports, page_meta, _ = fetch_observations(
            base_url,
            ca_file,
            admin_token,
            node_id,
            observation_id=observation_id,
            page=page,
            page_size=page_size,
            order=order,
            snapshot_id=int(snapshot_id),
        )
        all_reports.extend(page_reports)
        # Prefer latest meta for totals while preserving freeze id.
        meta = page_meta

    # Deterministic de-dupe by Hub report identity (node_id, sequence_number).
    deduped: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    duplicate_delivery_count = 0
    for report_row in all_reports:
        key = observation_report_key(report_row)
        if key is None:
            deduped.append(report_row)
            continue
        if key in seen_keys:
            duplicate_delivery_count += 1
            continue
        seen_keys.add(key)
        deduped.append(report_row)
    all_reports = deduped

    if snapshot_id is not None:
        meta = {**meta, "snapshot_id": snapshot_id}
    fetched_count = len(all_reports)
    complete = fetched_count == total_count and (
        total_pages <= 1 or snapshot_id is not None
    )
    meta = {
        **meta,
        "fetched_report_count": fetched_count,
        "total_count": total_count,
        "complete_snapshot": complete,
        "duplicate_delivery_dropped": duplicate_delivery_count,
        "order": order,
        "snapshot_freeze": (
            "Observation.id <= snapshot_id (Hub); later ingest ids excluded"
        ),
    }
    if not complete:
        meta["completeness_warning"] = (
            f"fetched {fetched_count} reports but Hub total_count={total_count} "
            f"for snapshot_id={snapshot_id!r}"
        )
    return all_reports, meta


def fetch_observation_count(
    base_url: str,
    ca_file: str,
    admin_token: str,
    node_id: str | None = None,
) -> dict[str, int]:
    query: dict[str, str] = {}
    if node_id is not None:
        query["node_id"] = node_id
    path = "/api/v1/observations/count"
    if query:
        path = path + "?" + urllib.parse.urlencode(query)
    request = admin_request(f"{base_url}{path}", admin_token)
    context = ssl.create_default_context(cafile=ca_file)
    try:
        with urllib.request.urlopen(request, context=context, timeout=15) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise HubApiError(
            format_hub_http_error(exc.code, exc.read(1024), path=path)
        ) from exc
    except urllib.error.URLError as exc:
        raise HubApiError(f"could not reach the hub API: {exc.reason}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HubApiError("hub returned invalid observation count JSON") from exc

    if not isinstance(payload, dict):
        raise HubApiError("hub returned an invalid observation count object")
    total = payload.get("total")
    unique = payload.get("unique_observations")
    if not isinstance(total, int) or isinstance(total, bool):
        raise HubApiError("hub observation count missing integer total")
    if not isinstance(unique, int) or isinstance(unique, bool):
        raise HubApiError("hub observation count missing integer unique_observations")
    return {"total": total, "unique_observations": unique}


def fetch_nodes(
    base_url: str,
    ca_file: str,
    admin_token: str,
) -> dict[str, dict[str, Any]]:
    context = ssl.create_default_context(cafile=ca_file)

    def get(path):
        request = admin_request(f"{base_url}{path}", admin_token)
        try:
            with urllib.request.urlopen(request, context=context, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise HubApiError(
                format_hub_http_error(exc.code, exc.read(1024), path=path)
            ) from exc
        except urllib.error.URLError as exc:
            raise HubApiError(f"could not reach the hub API: {exc.reason}") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HubApiError("hub returned invalid device JSON") from exc

    try:
        return {device["device_id"]: device for device in fetch_device_items(get)}
    except HubCliError as exc:
        raise HubApiError(str(exc)) from exc



def fetch_environmental_context(
    base_url: str,
    ca_file: str,
    admin_token: str,
    *,
    at: datetime | None = None,
    ensure: bool = False,
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict[str, Any] | None:
    query: dict[str, str] = {
        "latitude": str(
            latitude if latitude is not None
            else os.environ.get("DBMAP_WEATHER_REGION_LATITUDE", "59.337926")
        ),
        "longitude": str(
            longitude if longitude is not None
            else os.environ.get("DBMAP_WEATHER_REGION_LONGITUDE", "18.076283")
        ),
    }
    if at is not None:
        query["at"] = at.astimezone(UTC).isoformat()
    if ensure:
        query["ensure"] = "true"
    path = "/api/v1/weather"
    if query:
        path = path + "?" + urllib.parse.urlencode(query)
    request = admin_request(f"{base_url}{path}", admin_token)
    context = ssl.create_default_context(cafile=ca_file)
    try:
        with urllib.request.urlopen(request, context=context, timeout=15) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        # Older Hubs without the endpoint should not fail the whole report.
        if exc.code == 404:
            return None
        raise HubApiError(
            format_hub_http_error(exc.code, exc.read(1024), path=path)
        ) from exc
    except urllib.error.URLError as exc:
        raise HubApiError(f"could not reach the hub API: {exc.reason}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HubApiError("hub returned invalid environmental context JSON") from exc
    if not isinstance(payload, dict):
        raise HubApiError("hub returned an invalid environmental context object")
    return payload


def format_environmental_context_lines(weather: dict[str, Any] | None) -> list[str]:
    if weather is None:
        return []
    availability = weather.get("availability", "unavailable")
    lines = [
        "Regional environmental context (informational; not association input):"
    ]
    region = weather.get("cell_id") or weather.get("region_id", "?")
    provider = weather.get("supplier_id") or weather.get("provider", "?")
    mode = weather.get("source_mode") or "-"
    cache = "cache" if weather.get("from_cache") else "fetch"
    age = weather.get("age_s")
    age_text = f"{age:.0f}s" if isinstance(age, (int, float)) else "-"
    lines.append(
        f"  region={region}  provider={provider}  mode={mode}  "
        f"availability={availability}  via={cache}  age={age_text}"
    )
    if availability == "unavailable":
        lines.append("  weather unavailable (no fabricated values)")
        return lines
    fetched = weather.get("retrieved_at") or weather.get("fetched_at") or weather.get("valid_from") or "?"
    temp = weather.get("temperature_c")
    humidity = weather.get("relative_humidity_pct")
    wind_speed = weather.get("wind_speed_ms")
    wind_dir = weather.get("wind_direction_deg")
    lines.append(f"  snapshot={fetched}")
    condition = weather.get("condition")
    gusts = weather.get("wind_gusts_ms")
    precipitation = weather.get("precipitation_mm")
    pressure = weather.get("pressure_hpa")
    lines.append(
        f"  condition={condition if condition else '-'}  "
        f"temp={temp if temp is not None else '-'}°C  "
        f"humidity={humidity if humidity is not None else '-'}%  "
        f"wind={wind_speed if wind_speed is not None else '-'} m/s "
        f"@ {wind_dir if wind_dir is not None else '-'}°"
        + (f"  gusts={gusts} m/s" if gusts is not None else "")
        + (f"  precipitation={precipitation} mm" if precipitation is not None else "")
        + (f"  pressure={pressure} hPa" if pressure is not None else "")
    )
    return lines


def observation_fields(observation: dict[str, Any]) -> dict[str, Any]:
    """Flatten hierarchical v1 Observation fields for display helpers."""
    identity = observation.get("identity")
    context = observation.get("context")
    acoustic = observation.get("acoustic")
    spatial = observation.get("spatial")
    if isinstance(identity, dict) and isinstance(context, dict):
        classification = None
        bearing = None
        signal = None
        if isinstance(acoustic, dict):
            classification = acoustic.get("classification")
            signal = acoustic.get("signal_level_dbfs")
        if isinstance(spatial, dict):
            bearing = spatial.get("bearing")
        acoustic_state, acoustic_value = statement(context, "acoustic_start_utc")
        episode_state, episode_value = statement(context, "episode_duration_ms")
        return {
            "observation_id": identity.get("observation_id"),
            "node_id": identity.get("node_id"),
            "sequence_number": identity.get("sequence_number"),
            "event_time_utc": context.get("event_time_utc"),
            "duration_ms": context.get("interval_duration_ms"),
            "episode_duration_ms": episode_value,
            "episode_state": episode_state,
            "acoustic_start_utc": acoustic_value,
            "acoustic_start_state": acoustic_state,
            "report_generated_time_utc": context.get("report_generated_time_utc"),
            "emission_kind": context.get("emission_kind"),
            "classification": classification,
            "assessment": acoustic.get("assessment") if isinstance(acoustic, dict) else None,
            "evidence": acoustic.get("evidence") if isinstance(acoustic, dict) else None,
            "bearing": bearing,
            "signal_level_dbfs": signal,
        }
    return observation


def observation_time(observation: dict[str, Any]) -> datetime | None:
    fields = observation_fields(observation)
    value = fields.get("event_time_utc")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def parse_utc_datetime(value: str, *, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO-8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include a timezone (e.g. ...Z or +00:00)")
    return parsed.astimezone(UTC)


def parse_utc_time_range(
    since_value: str | None,
    until_value: str | None,
) -> tuple[datetime | None, datetime | None]:
    since = (
        parse_utc_datetime(since_value, label="--since")
        if since_value is not None
        else None
    )
    until = (
        parse_utc_datetime(until_value, label="--until")
        if until_value is not None
        else None
    )
    if since is not None and until is not None and since > until:
        raise ValueError("--since must be <= --until")
    return since, until


def filter_reports_by_event_time(
    reports: list[dict[str, Any]],
    *,
    since: datetime | None,
    until: datetime | None,
) -> list[dict[str, Any]]:
    """Apply inclusive bounds to report event_time_utc, excluding invalid times."""
    if since is None and until is None:
        return reports
    filtered: list[dict[str, Any]] = []
    for report in reports:
        event_time = observation_time(report)
        if event_time is None:
            continue
        if since is not None and event_time < since:
            continue
        if until is not None and event_time > until:
            continue
        filtered.append(report)
    return filtered


def report_time_span(
    reports: list[dict[str, Any]],
) -> tuple[datetime | None, datetime | None, int]:
    times = [observation_time(item) for item in reports]
    valid_times = [item for item in times if item is not None]
    if not valid_times:
        return None, None, len(times)
    return min(valid_times), max(valid_times), len(times) - len(valid_times)


def format_local_datetime(value: datetime | None) -> str:
    return format_display_datetime(value, empty="unknown")


def sort_observations(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        observations,
        key=lambda item: (
            observation_time(item) is None,
            observation_time(item) or datetime.max.replace(tzinfo=UTC),
        ),
    )


def candidate_groups(
    observations: list[dict[str, Any]],
) -> list[tuple[str | None, list[dict[str, Any]]]]:
    return [(None, [item]) for item in sort_observations(observations)]


def unique_observation_count(observations: list[dict[str, Any]]) -> int:
    identities: set[tuple[str, str]] = set()
    for item in observations:
        fields = observation_fields(item)
        node_id = fields.get("node_id")
        observation_id = fields.get("observation_id")
        if (
            isinstance(node_id, str)
            and node_id
            and isinstance(observation_id, str)
            and observation_id
        ):
            identities.add((node_id, observation_id))
    return len(identities)


def _emission_kind_token(value: Any) -> str:
    if not isinstance(value, str):
        return "unknown"
    token = value.strip().lower()
    if token in {"start", "periodic", "end", "complete"}:
        return token
    return "unknown"


def _finite_nonnegative_ms(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def format_duration_ms(duration_ms: float) -> str:
    if duration_ms < 1000:
        return f"{duration_ms:.0f} ms"
    seconds = duration_ms / 1000.0
    if seconds < 60:
        return f"{duration_ms:.0f} ms ({seconds:.1f}s)"
    minutes = seconds / 60.0
    return f"{duration_ms:.0f} ms ({minutes:.1f} min)"


@dataclass
class DeviceObservationStats:
    node_id: str
    unique_observations: int = 0
    completed_observations: int = 0
    open_observations: int = 0
    report_count: int = 0
    shortest_completed_ms: float | None = None
    longest_completed_ms: float | None = None
    total_completed_ms: float = 0.0
    completed_with_duration: int = 0
    activity_start: datetime | None = None
    activity_end: datetime | None = None
    latest_activity: datetime | None = None
    quality_notes: list[str] = field(default_factory=list)

    @property
    def lifecycle_status(self) -> str:
        """Human lifecycle label from completed/open counts (not association status)."""
        if self.unique_observations <= 0:
            return "none"
        if self.open_observations == 0:
            return "all completed"
        if self.completed_observations == 0:
            return "all open"
        return (
            f"mixed ({self.completed_observations} completed, "
            f"{self.open_observations} open)"
        )


@dataclass
class ObservationLifecycleSummary:
    """Lifecycle stats over Hub retained observation reports.

    Unique observations are distinct ``(node_id, observation_id)`` identities
    present in the retained snapshot (START need not remain after prune/clear).
    Multiple PERIODIC/END reports for the same identity count once.
    Completed = retained END or COMPLETE. Open = identity present without a
    retained END/COMPLETE (status can be uncertain after history pruning).
    Completed durations use a numeric END/COMPLETE ``episode_duration_ms``
    only. JSON null is an unknown acoustic episode and is excluded. An omitted
    field is also excluded. Durations are never taken from promotion,
    generation, or Hub reception, and are never invented when START is absent.
    """

    devices: list[DeviceObservationStats]
    combined: DeviceObservationStats
    report_count: int
    oldest_report_event_time: datetime | None = None
    fetched_at: datetime | None = None
    quality_notes: list[str] = field(default_factory=list)


def summarize_observation_lifecycles(
    observations: list[dict[str, Any]],
    *,
    fetched_at: datetime | None = None,
) -> ObservationLifecycleSummary:
    """Aggregate per-device and combined observation lifecycle statistics."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    group_order: list[tuple[str, str]] = []
    quality_notes: list[str] = []
    skipped_missing_identity = 0
    oldest_report_event_time: datetime | None = None
    per_device: dict[str, DeviceObservationStats] = {}
    combined = DeviceObservationStats(node_id="ALL")
    combined.report_count = len(observations)

    def ensure_device(node_id: str) -> DeviceObservationStats:
        stats = per_device.get(node_id)
        if stats is None:
            stats = DeviceObservationStats(node_id=node_id)
            per_device[node_id] = stats
        return stats

    def record_activity(stats: DeviceObservationStats, stamp: datetime | None) -> None:
        if stamp is None:
            return
        if stats.activity_start is None or stamp < stats.activity_start:
            stats.activity_start = stamp
        if stats.activity_end is None or stamp > stats.activity_end:
            stats.activity_end = stamp
        if stats.latest_activity is None or stamp > stats.latest_activity:
            stats.latest_activity = stamp

    for item in observations:
        fields = observation_fields(item)
        event_stamp = observation_time(item)
        if event_stamp is not None and (
            oldest_report_event_time is None or event_stamp < oldest_report_event_time
        ):
            oldest_report_event_time = event_stamp
        node_id = fields.get("node_id")
        if isinstance(node_id, str) and node_id:
            # Report counts/activity come from retained reports, not observation aggregates.
            device = ensure_device(node_id)
            device.report_count += 1
            record_activity(device, event_stamp)
            record_activity(combined, event_stamp)
        observation_id = fields.get("observation_id")
        if not isinstance(node_id, str) or not node_id:
            skipped_missing_identity += 1
            continue
        if not isinstance(observation_id, str) or not observation_id:
            skipped_missing_identity += 1
            continue
        key = (node_id, observation_id)
        group = groups.get(key)
        if group is None:
            group = {
                "node_id": node_id,
                "observation_id": observation_id,
                "counts": {
                    "start": 0,
                    "periodic": 0,
                    "end": 0,
                    "complete": 0,
                    "unknown": 0,
                },
                "terminal_candidates": [],
            }
            groups[key] = group
            group_order.append(key)
        kind = _emission_kind_token(fields.get("emission_kind"))
        group["counts"][kind] += 1
        if kind in {"end", "complete"}:
            episode_state = fields.get("episode_state")
            if episode_state is None:
                raw_episode = fields.get("episode_duration_ms")
                episode_state = "known" if raw_episode is not None else "omitted"
            group["terminal_candidates"].append(
                {
                    "kind": kind,
                    "sequence": _valid_sequence_number(fields.get("sequence_number")),
                    "episode_duration_ms": (
                        _finite_nonnegative_ms(fields.get("episode_duration_ms"))
                        if episode_state == "known"
                        else None
                    ),
                    "episode_state": episode_state,
                    "event_time": event_stamp,
                }
            )

    if skipped_missing_identity:
        quality_notes.append(
            f"skipped {skipped_missing_identity} report(s) missing node_id "
            "or observation_id"
        )

    missing_start_count = 0
    duplicate_start_count = 0
    duplicate_end_count = 0
    missing_episode_ms_count = 0
    unknown_episode_ms_count = 0

    def pick_terminal_episode_ms(
        candidates: list[dict[str, Any]],
    ) -> tuple[float | None, str | None]:
        if not candidates:
            return None, None
        ranked = sorted(
            candidates,
            key=lambda row: (
                row["sequence"] is None,
                row["sequence"] if row["sequence"] is not None else -1,
                row["event_time"] is None,
                row["event_time"] or datetime.min.replace(tzinfo=UTC),
            ),
        )
        chosen = ranked[-1]
        return chosen["episode_duration_ms"], chosen.get("episode_state")

    for key in group_order:
        group = groups[key]
        counts = group["counts"]
        device = ensure_device(group["node_id"])
        has_start = counts["start"] > 0 or counts["complete"] > 0
        has_end = counts["end"] > 0 or counts["complete"] > 0
        if counts["start"] > 1:
            duplicate_start_count += 1
        if counts["end"] > 1 or (
            counts["end"] > 0 and counts["complete"] > 0
        ) or counts["complete"] > 1:
            duplicate_end_count += 1

        # Count every retained observation identity once, even when START was
        # pruned/cleared while PERIODIC/END remained.
        device.unique_observations += 1
        combined.unique_observations += 1
        if not has_start:
            missing_start_count += 1

        if has_end:
            device.completed_observations += 1
            combined.completed_observations += 1
            duration_ms, episode_state = pick_terminal_episode_ms(
                group["terminal_candidates"]
            )
            if duration_ms is None:
                if episode_state == "unknown":
                    unknown_episode_ms_count += 1
                else:
                    missing_episode_ms_count += 1
                continue
            device.completed_with_duration += 1
            combined.completed_with_duration += 1
            device.total_completed_ms += duration_ms
            combined.total_completed_ms += duration_ms
            if (
                device.shortest_completed_ms is None
                or duration_ms < device.shortest_completed_ms
            ):
                device.shortest_completed_ms = duration_ms
            if (
                device.longest_completed_ms is None
                or duration_ms > device.longest_completed_ms
            ):
                device.longest_completed_ms = duration_ms
            if (
                combined.shortest_completed_ms is None
                or duration_ms < combined.shortest_completed_ms
            ):
                combined.shortest_completed_ms = duration_ms
            if (
                combined.longest_completed_ms is None
                or duration_ms > combined.longest_completed_ms
            ):
                combined.longest_completed_ms = duration_ms
        else:
            device.open_observations += 1
            combined.open_observations += 1

    if missing_start_count:
        quality_notes.append(
            f"{missing_start_count} observation_id group(s) lack retained "
            "START/COMPLETE (incomplete retained history; still counted as unique)"
        )
    if duplicate_start_count:
        quality_notes.append(
            f"{duplicate_start_count} observation_id group(s) had duplicate START "
            "reports (counted once)"
        )
    if duplicate_end_count:
        quality_notes.append(
            f"{duplicate_end_count} observation_id group(s) had duplicate "
            "END/COMPLETE reports (duration taken from latest sequence)"
        )
    if missing_episode_ms_count:
        quality_notes.append(
            f"{missing_episode_ms_count} completed observation(s) lacked usable "
            "END/COMPLETE episode_duration_ms (excluded from duration stats)"
        )
    if unknown_episode_ms_count:
        quality_notes.append(
            f"{unknown_episode_ms_count} completed observation(s) stated "
            "episode_duration_ms as unknown (excluded from duration stats; "
            "not replaced by promotion or reception time)"
        )

    devices = [per_device[node_id] for node_id in sorted(per_device)]
    return ObservationLifecycleSummary(
        devices=devices,
        combined=combined,
        report_count=len(observations),
        oldest_report_event_time=oldest_report_event_time,
        fetched_at=fetched_at,
        quality_notes=quality_notes,
    )


def _duration_cell(stats: DeviceObservationStats, which: str) -> str:
    if which == "shortest":
        value = stats.shortest_completed_ms
    elif which == "longest":
        value = stats.longest_completed_ms
    else:
        value = stats.total_completed_ms if stats.completed_with_duration else None
    if value is None:
        return "n/a"
    return format_duration_ms(value)


def _pad_table_cell(value: str, width: int) -> str:
    return value.ljust(width)


def format_observation_lifecycle_summary(
    summary: ObservationLifecycleSummary,
    *,
    fetch_meta: dict[str, Any] | None = None,
) -> list[str]:
    combined = summary.combined
    lines = [
        "Observation lifecycle summary",
        (
            "  source: Hub /api/v1/observations retained history "
            "(frozen multi-page snapshot; not limited to this CLI session)"
        ),
        f"  oldest report: {format_local_datetime(summary.oldest_report_event_time)}",
        f"  fetched at:    {format_local_datetime(summary.fetched_at)}",
        f"  reports:       {summary.report_count}",
        f"  devices:       {len(summary.devices)}",
        f"  unique obs:    {combined.unique_observations}",
        f"  completed:     {combined.completed_observations}",
        f"  open:          {combined.open_observations}",
    ]
    if fetch_meta:
        snapshot_id = fetch_meta.get("snapshot_id")
        if snapshot_id is not None:
            lines.append(f"  hub_snapshot_id: {snapshot_id}")
        if fetch_meta.get("complete_snapshot") is False:
            warning = fetch_meta.get("completeness_warning") or (
                "snapshot may be incomplete versus Hub total_count"
            )
            lines.append(f"  warning: {warning}")
        dropped = fetch_meta.get("duplicate_delivery_dropped")
        if isinstance(dropped, int) and dropped > 0:
            lines.append(
                f"  note: dropped {dropped} duplicate "
                "(node_id, sequence_number) delivery(ies) while fetching"
            )

    rows: list[DeviceObservationStats] = [combined, *summary.devices]
    headers = (
        "Device",
        "Reports",
        "Unique",
        "Completed",
        "Open",
        "Shortest",
        "Longest",
        "Total",
    )
    table_rows = [
        (
            stats.node_id,
            str(stats.report_count),
            str(stats.unique_observations),
            str(stats.completed_observations),
            str(stats.open_observations),
            _duration_cell(stats, "shortest"),
            _duration_cell(stats, "longest"),
            _duration_cell(stats, "total"),
        )
        for stats in rows
    ]
    widths = [len(header) for header in headers]
    for row in table_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    lines.append("")
    lines.append(
        "  ".join(
            _pad_table_cell(header, widths[index])
            for index, header in enumerate(headers)
        )
    )
    lines.append(
        "  ".join("-" * widths[index] for index in range(len(headers)))
    )
    for row in table_rows:
        lines.append(
            "  ".join(
                _pad_table_cell(cell, widths[index])
                for index, cell in enumerate(row)
            )
        )
    lines.append("")
    lines.append(
        "Reports = retained MQTT/Hub reports for the device; "
        "Unique = distinct (node_id, observation_id); "
        "Completed = retained END or COMPLETE; "
        "Open = no retained END/COMPLETE (may be uncertain after prune); "
        "durations from a numeric END/COMPLETE episode_duration_ms. "
        "JSON null is an unknown acoustic episode and is excluded. "
        "Activity uses event_time_utc, the measurement-interval start, "
        "which is not report generation or Hub reception."
    )

    lines.append("")
    lines.append("Device activity")
    if not summary.devices:
        lines.append("  none")
    for stats in summary.devices:
        lines.append(f"  {stats.node_id}:")
        lines.append(f"    observations: {stats.unique_observations}")
        lines.append(f"    reports: {stats.report_count}")
        lines.append(
            "    activity: "
            f"{format_local_datetime(stats.activity_start)} to "
            f"{format_local_datetime(stats.activity_end)}"
        )
        lines.append(
            f"    latest activity: {format_local_datetime(stats.latest_activity)}"
        )
        lines.append(f"    lifecycle status: {stats.lifecycle_status}")

    notes = list(summary.quality_notes)
    if notes:
        lines.append("")
        lines.append("Data-quality notes")
        for note in notes:
            lines.append(f"  - {note}")
    return lines


def _datetime_to_utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat(timespec="seconds")


def device_observation_stats_to_dict(stats: DeviceObservationStats) -> dict[str, Any]:
    return {
        "node_id": stats.node_id,
        "report_count": stats.report_count,
        "unique_observations": stats.unique_observations,
        "completed_observations": stats.completed_observations,
        "open_observations": stats.open_observations,
        "shortest_completed_ms": stats.shortest_completed_ms,
        "longest_completed_ms": stats.longest_completed_ms,
        "total_completed_ms": (
            stats.total_completed_ms if stats.completed_with_duration else None
        ),
        "completed_with_duration": stats.completed_with_duration,
        "activity_start_utc": _datetime_to_utc_iso(stats.activity_start),
        "activity_end_utc": _datetime_to_utc_iso(stats.activity_end),
        "latest_activity_utc": _datetime_to_utc_iso(stats.latest_activity),
        "lifecycle_status": stats.lifecycle_status,
    }


def observation_lifecycle_summary_to_dict(
    summary: ObservationLifecycleSummary,
    *,
    fetch_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "report_count": summary.report_count,
        "device_count": len(summary.devices),
        "oldest_report_event_time_utc": _datetime_to_utc_iso(
            summary.oldest_report_event_time
        ),
        "fetched_at_utc": _datetime_to_utc_iso(summary.fetched_at),
        "combined": device_observation_stats_to_dict(summary.combined),
        "devices": [
            device_observation_stats_to_dict(device) for device in summary.devices
        ],
        "quality_notes": list(summary.quality_notes),
    }
    if fetch_meta:
        payload["hub_snapshot_id"] = fetch_meta.get("snapshot_id")
        payload["complete_snapshot"] = fetch_meta.get("complete_snapshot")
        if fetch_meta.get("completeness_warning"):
            payload["completeness_warning"] = fetch_meta.get("completeness_warning")
        dropped = fetch_meta.get("duplicate_delivery_dropped")
        if isinstance(dropped, int) and dropped > 0:
            payload["duplicate_delivery_dropped"] = dropped
    return payload


def format_observation_lifecycle_summary_json(
    summary: ObservationLifecycleSummary,
    *,
    fetch_meta: dict[str, Any] | None = None,
) -> str:
    return json.dumps(
        observation_lifecycle_summary_to_dict(summary, fetch_meta=fetch_meta),
        indent=2,
        ensure_ascii=False,
        sort_keys=True,
    )


def filter_observations(
    observations: list[dict[str, Any]],
    *,
    node_ids: set[str] | None = None,
    observation_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Client-side Node ID / Observation ID filters (same semantics as the web UI)."""
    node_filter = {item for item in (node_ids or set()) if item}
    observation_filter = {item for item in (observation_ids or set()) if item}
    if not node_filter and not observation_filter:
        return observations
    filtered: list[dict[str, Any]] = []
    for item in observations:
        fields = observation_fields(item)
        if node_filter:
            node_id = fields.get("node_id")
            if not isinstance(node_id, str) or node_id not in node_filter:
                continue
        if observation_filter:
            observation_id = fields.get("observation_id")
            if (
                not isinstance(observation_id, str)
                or observation_id not in observation_filter
            ):
                continue
        filtered.append(item)
    return filtered


def format_filter_status(
    *,
    node_ids: set[str] | None = None,
    observation_ids: set[str] | None = None,
    fetched_count: int,
    filtered_count: int,
    since: datetime | None = None,
    until: datetime | None = None,
    retained_time_span: tuple[datetime | None, datetime | None] | None = None,
    missing_event_time_count: int | None = None,
) -> list[str]:
    node_filter = sorted(item for item in (node_ids or set()) if item)
    observation_filter = sorted(item for item in (observation_ids or set()) if item)
    if not node_filter and not observation_filter and since is None and until is None:
        return []
    lines = [
        f"Filters applied (of {fetched_count} fetched reports → {filtered_count} match):"
    ]
    if node_filter:
        lines.append(f"  Node ID: {', '.join(node_filter)}")
    if observation_filter:
        lines.append(f"  Observation ID: {', '.join(observation_filter)}")
    if since is not None or until is not None:
        lower = since.isoformat().replace("+00:00", "Z") if since else "unbounded"
        upper = until.isoformat().replace("+00:00", "Z") if until else "unbounded"
        lines.append(f"  Event time (UTC, inclusive): {lower} to {upper}")
        if retained_time_span is not None:
            start, end = retained_time_span
            if start is None or end is None:
                span = "none (no matched report has a valid event_time_utc)"
            else:
                span = (
                    f"{start.isoformat().replace('+00:00', 'Z')} to "
                    f"{end.isoformat().replace('+00:00', 'Z')}"
                )
            lines.append(f"  Matched report event_time_utc span: {span}")
        if missing_event_time_count is not None:
            lines.append(
                "  Reports excluded for missing/invalid event_time_utc: "
                f"{missing_event_time_count}"
            )
        lines.append(
            "  Note: report-level time filtering can leave partial observation "
            "lifecycles and affect association/promotion."
        )
    return lines


def format_observations_json(observations: list[dict[str, Any]]) -> str:
    """Pretty-print filtered observation reports for AI/report feeds (web JSON panel)."""
    return json.dumps(
        sort_observations(observations),
        indent=2,
        ensure_ascii=False,
        default=str,
    )


def installation_distance_m(
    first: dict[str, Any],
    second: dict[str, Any],
) -> float | None:
    try:
        lat1 = math.radians(float(first["latitude"]))
        lon1 = math.radians(float(first["longitude"]))
        lat2 = math.radians(float(second["latitude"]))
        lon2 = math.radians(float(second["longitude"]))
    except (KeyError, TypeError, ValueError):
        return None
    if (
        not all(math.isfinite(value) for value in (lat1, lon1, lat2, lon2))
        or not -math.pi / 2 <= lat1 <= math.pi / 2
        or not -math.pi / 2 <= lat2 <= math.pi / 2
        or not -math.pi <= lon1 <= math.pi
        or not -math.pi <= lon2 <= math.pi
    ):
        return None
    lat_delta = lat2 - lat1
    lon_delta = lon2 - lon1
    haversine = (
        math.sin(lat_delta / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(lon_delta / 2) ** 2
    )
    central_angle = 2 * math.asin(math.sqrt(min(1.0, haversine)))
    return EARTH_RADIUS_M * central_angle


def format_installation(node_id: str, node: dict[str, Any] | None) -> str:
    if node is None:
        return f"{node_id}: node metadata unavailable"
    installation = node.get("installation")
    if installation is None:
        return f"{node_id}: installation not set"
    latitude = installation.get("latitude")
    longitude = installation.get("longitude")
    fields = []
    if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
        fields.append(f"lat/lon={latitude:.6f},{longitude:.6f}")
    else:
        fields.append("lat/lon unavailable")
    for key, label in (
        ("height_m", "mount height"),
        ("mount_type", "mount"),
        ("environment", "environment"),
        ("orientation_deg", "orientation"),
    ):
        value = installation.get(key)
        if value is not None:
            suffix = (
                "m"
                if key == "height_m"
                else (" deg" if key == "orientation_deg" else "")
            )
            fields.append(f"{label}={value}{suffix}")
    return f"{node_id}: " + ", ".join(fields)


def association_range_note(
    first_id: str,
    second_id: str,
    distance_m: float,
    *,
    max_association_distance_m: float,
    allow_long_range_sim_ears: bool,
) -> str:
    limit = f"{max_association_distance_m:g}m"
    if distance_m <= max_association_distance_m:
        return f"≤{limit}"
    both_sim = is_sim_ear(first_id) and is_sim_ear(second_id)
    if both_sim and allow_long_range_sim_ears:
        return f">{limit}, SIM eligible"
    return f">{limit}"


def report_site_distances(
    observations: list[dict[str, Any]],
    nodes: dict[str, dict[str, Any]],
    *,
    max_association_distance_m: float = DEFAULT_MAX_ASSOCIATION_DISTANCE_M,
    allow_long_range_sim_ears: bool = False,
) -> list[str]:
    node_ids = sorted(
        {
            nid
            for item in observations
            for nid in [observation_fields(item).get("node_id")]
            if isinstance(nid, str)
        }
    )
    if len(node_ids) < 2:
        return []

    lines = [
        "Ear installation distances (site context only; not source associations):"
    ]
    for first_id, second_id in combinations(node_ids, 2):
        first_node = nodes.get(first_id)
        second_node = nodes.get(second_id)
        first_installation = first_node.get("installation") if first_node else None
        second_installation = second_node.get("installation") if second_node else None
        if not isinstance(first_installation, dict) or not isinstance(
            second_installation, dict
        ):
            missing = [
                node_id
                for node_id, installation in (
                    (first_id, first_installation),
                    (second_id, second_installation),
                )
                if not isinstance(installation, dict)
            ]
            lines.append(
                f"      {first_id} ↔ {second_id}: distance unavailable "
                f"(installation missing for {', '.join(missing)})"
            )
            continue
        distance = installation_distance_m(first_installation, second_installation)
        if distance is None:
            lines.append(
                f"      {first_id} ↔ {second_id}: invalid installation coordinates"
            )
            continue
        note = association_range_note(
            first_id,
            second_id,
            distance,
            max_association_distance_m=max_association_distance_m,
            allow_long_range_sim_ears=allow_long_range_sim_ears,
        )
        lines.append(f"      {first_id} ↔ {second_id}: {distance:.0f}m ({note})")
    return lines


def proposed_event_groups(
    observations: list[dict[str, Any]],
    event_gap_seconds: float,
) -> list[tuple[list[dict[str, Any]], str]]:
    ordered = sort_observations(observations)
    events: list[tuple[list[dict[str, Any]], str]] = []
    current: list[dict[str, Any]] = []
    previous_end: datetime | None = None

    for observation in ordered:
        start = observation_time(observation)
        if start is None:
            if current:
                events.append((current, "timestamp unavailable; kept separate"))
                current = []
            events.append(([observation], "timestamp unavailable; kept separate"))
            previous_end = None
            continue

        if previous_end is not None:
            gap_seconds = (start - previous_end).total_seconds()
            if gap_seconds > event_gap_seconds:
                events.append(
                    (
                        current,
                        f"gap {gap_seconds:.1f}s exceeds {event_gap_seconds:g}s window",
                    )
                )
                current = []
            elif current and gap_seconds < 0:
                reason = f"overlap {abs(gap_seconds):.1f}s within {event_gap_seconds:g}s window"
            else:
                reason = f"gap {max(gap_seconds, 0):.1f}s within {event_gap_seconds:g}s window"
        else:
            reason = "first observation in candidate group"

        current.append(observation)
        duration_ms = observation_fields(observation).get("duration_ms", 0)
        if (
            not isinstance(duration_ms, (int, float))
            or isinstance(duration_ms, bool)
            or not math.isfinite(duration_ms)
        ):
            duration_ms = 0
        previous_end = start + timedelta(milliseconds=max(duration_ms, 0))

    if current:
        events.append((current, reason))
    return events


def format_observation(observation: dict[str, Any]) -> str:
    fields = observation_fields(observation)
    observation_id = fields.get("observation_id", "unknown-id")
    node_id = fields.get("node_id", "unknown-node")
    parsed_event_time = observation_time(observation)
    event_time = (
        format_local_datetime(parsed_event_time)
        if parsed_event_time is not None
        else fields.get("event_time_utc", "unknown-time")
    )
    details = [f"{fields.get('emission_kind', 'unknown')} seq={fields.get('sequence_number')}"]
    assessment = fields.get("assessment")
    if isinstance(assessment, dict) and isinstance(assessment.get("path"), list):
        path = [str(node.get("id")) for node in assessment["path"] if isinstance(node, dict)]
        details.append("assessment=" + " > ".join(path))
    evidence = fields.get("evidence")
    if isinstance(evidence, dict) and evidence.get("schema") == "ear_ev_v2":
        admission = evidence.get("admission")
        if isinstance(admission, dict):
            details.append(
                f"Candidate {admission.get('candidate_id')} offsets "
                f"first {admission.get('first_evidence_start_ms')} "
                f"created {admission.get('created_ms')} "
                f"last {admission.get('last_evidence_end_ms')} "
                f"promoted {admission.get('promoted_ms')} ms "
                "from START event_time"
            )
    if isinstance(observation.get("context"), dict):
        details.append(
            "acoustic start "
            + acoustic_start_label(
                str(fields.get("acoustic_start_state") or "omitted"),
                fields.get("acoustic_start_utc"),
            )
        )
        details.append(
            "episode "
            + episode_label(
                str(fields.get("episode_state") or "omitted"),
                fields.get("episode_duration_ms"),
            )
        )
        generated = fields.get("report_generated_time_utc")
        if isinstance(generated, str) and generated:
            details.append(f"generated {generated}")
    if isinstance(evidence, dict):
        for coverage in evidence.get("coverage") or []:
            if isinstance(coverage, dict):
                details.append(f"{coverage.get('producer')} {coverage.get('scope')} {coverage.get('status')}")
    classification = fields.get("classification")
    if isinstance(classification, dict):
        source_family = classification.get("source_family")
        confidence = classification.get("confidence")
        if isinstance(source_family, str):
            classification_detail = f"classification={source_family}"
            if isinstance(confidence, (int, float)) and not isinstance(
                confidence, bool
            ):
                classification_detail += f" (confidence={confidence:g})"
            details.append(classification_detail)

    bearing = fields.get("bearing")
    if isinstance(bearing, dict) and isinstance(bearing.get("deg"), (int, float)):
        bearing_detail = f"node-relative bearing={bearing['deg']} deg"
        confidence = bearing.get("confidence")
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
            bearing_detail += f" (confidence={confidence:g})"
        details.append(bearing_detail)

    signal = fields.get("signal_level_dbfs")
    if isinstance(signal, (int, float)):
        details.append(f"level={signal} dBFS")
    suffix = f"; {', '.join(details)}" if details else ""
    return f"{event_time}: {observation_id} from {node_id}{suffix}"


def _valid_sequence_number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def sequence_gap_count(sequences: list[int]) -> int:
    """Count missing integers between distinct sorted sequence numbers."""
    if len(sequences) < 2:
        return 0
    uniq = sorted(set(sequences))
    missing = 0
    for earlier, later in pairwise(uniq):
        missing += later - earlier - 1
    return missing


def summarize_episode_observation_groups(
    episode: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group episode reports by observation_id in first-seen order."""
    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in episode:
        fields = observation_fields(item)
        raw_id = fields.get("observation_id")
        observation_id = (
            str(raw_id) if raw_id is not None and raw_id != "" else "unknown-id"
        )
        group = groups.get(observation_id)
        if group is None:
            group = {
                "observation_id": observation_id,
                "reports": [],
                "emission_counts": {
                    "start": 0,
                    "periodic": 0,
                    "end": 0,
                    "complete": 0,
                    "unknown": 0,
                },
                "sequences": [],
            }
            groups[observation_id] = group
            order.append(observation_id)
        group["reports"].append(item)
        kind = fields.get("emission_kind")
        if isinstance(kind, str) and kind.lower() in group["emission_counts"]:
            group["emission_counts"][kind.lower()] += 1
        else:
            group["emission_counts"]["unknown"] += 1
        sequence = _valid_sequence_number(fields.get("sequence_number"))
        if sequence is not None:
            group["sequences"].append(sequence)
    return [groups[observation_id] for observation_id in order]


def format_episode_observation_summaries(
    episode: list[dict[str, Any]],
) -> list[str]:
    """Presentation lines summarizing unique observation_ids inside an episode."""
    groups = summarize_episode_observation_groups(episode)
    unique_label = "observation" if len(groups) == 1 else "observations"
    lines = [f"    observations: {len(groups)} unique {unique_label}"]
    for group in groups:
        counts = group["emission_counts"]
        sequences = group["sequences"]
        lines.append(f"    Observation {group['observation_id']}")
        lines.append(f"      reports: {len(group['reports'])}")
        emission_line = (
            "      emissions: "
            f"START={counts['start']} "
            f"PERIODIC={counts['periodic']} "
            f"END={counts['end']} "
            f"COMPLETE={counts['complete']}"
        )
        if counts["unknown"]:
            emission_line += f" unknown={counts['unknown']}"
        lines.append(emission_line)
        if sequences:
            first_seq = min(sequences)
            last_seq = max(sequences)
            lines.append(f"      sequence: {first_seq}–{last_seq}")
            lines.append(f"      sequence gaps: {sequence_gap_count(sequences)}")
        else:
            lines.append("      sequence: n/a")
            lines.append("      sequence gaps: n/a")
        known_times = [
            stamp
            for item in group["reports"]
            for stamp in [observation_time(item)]
            if stamp is not None
        ]
        if known_times:
            lines.append(
                "      time: "
                f"{format_local_datetime(min(known_times))} to "
                f"{format_local_datetime(max(known_times))}"
            )
    return lines


def build_assembled_observations(
    observations: list[dict[str, Any]],
    nodes: dict[str, dict[str, Any]] | None = None,
) -> list[AssembledObservation]:
    return assemble_observations(
        observations,
        nodes,
        observation_fields=observation_fields,
        observation_time=observation_time,
        sequence_gap_count=sequence_gap_count,
        sort_observations=sort_observations,
    )


def run_cross_ear_correlation(
    observations: list[dict[str, Any]],
    nodes: dict[str, dict[str, Any]] | None = None,
    *,
    association_temporal_gap_seconds: float = DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS,
    max_association_distance_m: float = DEFAULT_MAX_ASSOCIATION_DISTANCE_M,
    allow_long_range_sim_ears: bool = False,
    min_ears_for_event: int = DEFAULT_MIN_EARS_FOR_EVENT,
    min_promote_score: int = DEFAULT_MIN_PROMOTE_SCORE,
) -> CorrelationResult:
    assembled = build_assembled_observations(observations, nodes)
    return correlate_cross_ear_events(
        assembled,
        nodes,
        association_temporal_gap_seconds=association_temporal_gap_seconds,
        max_association_distance_m=max_association_distance_m,
        allow_long_range_sim_ears=allow_long_range_sim_ears,
        min_ears_for_event=min_ears_for_event,
        min_promote_score=min_promote_score,
        installation_distance_m=installation_distance_m,
        is_sim_ear=is_sim_ear,
    )


def _score_breakdown_text(breakdown: dict[str, int] | None) -> str:
    if not breakdown:
        return "(no score components)"
    parts = [
        f"{key}={breakdown[key]}"
        for key in ("ear_diversity", "temporal", "bearing", "acoustic")
        if key in breakdown
    ]
    for key in sorted(breakdown):
        if key in {"ear_diversity", "temporal", "bearing", "acoustic"}:
            continue
        parts.append(f"{key}={breakdown[key]}")
    return "(" + ", ".join(parts) + ")" if parts else "(no score components)"


def _member_bearing_count(members: list[AssembledObservation]) -> int:
    return sum(
        1
        for member in members
        if member.bearing_deg is not None or member.bearing_samples
    )


_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_INTERNAL_ID_RE = re.compile(r"\b(?:event|cand)-[0-9a-f]+\b", re.IGNORECASE)


def _strip_internal_ids(text: str) -> str:
    """Remove observation UUIDs and internal event/candidate ids from brief text."""
    cleaned = _UUID_RE.sub("<id>", text)
    cleaned = _INTERNAL_ID_RE.sub("<id>", cleaned)
    # "joined <id> from EAR-001" / "created from <id> (EAR-001) + <id> (EAR-002)"
    cleaned = re.sub(
        r"\b(?:joined|created from)\s+\S+(?:\s+\([^)]+\))?"
        r"(?:\s*\+\s*\S+(?:\s+\([^)]+\))?)?",
        lambda match: (
            "joined an Observation"
            if match.group(0).startswith("joined")
            else "seeded from Observations"
        ),
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ;,")
    return cleaned


def _summarize_association_evidence(
    evidence_notes: list[str],
    score_breakdown: dict[str, int] | None,
) -> list[str]:
    """Human-readable association evidence without UUIDs / internal object ids."""
    breakdown = dict(score_breakdown or {})
    temporal_bits: list[str] = []
    site_bits: list[str] = []
    bearing_bits: list[str] = []
    acoustic_bits: list[str] = []
    membership_bits: list[str] = []
    promotion_bits: list[str] = []

    expanded_notes: list[str] = []
    for raw in evidence_notes:
        note = raw.strip()
        if not note:
            continue
        # Pairwise evidence is often one semicolon-joined reason string.
        parts = [part.strip() for part in note.split(";") if part.strip()]
        expanded_notes.extend(parts if parts else [note])

    for note in expanded_notes:
        lower = note.lower()
        if lower.startswith(("created from", "joined ")):
            if lower.startswith("created from"):
                membership_bits.append("seeded from a compatible Ear pair")
            elif "post-promotion" in lower:
                membership_bits.append(
                    "accepted an additional Ear after Event promotion"
                )
            else:
                membership_bits.append("accepted an additional Ear into membership")
            continue
        if "promotion withheld" in lower:
            promotion_bits.append(_strip_internal_ids(note))
            continue
        cleaned = _strip_internal_ids(note)
        if not cleaned:
            continue
        if any(
            token in lower
            for token in ("interval", "overlap", "gap", "temporal")
        ):
            temporal_bits.append(cleaned)
        elif "site distance" in lower or "installation" in lower:
            site_bits.append(cleaned)
        elif "bearing" in lower:
            bearing_bits.append(cleaned)
        elif "acoustic" in lower or "source_family" in lower:
            acoustic_bits.append(cleaned)
        else:
            # Keep unclassified technical evidence without ids.
            membership_bits.append(cleaned)

    def first_unique(items: list[str]) -> str | None:
        seen: set[str] = set()
        for item in items:
            key = item.lower()
            if key in seen:
                continue
            seen.add(key)
            return item
        return None

    lines: list[str] = []
    temporal = first_unique(temporal_bits)
    if temporal:
        lines.append(
            f"Temporal: {temporal} "
            f"(score +{breakdown.get('temporal', 0)})"
        )
    elif "temporal" in breakdown:
        lines.append(
            f"Temporal: no explicit note recorded "
            f"(score +{breakdown.get('temporal', 0)})"
        )

    site = first_unique(site_bits)
    if site:
        site_text = re.sub(
            r"^site distance\s+", "", site, flags=re.IGNORECASE
        )
        lines.append(f"Site distance: {site_text}")
    bearing = first_unique(bearing_bits)
    if bearing:
        bearing_text = re.sub(r"^bearings?\s+", "", bearing, flags=re.IGNORECASE)
        lines.append(
            f"Bearing: {bearing_text} "
            f"(score +{breakdown.get('bearing', 0)})"
        )
    elif "bearing" in breakdown:
        lines.append(
            f"Bearing: no explicit note recorded "
            f"(score +{breakdown.get('bearing', 0)})"
        )
    acoustic = first_unique(acoustic_bits)
    if acoustic:
        acoustic_text = re.sub(
            r"^acoustic\s+", "", acoustic, flags=re.IGNORECASE
        )
        lines.append(
            f"Acoustic: {acoustic_text} "
            f"(score +{breakdown.get('acoustic', 0)})"
        )
    elif "acoustic" in breakdown:
        lines.append(
            f"Acoustic: abstained / not scored "
            f"(score +{breakdown.get('acoustic', 0)})"
        )
    if "ear_diversity" in breakdown:
        lines.append(
            f"Ear diversity: score +{breakdown.get('ear_diversity', 0)}"
        )
    membership = first_unique(membership_bits)
    if membership:
        lines.append(f"Membership: {membership}")
    for item in promotion_bits:
        lines.append(f"Promotion: {_strip_internal_ids(item)}")
    if not lines:
        lines.append("none recorded")
    return lines


def _localization_principal_reason(
    localization,
    *,
    bearing_count: int = 0,
    observation_count: int = 0,
) -> str:
    """Actual technical reason a position is unavailable (never architectural prose)."""
    if localization is not None and (
        localization.latitude is not None and localization.longitude is not None
    ):
        return "n/a"
    if observation_count > 0 and bearing_count <= 0:
        return (
            f"no bearings available on {observation_count} Observation(s); "
            "cannot form LOB intersections"
        )
    if observation_count > 0 and bearing_count == 1:
        return (
            "only 1 Observation has a bearing; "
            "need bearings from ≥2 Ears for intersection geometry"
        )
    if localization is None:
        if observation_count <= 0:
            return "no Observations available for localization"
        return "no localization result was produced for this association item"
    if localization.details.get("position_withheld"):
        for note in localization.quality_notes:
            text = note.strip()
            if text:
                return text
        return (
            "position withheld: geometry or multi-ray evidence insufficient "
            "for a defensible estimate"
        )
    for note in localization.quality_notes:
        text = note.strip()
        if text:
            return text
    epoch_reason = localization.details.get("epoch_evaluation_unavailable_reason")
    if isinstance(epoch_reason, str) and epoch_reason.strip():
        return epoch_reason.strip()
    forward_pairs = sum(
        1
        for pair in localization.pairs
        if getattr(pair, "intersection_status", None) == "forward_intersection"
    )
    if forward_pairs < 1:
        return "no forward LOB intersections among member bearings"
    return f"localization status={localization.status}; no further reason recorded"


def _localization_geometry_sufficiency(
    localization,
    *,
    bearing_count: int = 0,
) -> str:
    if bearing_count <= 0:
        return "insufficient (no bearings)"
    if bearing_count < 2:
        return "insufficient (<2 bearings)"
    if localization is None:
        return "unavailable"
    forward_pairs = sum(
        1
        for pair in localization.pairs
        if getattr(pair, "intersection_status", None) == "forward_intersection"
    )
    contributors = len(localization.contributing_ears or [])
    if localization.status == "useful":
        return (
            f"sufficient for status=useful "
            f"(contributors={contributors}, forward_pairs={forward_pairs})"
        )
    if localization.status == "weak":
        return (
            f"limited/weak "
            f"(contributors={contributors}, forward_pairs={forward_pairs})"
        )
    if localization.details.get("position_withheld"):
        return "insufficient (position withheld)"
    if contributors < 2:
        return (
            f"insufficient "
            f"(bearings={bearing_count}, contributors={contributors})"
        )
    if forward_pairs < 1:
        return (
            f"insufficient (no forward intersection pairs; "
            f"bearings={bearing_count}, contributors={contributors})"
        )
    return (
        f"insufficient for a useful fix "
        f"(contributors={contributors}, forward_pairs={forward_pairs})"
    )


def _format_brief_association_membership(
    *,
    label: str,
    ear_ids: list[str],
    observation_count: int,
    score: int,
    score_breakdown: dict[str, int],
    qualitative_uncertainty: str,
    evidence_notes: list[str],
) -> list[str]:
    lines = [
        (
            f"    {label}: {len(ear_ids)} Ear(s) "
            f"({', '.join(ear_ids) if ear_ids else 'none'}); "
            f"observations={observation_count}; "
            f"association score={score} {_score_breakdown_text(score_breakdown)}; "
            f"association uncertainty={qualitative_uncertainty}"
        ),
    ]
    evidence = _summarize_association_evidence(evidence_notes, score_breakdown)
    lines.append("      association evidence:")
    for note in evidence:
        lines.append(f"        - {note}")
    return lines


def _format_brief_localization_item(
    *,
    label: str,
    members: list[AssembledObservation],
    localization,
) -> list[str]:
    observation_count = len(members)
    bearing_count = _member_bearing_count(members)
    lines = [
        f"    {label}:",
        (
            f"      bearings available: {bearing_count}/"
            f"{observation_count} Observation(s)"
        ),
    ]
    if localization is None:
        lines.append("      localization status: unavailable")
        lines.append("      estimated position: unavailable")
        lines.append(
            "      reason: "
            + _localization_principal_reason(
                None,
                bearing_count=bearing_count,
                observation_count=observation_count,
            )
        )
        lines.append(
            "      geometry: "
            + _localization_geometry_sufficiency(
                None, bearing_count=bearing_count
            )
        )
        return lines
    lines.append(f"      localization status: {localization.status}")
    if localization.latitude is not None and localization.longitude is not None:
        lines.append(
            f"      estimated position: {localization.latitude:.6f},"
            f"{localization.longitude:.6f}"
        )
        lines.append("      reason: n/a (position available)")
    else:
        lines.append("      estimated position: unavailable")
        lines.append(
            "      reason: "
            + _localization_principal_reason(
                localization,
                bearing_count=bearing_count,
                observation_count=observation_count,
            )
        )
    lines.append(
        "      geometry: "
        + _localization_geometry_sufficiency(
            localization, bearing_count=bearing_count
        )
    )
    return lines


def _collect_activity_episodes(
    observations: list[dict[str, Any]],
    event_gap_seconds: float,
) -> list[dict[str, Any]]:
    """Build per-Ear activity episode descriptors (list keeps these ungrouped)."""
    parse_positive_interval(event_gap_seconds)
    observations_by_ear: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in observations:
        node_id = observation_fields(item).get("node_id")
        if isinstance(node_id, str) and node_id:
            observations_by_ear[node_id].append(item)

    episodes: list[dict[str, Any]] = []
    for node_id, ear_observations in sorted(observations_by_ear.items()):
        for episode, reason in proposed_event_groups(
            ear_observations, event_gap_seconds
        ):
            episode_times = [observation_time(item) for item in episode]
            known_times = [item for item in episode_times if item is not None]
            start = min(known_times) if known_times else None
            end = None
            if known_times:
                last_observation = max(
                    episode,
                    key=lambda item: (
                        observation_time(item)
                        or datetime.min.replace(tzinfo=UTC)
                    ),
                )
                last_time = observation_time(last_observation)
                duration_ms = observation_fields(last_observation).get(
                    "duration_ms", 0
                )
                if (
                    not isinstance(duration_ms, (int, float))
                    or isinstance(duration_ms, bool)
                    or not math.isfinite(duration_ms)
                ):
                    duration_ms = 0
                if last_time is not None:
                    end = last_time + timedelta(milliseconds=max(duration_ms, 0))
            unique_obs = unique_observation_count(episode)
            episodes.append(
                {
                    "node_id": node_id,
                    "report_count": len(episode),
                    "unique_observations": unique_obs,
                    "start": start,
                    "end": end,
                    "reason": reason,
                }
            )
    return episodes


def _intervals_overlap(
    start_a: datetime | None,
    end_a: datetime | None,
    start_b: datetime | None,
    end_b: datetime | None,
) -> bool:
    if start_a is None or end_a is None or start_b is None or end_b is None:
        return False
    return start_a <= end_b and start_b <= end_a


def _group_activity_windows(
    episodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Presentation-only merge of temporally overlapping per-EAR episodes.

    These windows are not Events and do not imply shared-source identity.
    """
    dated = [item for item in episodes if item.get("start") and item.get("end")]
    undated = [item for item in episodes if item not in dated]
    dated_sorted = sorted(
        dated,
        key=lambda item: (
            item["start"],
            item["end"],
            item.get("node_id") or "",
        ),
    )
    windows: list[dict[str, Any]] = []
    for episode in dated_sorted:
        merged_into = None
        for window in windows:
            if _intervals_overlap(
                window["start"],
                window["end"],
                episode["start"],
                episode["end"],
            ):
                merged_into = window
                break
        if merged_into is None:
            windows.append(
                {
                    "start": episode["start"],
                    "end": episode["end"],
                    "ear_ids": {episode["node_id"]},
                    "report_count": int(episode["report_count"]),
                    "unique_observations": int(episode["unique_observations"]),
                }
            )
            continue
        merged_into["start"] = min(merged_into["start"], episode["start"])
        merged_into["end"] = max(merged_into["end"], episode["end"])
        merged_into["ear_ids"].add(episode["node_id"])
        merged_into["report_count"] += int(episode["report_count"])
        merged_into["unique_observations"] += int(episode["unique_observations"])

    # Episodes without usable timestamps stay as singleton windows.
    for episode in undated:
        windows.append(
            {
                "start": episode.get("start"),
                "end": episode.get("end"),
                "ear_ids": {episode["node_id"]},
                "report_count": int(episode["report_count"]),
                "unique_observations": int(episode["unique_observations"]),
            }
        )

    normalized: list[dict[str, Any]] = []
    for window in windows:
        normalized.append(
            {
                "start": window["start"],
                "end": window["end"],
                "ear_ids": sorted(window["ear_ids"]),
                "report_count": window["report_count"],
                "unique_observations": window["unique_observations"],
            }
        )
    normalized.sort(
        key=lambda item: (
            item["start"] is None,
            item["start"] or datetime.max.replace(tzinfo=UTC),
            item["end"] or datetime.max.replace(tzinfo=UTC),
            ",".join(item["ear_ids"]),
        )
    )
    return normalized


def _association_evidence_headline(
    evidence_notes: list[str],
    score_breakdown: dict[str, int] | None,
) -> str:
    """Complete association-evidence summary for Key findings (no ids).

    Covers temporal, ear diversity, site-distance constraint, bearing, and
    acoustic abstention so promotion is not mistaken for source identification
    or bearing support.
    """
    breakdown = dict(score_breakdown or {})
    parts = _summarize_association_evidence(evidence_notes, breakdown)
    by_prefix: dict[str, str] = {}
    for part in parts:
        for prefix in (
            "Temporal:",
            "Site distance:",
            "Bearing:",
            "Acoustic:",
            "Ear diversity:",
        ):
            if part.startswith(prefix):
                by_prefix[prefix] = part
                break

    def _compact_score(text: str) -> str:
        return re.sub(r"\(score \+(\d+)\)", r"(+\1)", text)

    bits: list[str] = []
    temporal_pts = int(breakdown.get("temporal", 0))
    if "Temporal:" in by_prefix:
        bits.append(_compact_score(by_prefix["Temporal:"]))
    else:
        bits.append(f"Temporal overlap (+{temporal_pts})")

    ear_pts = int(breakdown.get("ear_diversity", 0))
    bits.append(f"Ear diversity (+{ear_pts})")

    if "Site distance:" in by_prefix:
        site_text = by_prefix["Site distance:"].removeprefix("Site distance:").strip()
        bits.append(
            f"Site distance {site_text} (association constraint satisfied)"
        )
    else:
        bits.append("Site distance: not recorded in association evidence")

    bearing_pts = int(breakdown.get("bearing", 0))
    bearing_note = by_prefix.get("Bearing:", "")
    bearing_lower = bearing_note.lower()
    if (
        bearing_pts <= 0
        or "missing" in bearing_lower
        or "unavailable" in bearing_lower
    ):
        bits.append(
            f"Bearing unavailable (+{bearing_pts}; "
            "not used as association support)"
        )
    elif bearing_note:
        bits.append(_compact_score(bearing_note))
    else:
        bits.append(f"Bearing (+{bearing_pts})")

    acoustic_pts = int(breakdown.get("acoustic", 0))
    acoustic_note = by_prefix.get("Acoustic:", "")
    if acoustic_pts <= 0 or "abstain" in acoustic_note.lower():
        bits.append(
            f"Acoustic association abstained (+{acoustic_pts}; "
            "scenario/unverified source_family not used for association scoring)"
        )
    elif acoustic_note:
        bits.append(_compact_score(acoustic_note))
    else:
        bits.append(f"Acoustic (+{acoustic_pts})")

    return "; ".join(bits)


def _format_per_ear_activity_episodes(
    reports: list[dict[str, Any]],
    episodes: list[dict[str, Any]],
) -> list[str]:
    episodes_by_ear: dict[str, list[dict[str, Any]]] = defaultdict(list)
    reports_by_ear: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in episodes:
        episodes_by_ear[episode["node_id"]].append(episode)
    for report in reports:
        node_id = observation_fields(report).get("node_id")
        if isinstance(node_id, str) and node_id:
            reports_by_ear[node_id].append(report)

    lines = ["  Per-Ear activity episodes (not Events):"]
    if not episodes_by_ear:
        lines.append("    none")
        return lines
    for node_id, ear_episodes in sorted(episodes_by_ear.items()):
        starts = [item["start"] for item in ear_episodes if item["start"] is not None]
        ends = [item["end"] for item in ear_episodes if item["end"] is not None]
        span = (
            f"{format_local_datetime(min(starts))} to "
            f"{format_local_datetime(max(ends))}"
            if starts and ends
            else "unknown"
        )
        ear_reports = reports_by_ear[node_id]
        lines.append(
            f"    {node_id}: {len(ear_episodes)} episode(s); "
            f"{unique_observation_count(ear_reports)} unique observation(s); "
            f"{len(ear_reports)} report(s); activity span={span}"
        )
        for index, episode in enumerate(ear_episodes, start=1):
            lines.append(
                f"      Episode {index}: "
                f"{episode['unique_observations']} observation(s), "
                f"{episode['report_count']} report(s); "
                f"{format_local_datetime(episode['start'])} to "
                f"{format_local_datetime(episode['end'])}; "
                f"{_strip_internal_ids(episode['reason'])}"
            )
    return lines


def format_brief_report(
    snapshot: AnalysisSnapshot,
    correlation: CorrelationResult | None,
    *,
    lifecycle: ObservationLifecycleSummary | None = None,
    include_per_ear_episodes: bool = False,
    compact_summary_lines: list[str] | None = None,
) -> list[str]:
    """Analytical findings presentation (intermediate between summary and list)."""
    config = snapshot.config
    fetch_meta = snapshot.fetch_meta or {}
    lifecycle = lifecycle or summarize_observation_lifecycles(snapshot.reports)
    complete = bool(fetch_meta.get("complete_snapshot"))
    fetch_note = (
        "complete snapshot"
        if complete
        else "page/incomplete snapshot (prefer complete snapshot)"
    )
    if snapshot.snapshot_id is not None:
        fetch_note += f"; hub_snapshot_id={snapshot.snapshot_id}"

    compact_map_output = compact_summary_lines is not None
    lines = list(compact_summary_lines) if compact_summary_lines is not None else [
        (
            f"Cross-EAR brief analysis at "
            f"{format_local_datetime(datetime.now(tz=UTC))} (Europe/Stockholm)"
        ),
        (
            "Script-local experimental analysis over Hub retained reports; "
            "not Hub-persisted Events. Ground truth ignored."
        ),
        f"Observation reports: {lifecycle.report_count} ({fetch_note})",
        f"Unique observations: {lifecycle.combined.unique_observations}",
        f"Devices: {len(lifecycle.devices)}",
    ]
    if snapshot.filter_status_lines and not compact_map_output:
        lines.extend(snapshot.filter_status_lines)
    if fetch_meta.get("complete_snapshot") is False:
        warning = fetch_meta.get("completeness_warning") or (
            "snapshot may be incomplete versus Hub total_count"
        )
        lines.append(f"Warning: {warning}")

    # A. Activity overview — presentation windows only (not Events).
    lines.append("")
    lines.append("A. Activity overview")
    lines.append(
        "  Cross-EAR activity windows group temporally overlapping per-EAR "
        f"episodes (episode silence gap {config.event_gap_seconds:g}s). "
        "Only windows with ≥2 distinct EARs are shown. "
        "Windows are not Events and do not imply a shared acoustic source."
    )
    episodes = _collect_activity_episodes(
        snapshot.reports, config.event_gap_seconds
    )
    if include_per_ear_episodes:
        lines.extend(_format_per_ear_activity_episodes(snapshot.reports, episodes))
    windows = _group_activity_windows(episodes)
    # Presentation filter only: keep original window indices, hide single-EAR
    # windows. Underlying episodes/analysis still include every EAR.
    cross_ear_windows = [
        (index, window)
        for index, window in enumerate(windows, start=1)
        if len(window.get("ear_ids") or []) >= 2
    ]
    if not cross_ear_windows:
        lines.append("    none (no multi-EAR activity windows)")
    else:
        for index, window in cross_ear_windows:
            start_text = format_local_datetime(window["start"])
            end_text = format_local_datetime(window["end"])
            ears = ", ".join(window["ear_ids"]) if window["ear_ids"] else "none"
            lines.append(
                f"    Window W{index}: {start_text} to {end_text}; "
                f"EARs={ears}; "
                f"observations={window['unique_observations']}; "
                f"reports={window['report_count']}"
            )

    open_candidates: list[Any] = []
    promoted_events: list[Any] = []
    unresolved: list[Any] = []
    rejected: list[Any] = []

    # B. Event association
    lines.append("")
    lines.append("B. Event association")
    lines.append(
        "  Script-local membership only (not Hub-persisted Events). "
        "Source identification is not claimed from association alone."
    )
    if not config.include_cross_ear_correlation:
        lines.append("  Cross-EAR correlation omitted (--no-cross-ear-correlation).")
    elif correlation is None:
        lines.append("  Cross-EAR correlation result: unavailable")
    else:
        open_candidates = [
            item for item in correlation.candidates if item.status == "EventCandidate"
        ]
        promoted_events = list(correlation.events)
        unresolved = list(getattr(correlation, "unresolved", None) or [])
        rejected = list(correlation.rejected)
        params = correlation.parameters
        lines.append(
            "  parameters: "
            f"association_gap={params['association_temporal_gap_seconds']:g}s, "
            f"association_radius={params['max_association_distance_m']:g}m, "
            f"min_ears_for_event={params['min_ears_for_event']}, "
            f"min_promote_score={params['min_promote_score']}"
        )
        lines.append(f"  Events (promoted): {len(promoted_events)}")
        if not promoted_events:
            lines.append("    none")
        for index, event in enumerate(promoted_events, start=1):
            lines.extend(
                _format_brief_association_membership(
                    label=f"Event {index}",
                    ear_ids=list(event.ear_ids),
                    observation_count=len(event.observation_ids),
                    score=event.score,
                    score_breakdown=dict(event.score_breakdown),
                    qualitative_uncertainty=event.qualitative_uncertainty,
                    evidence_notes=list(event.evidence_notes),
                )
            )
        lines.append(f"  Event Candidates (open): {len(open_candidates)}")
        if not open_candidates:
            lines.append("    none")
        for index, candidate in enumerate(open_candidates, start=1):
            lines.extend(
                _format_brief_association_membership(
                    label=f"Candidate {index}",
                    ear_ids=list(candidate.ear_ids),
                    observation_count=len(candidate.observation_ids),
                    score=candidate.score,
                    score_breakdown=dict(candidate.score_breakdown),
                    qualitative_uncertainty=candidate.qualitative_uncertainty,
                    evidence_notes=list(candidate.evidence_notes),
                )
            )

    # C. Localization
    lines.append("")
    lines.append("C. Localization")
    if not config.include_cross_ear_correlation:
        lines.append("  unavailable (correlation omitted)")
    elif correlation is None:
        lines.append("  unavailable (correlation result missing)")
    elif not promoted_events and not open_candidates:
        lines.append("  none (no promoted Events or open Candidates)")
    else:
        for index, event in enumerate(promoted_events, start=1):
            lines.extend(
                _format_brief_localization_item(
                    label=f"Event {index}",
                    members=list(event.members),
                    localization=event.localization,
                )
            )
        for index, candidate in enumerate(open_candidates, start=1):
            lines.extend(
                _format_brief_localization_item(
                    label=f"Candidate {index}",
                    members=list(candidate.members),
                    localization=candidate.localization,
                )
            )

    # D. Data quality — integrity vs normal association filtering
    lines.append("")
    lines.append("D. Data quality")
    lines.append("  Integrity:")
    lines.append(
        f"    Completed observations: {lifecycle.combined.completed_observations}"
    )
    lines.append(
        f"    Open observations: {lifecycle.combined.open_observations}"
    )
    sequence_gap_observations = 0
    total_sequence_gaps = 0
    if correlation is not None:
        for assembled in correlation.observations:
            if assembled.sequence_gaps > 0:
                sequence_gap_observations += 1
                total_sequence_gaps += assembled.sequence_gaps
        lines.append(
            f"    Sequence gaps: {total_sequence_gaps} missing sequence number(s) "
            f"across {sequence_gap_observations} Observation(s)"
        )
        lines.append(f"    Unresolved associations: {len(unresolved)}")
        if unresolved:
            if compact_map_output:
                reason_counts: dict[str, int] = defaultdict(int)
                for item in unresolved:
                    reason_counts[_strip_internal_ids(item.reason)] += 1
                for reason, count in sorted(reason_counts.items()):
                    lines.append(f"      {count}× {reason}")
            else:
                for item in unresolved:
                    lines.append(
                        f"      - Observation on {item.node_id}: "
                        f"{_strip_internal_ids(item.reason)} "
                        f"(compatible candidates={len(item.compatible_candidate_ids)}, "
                        f"compatible events={len(item.compatible_event_ids)})"
                    )
        else:
            lines.append("      none")
    else:
        lines.append("    Sequence gaps: unavailable (correlation not run)")
        lines.append("    Unresolved associations: unavailable (correlation not run)")
    if lifecycle.quality_notes:
        lines.append("    Lifecycle notes:")
        for note in lifecycle.quality_notes:
            lines.append(f"      - {note}")
    else:
        lines.append("    Lifecycle notes: none")

    lines.append(
        "  Association rejections (normal filtering; not integrity failures):"
    )
    if correlation is None:
        lines.append("    unavailable (correlation not run)")
    elif not rejected:
        lines.append("    none")
    else:
        reason_counts: dict[str, int] = defaultdict(int)
        for item in rejected:
            reason_counts[_strip_internal_ids(item.reason)] += 1
        lines.append(f"    {len(rejected)} rejected association attempt(s):")
        for reason, count in sorted(reason_counts.items()):
            lines.append(f"      - {count}× {reason}")

    if compact_map_output:
        return lines

    # E. Key findings — analytical, avoid repeating A–D counters
    lines.append("")
    lines.append("E. Key findings")
    findings: list[str] = []
    if not snapshot.reports:
        findings.append("No retained observation reports in this snapshot.")
    elif config.include_cross_ear_correlation and correlation is not None:
        if promoted_events:
            for index, event in enumerate(promoted_events, start=1):
                ears = ", ".join(event.ear_ids) if event.ear_ids else "none"
                headline = _association_evidence_headline(
                    list(event.evidence_notes),
                    dict(event.score_breakdown),
                )
                findings.append(
                    f"Established Event {index} across {len(event.ear_ids)} EAR(s) "
                    f"({ears}) with association score={event.score} "
                    f"and association uncertainty="
                    f"{event.qualitative_uncertainty}. "
                    f"Promoted from temporal and EAR-diversity evidence; "
                    f"full association evidence: {headline}."
                )
                bearing_count = _member_bearing_count(list(event.members))
                if (
                    event.localization is not None
                    and event.localization.latitude is not None
                    and event.localization.longitude is not None
                ):
                    findings.append(
                        f"Event {index} localization produced an estimated position "
                        f"({event.localization.status})."
                    )
                else:
                    reason = _localization_principal_reason(
                        event.localization,
                        bearing_count=bearing_count,
                        observation_count=len(event.members),
                    )
                    findings.append(
                        f"Event {index} could not be localized: {reason}"
                    )
        else:
            findings.append(
                "No promoted Events under current association thresholds."
            )

        if open_candidates:
            for index, candidate in enumerate(open_candidates, start=1):
                ears = ", ".join(candidate.ear_ids) if candidate.ear_ids else "none"
                findings.append(
                    f"Open Candidate {index} remains with {len(candidate.ear_ids)} "
                    f"EAR(s) ({ears}), association score={candidate.score}, "
                    f"association uncertainty="
                    f"{candidate.qualitative_uncertainty} "
                    "(below promotion threshold or still accumulating evidence)."
                )

        if unresolved:
            findings.append(
                f"{len(unresolved)} Observation(s) left unresolved due to "
                "multi-compatible association ambiguity (not force-assigned)."
            )

        integrity_bits: list[str] = []
        if total_sequence_gaps > 0:
            integrity_bits.append(
                f"{total_sequence_gaps} sequence gap(s) across "
                f"{sequence_gap_observations} Observation(s)"
            )
        if lifecycle.quality_notes:
            integrity_bits.append(
                "; ".join(lifecycle.quality_notes[:2])
            )
        if fetch_meta.get("complete_snapshot") is False:
            integrity_bits.append(
                "snapshot may be incomplete versus Hub total_count"
            )
        if integrity_bits:
            findings.append(
                "Data-quality limitations: " + "; ".join(integrity_bits) + "."
            )

        findings.append(
            "Association establishes multi-Ear membership only; "
            "it does not identify the acoustic source family."
        )
    elif not config.include_cross_ear_correlation:
        findings.append(
            "Cross-EAR association/localization analysis was omitted for this run."
        )
    else:
        findings.append(
            "Cross-EAR association/localization analysis result was unavailable."
        )
    if not findings:
        findings.append("No additional findings.")
    for finding in findings:
        lines.append(f"  - {finding}")
    return lines


def analyze(snapshot: AnalysisSnapshot) -> AnalysisResult:
    """Shared deterministic analysis entry point for list, brief, and watch."""
    config = snapshot.config
    correlation = None
    if config.include_cross_ear_correlation:
        correlation = run_cross_ear_correlation(
            snapshot.reports,
            snapshot.nodes,
            association_temporal_gap_seconds=config.association_temporal_gap_seconds,
            max_association_distance_m=config.max_association_distance_m,
            allow_long_range_sim_ears=config.allow_long_range_sim_ears,
            min_ears_for_event=config.min_ears_for_event,
            min_promote_score=config.min_promote_score,
        )
    if config.presentation == "brief":
        lines = format_brief_report(snapshot, correlation)
    else:
        lines = report(
            snapshot.reports,
            config.event_gap_seconds,
            snapshot.nodes,
            max_association_distance_m=config.max_association_distance_m,
            allow_long_range_sim_ears=config.allow_long_range_sim_ears,
            association_temporal_gap_seconds=config.association_temporal_gap_seconds,
            min_ears_for_event=config.min_ears_for_event,
            min_promote_score=config.min_promote_score,
            include_cross_ear_correlation=config.include_cross_ear_correlation,
            environmental_context=snapshot.environmental_context,
            include_site_context=config.include_site_context,
            include_cross_ear_geometry=config.include_cross_ear_geometry,
            cross_ear_geometry_detail=config.cross_ear_geometry_detail,
            include_observation_details=config.include_observation_details,
            include_temporal_localization=config.include_temporal_localization,
            filter_status_lines=snapshot.filter_status_lines or None,
            hub_snapshot_id=snapshot.snapshot_id,
            fetch_meta=snapshot.fetch_meta,
            precomputed_correlation=correlation,
        )
    return AnalysisResult(
        snapshot=snapshot,
        correlation=correlation,
        report_count=len(snapshot.reports),
        unique_observation_count=unique_observation_count(snapshot.reports),
        lines=lines,
    )


def _preferred_context(reports: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer the START context. Offsets are measured from its event time."""
    fallback: dict[str, Any] | None = None
    for report in reports:
        context = report.get("context")
        if not isinstance(context, dict):
            continue
        kind = str(context.get("emission_kind") or "").strip().lower()
        if kind == "start":
            return context
        if fallback is None:
            fallback = context
    return fallback


def _assembled_acoustic_start_line(reports: list[dict[str, Any]]) -> str | None:
    context = _preferred_context(reports)
    if context is None:
        return None
    state, value = statement(context, "acoustic_start_utc")
    return "    acoustic start: " + acoustic_start_label(state, value)


def _assembled_episode_line(reports: list[dict[str, Any]]) -> str | None:
    chosen: dict[str, Any] | None = None
    for report in reports:
        context = report.get("context")
        if not isinstance(context, dict):
            continue
        kind = str(context.get("emission_kind") or "").strip().lower()
        if kind in {"end", "complete"}:
            chosen = context
    if chosen is None:
        return None
    state, value = statement(chosen, "episode_duration_ms")
    return "    device episode_ms: " + episode_label(state, value)


def format_assembled_observation_lines(
    observations: list[AssembledObservation],
    correlation: CorrelationResult | None = None,
) -> list[str]:
    membership: dict[str, str] = {}
    membership_ears: dict[str, int] = {}
    if correlation is not None:
        for candidate in correlation.candidates:
            label = (
                f"Event {candidate.event_id}"
                if candidate.status == "Promoted" and candidate.event_id
                else f"Candidate {candidate.candidate_id}"
            )
            ear_count = len(candidate.ear_ids)
            for observation_id in candidate.observation_ids:
                membership[observation_id] = label
                membership_ears[observation_id] = ear_count
    lines = [
        f"Assembled Observations (analysis objects): {len(observations)}",
    ]
    for index, item in enumerate(observations, start=1):
        # Distinct Ears currently associated with this Observation (self alone = 1).
        support = membership_ears.get(item.observation_id, 1)
        assoc = membership.get(item.observation_id, "none")
        interval = "unknown"
        if item.interval_start is not None and item.interval_end is not None:
            interval = (
                f"{format_local_datetime(item.interval_start)} to "
                f"{format_local_datetime(item.interval_end)}"
            )
        lines.append(
            f"  Observation O{index}: {item.observation_id} on {item.node_id}"
        )
        lines.append(
            f"    reports={item.report_count}; lifecycle_complete="
            f"{item.lifecycle_complete}; sequence_gaps={item.sequence_gaps}"
        )
        lines.append(f"    interval: {interval}")
        acoustic_line = _assembled_acoustic_start_line(item.reports)
        if acoustic_line is not None:
            lines.append(acoustic_line)
        episode_line = _assembled_episode_line(item.reports)
        if episode_line is not None:
            lines.append(episode_line)
        admission = item.candidate_admission
        if admission is not None and item.candidate_start_anchor is not None:
            start = admission.get("first_evidence_start_ms")
            end = admission.get("last_evidence_end_ms")
            if isinstance(start, int) and isinstance(end, int):
                anchor = item.candidate_start_anchor
                lines.append(
                    f"    Candidate acoustic bounds: {anchor + timedelta(milliseconds=start)} "
                    f"to {anchor + timedelta(milliseconds=end)} "
                    f"(gaps={admission.get('gap_events')}, levels={len(admission.get('levels') or [])})"
                )
        if item.bearing_samples:
            lines.append(
                f"    bearing reports: {len(item.bearing_samples)} "
                "(confidence is not angular σ)"
            )
            for sample in item.bearing_samples:
                stamp = (
                    format_local_datetime(sample.event_time_utc)
                    if sample.event_time_utc is not None
                    else "unknown-time"
                )
                seq = (
                    str(sample.sequence_number)
                    if sample.sequence_number is not None
                    else "n/a"
                )
                conf = (
                    f"{sample.confidence:g}"
                    if sample.confidence is not None
                    else "n/a"
                )
                lines.append(
                    f"      seq={seq} t={stamp} "
                    f"bearing={sample.bearing_deg:g} deg conf={conf}"
                )
        elif item.bearing_deg is not None:
            bearing_line = f"    bearing: {item.bearing_deg:g} deg (node-relative)"
            if item.bearing_confidence is not None:
                bearing_line += f"; confidence={item.bearing_confidence:g} (not σ)"
            lines.append(bearing_line)
        else:
            lines.append("    bearing: unavailable")
        if item.classification:
            family = item.classification.get("source_family", "unknown")
            conf = item.classification.get("confidence")
            class_line = f"    classification (reporting only): {family}"
            if isinstance(conf, (int, float)):
                class_line += f" (confidence={conf:g})"
            policy = item.classification.get("association_policy")
            if isinstance(policy, str):
                class_line += f"; {policy}"
            lines.append(class_line)
        lines.append(f"    Cross-EAR support: {support}")
        lines.append(f"    Association: {assoc}")
    return lines


def format_localization_lines(
    *,
    title: str,
    localization,
    ground_truth: GroundTruthEvaluation | None = None,
) -> list[str]:
    lines = [title]
    if localization is None:
        lines.append("    localization: unavailable")
        return lines
    lines.append(f"    localization status: {localization.status}")
    if localization.latitude is not None and localization.longitude is not None:
        lines.append(
            f"    estimated position: {localization.latitude:.6f},"
            f"{localization.longitude:.6f}"
        )
    else:
        lines.append("    estimated position: none")
    lines.append(f"    selection: {localization.selection_method}")
    selection_mode = localization.details.get("bearing_selection_mode")
    if selection_mode:
        lines.append(f"    bearing selection mode: {selection_mode}")
    common_epoch = localization.details.get("common_epoch_utc")
    if common_epoch:
        lines.append(f"    common epoch utc: {common_epoch}")
        participating = localization.details.get("common_epoch_participating_ears") or []
        if participating:
            lines.append(
                "    common-epoch participating ears: " + ", ".join(participating)
            )
        excluded = localization.details.get("common_epoch_excluded_ears") or []
        for item in excluded:
            ear_id = item.get("ear_id") if isinstance(item, dict) else None
            reason = item.get("reason") if isinstance(item, dict) else None
            if ear_id:
                lines.append(
                    f"    common-epoch excluded {ear_id}: {reason or 'unspecified'}"
                )
    if localization.max_bearing_dt_s is not None:
        lines.append(
            f"    max bearing |Δt|: {localization.max_bearing_dt_s:.3f}s "
            "(event_time_utc; not assumed perfectly synced)"
        )
    else:
        lines.append("    max bearing |Δt|: unknown")
    if localization.pairwise_spread_m is not None:
        lines.append(
            f"    pairwise intersection spread: {localization.pairwise_spread_m:.0f}m"
        )
    best_angle = localization.details.get("best_intersection_angle_deg")
    min_angle = localization.details.get("min_intersection_angle_deg")
    if best_angle is not None and min_angle is not None:
        lines.append(
            f"    LOB intersection angles: min={min_angle:.1f}° "
            f"best={best_angle:.1f}° (acute ⇒ sensitive; not calibrated σ)"
        )
    network_sens = localization.details.get("network_geometric_sensitivity_m")
    if network_sens is not None:
        lines.append(
            f"    geometric sensitivity indicator (max consensus baseline/sinθ): "
            f"{format_dilution_m(network_sens)} "
            "(not a confidence radius; residuals are separate)"
        )
    outliers = localization.details.get("outlier_pairs") or []
    if outliers:
        lines.append(f"    outlier pairs retained as diagnostics: {', '.join(outliers)}")
    if localization.details.get("position_withheld"):
        lines.append(
            "    position withheld: geometry or multi-ray evidence insufficient "
            "for a defensible estimate"
        )
    network_class = localization.details.get("network_class", "unknown")
    aspirational = localization.details.get("evaluation_target_m")
    if aspirational is None:
        aspirational = (
            EVALUATION_TARGET_DENSE_M
            if network_class == "dense"
            else EVALUATION_TARGET_SPARSE_M
        )
    lines.append(f"    network geometry: {network_class}")
    lines.append(
        "    calibrated uncertainty: unavailable "
        f"(aspirational target ±{aspirational:g}m is not a guarantee; "
        f"dense default ±{EVALUATION_TARGET_DENSE_M:g}m, "
        f"sparse default ±{EVALUATION_TARGET_SPARSE_M:g}m)"
    )
    for note in localization.quality_notes[:8]:
        lines.append(f"    quality: {note}")
    for pair in localization.pairs:
        dt = (
            f"{pair.bearing_dt_s:.3f}s"
            if pair.bearing_dt_s is not None
            else "unknown"
        )
        angle = (
            f"{pair.intersection_angle_deg:.1f}°"
            if pair.intersection_angle_deg is not None
            else "n/a"
        )
        baseline = (
            f"{pair.baseline_m:.0f}m"
            if getattr(pair, "baseline_m", None) is not None
            else "n/a"
        )
        dilution = format_dilution_m(getattr(pair, "geometric_dilution_m", None))
        outlier = "; outlier" if pair.outlier else ""
        lines.append(
            f"    pair {pair.ear_a_id}↔{pair.ear_b_id}: "
            f"{pair.intersection_status}; Δt={dt}; "
            f"bearings={pair.bearing_a_deg:g}/{pair.bearing_b_deg:g}; "
            f"angle={angle}; baseline={baseline}; "
            f"dilution={dilution}; aligned={pair.time_aligned}{outlier}"
        )
    if ground_truth is not None:
        lines.append("    ground-truth evaluation (simulation only; post-hoc):")
        lines.append(f"      network class: {ground_truth.network_class}")
        lines.append(
            f"      GT position: {ground_truth.ground_truth_latitude:.6f},"
            f"{ground_truth.ground_truth_longitude:.6f}"
        )
        if ground_truth.error_m is not None:
            within = "yes" if ground_truth.within_target_m else "no"
            lines.append(
                f"      position error: {ground_truth.error_m:.1f}m "
                f"(within ±{ground_truth.target_m:g}m aspirational target: {within})"
            )
            lines.append(
                "      error bands: "
                f"≤50m={ground_truth.within_50m} "
                f"≤100m={ground_truth.within_100m} "
                f"≤250m={ground_truth.within_250m}"
            )
        else:
            lines.append("      position error: n/a")
        lines.append(f"      note: {ground_truth.notes}")
    return lines


def format_correlation_lines(
    correlation: CorrelationResult,
    *,
    ground_truth_by_event: dict[str, GroundTruthEvaluation] | None = None,
    nodes: dict[str, dict[str, Any]] | None = None,
    include_temporal_localization: bool = False,
) -> list[str]:
    params = correlation.parameters
    lines = [
        "Cross-EAR Event association (experimental, script-local; not Hub Events):",
        (
            "  parameters: "
            f"association_gap={params['association_temporal_gap_seconds']:g}s, "
            f"association_radius={params['max_association_distance_m']:g}m, "
            f"allow_long_range_sim_ears={params['allow_long_range_sim_ears']}, "
            f"min_ears_for_event={params['min_ears_for_event']}, "
            f"min_promote_score={params['min_promote_score']}"
        ),
        "  Ground truth ignored for association and localization math.",
        "  Scenario-authored source_family does not award acoustic association points.",
        "  Localization is reported separately and does not gate Event creation.",
        (
            f"  membership_policy={params.get('membership_policy', 'legacy')}; "
            f"multi_compatible_policy={params.get('multi_compatible_policy', 'legacy')}"
        ),
    ]
    open_candidates = [
        item for item in correlation.candidates if item.status == "EventCandidate"
    ]
    promoted = [
        item for item in correlation.candidates if item.status == "Promoted"
    ]
    lines.append(f"  Event Candidates (open): {len(open_candidates)}")
    if not open_candidates:
        lines.append("    none")
    for candidate in open_candidates:
        lines.append(
            f"    Candidate {candidate.candidate_id}: "
            f"{len(candidate.ear_ids)} Ear(s) ({', '.join(candidate.ear_ids)}); "
            f"association score={candidate.score} {candidate.score_breakdown}; "
            f"uncertainty={candidate.qualitative_uncertainty}"
        )
        lines.append(
            f"      observations: {', '.join(candidate.observation_ids)}"
        )
        for note in candidate.evidence_notes[:6]:
            lines.append(f"      association evidence: {note}")
        lines.extend(
            format_localization_lines(
                title="      Localization (separate from association):",
                localization=candidate.localization,
            )
        )

    lines.append(f"  Events (promoted): {len(correlation.events)}")
    if not correlation.events:
        lines.append("    none")
    for event in correlation.events:
        loc = event.localization
        contributor_count = len(loc.contributing_ears) if loc is not None else 0
        bearing_obs = sum(
            1
            for member in event.members
            if member.bearing_deg is not None or member.bearing_samples
        )
        lines.append(
            f"    Event {event.event_id}: from Candidate {event.candidate_id}; "
            f"{len(event.ear_ids)} Ear(s) ({', '.join(event.ear_ids)}); "
            f"association score={event.score} {event.score_breakdown}; "
            f"uncertainty={event.qualitative_uncertainty}"
        )
        lines.append(f"      observations: {', '.join(event.observation_ids)}")
        lines.append(
            f"      association membership: "
            f"{len(event.observation_ids)} Observation(s), "
            f"{len(event.ear_ids)} unique EAR(s); "
            f"with_bearing={bearing_obs}; "
            f"localization_contributors={contributor_count}"
        )
        gt = None
        if ground_truth_by_event:
            gt = ground_truth_by_event.get(event.event_id)
        lines.extend(
            format_localization_lines(
                title="      Localization (separate from association):",
                localization=event.localization,
                ground_truth=gt,
            )
        )
        if event.localization is None or event.localization.latitude is None:
            lines.append(
                "      note: Event may exist without a reliable position estimate"
            )
        if include_temporal_localization:
            temporal = evaluate_event_localization_epochs(event, nodes or {})
            lines.extend(format_event_epoch_localization_report(temporal))

    unresolved = getattr(correlation, "unresolved", None) or []
    lines.append(f"  Unresolved multi-compatible associations: {len(unresolved)}")
    if not unresolved:
        lines.append("    none")
    for item in unresolved:
        lines.append(
            f"    Observation {item.observation_id} ({item.node_id}): {item.reason}; "
            f"candidates={item.compatible_candidate_ids}; "
            f"events={item.compatible_event_ids}"
        )

    lines.append(f"  Rejected associations: {len(correlation.rejected)}")
    if not correlation.rejected:
        lines.append("    none")
    for item in correlation.rejected:
        lines.append(
            f"    Observation {item.observation_id} ({item.node_id}) vs "
            f"{item.against}: {item.reason}"
        )
    lines.extend(format_join_attempt_lines(correlation.join_attempts))
    lines.extend(format_membership_trace_lines(correlation))

    lines.append(f"  Expired Candidates: {len(correlation.expired)}")
    if not correlation.expired:
        lines.append("    none (batch analysis does not auto-expire yet)")
    else:
        for candidate in correlation.expired:
            lines.append(f"    Candidate {candidate.candidate_id}: Expired")

    if promoted:
        lines.append(
            f"  Promoted Candidate records retained for diagnostics: {len(promoted)}"
        )
    return lines


def report(
    observations: list[dict[str, Any]],
    event_gap_seconds: float = DEFAULT_EVENT_GAP_SECONDS,
    nodes: dict[str, dict[str, Any]] | None = None,
    *,
    max_association_distance_m: float = DEFAULT_MAX_ASSOCIATION_DISTANCE_M,
    allow_long_range_sim_ears: bool = False,
    association_temporal_gap_seconds: float = DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS,
    min_ears_for_event: int = DEFAULT_MIN_EARS_FOR_EVENT,
    min_promote_score: int = DEFAULT_MIN_PROMOTE_SCORE,
    include_cross_ear_correlation: bool = True,
    environmental_context: dict[str, Any] | None = None,
    include_site_context: bool = True,
    include_cross_ear_geometry: bool = True,
    cross_ear_geometry_detail: bool = False,
    include_observation_details: bool = False,
    include_temporal_localization: bool = False,
    filter_status_lines: list[str] | None = None,
    hub_snapshot_id: int | None = None,
    fetch_meta: dict[str, Any] | None = None,
    precomputed_correlation: CorrelationResult | None = None,
) -> list[str]:
    parse_positive_interval(event_gap_seconds)
    parse_positive_interval(max_association_distance_m)
    parse_positive_interval(association_temporal_gap_seconds)
    nodes = nodes or {}
    fetch_meta = fetch_meta or {}
    complete = bool(fetch_meta.get("complete_snapshot"))
    fetch_note = (
        "complete snapshot"
        if complete
        else "page fetch (prefer complete snapshot via analyze())"
    )
    if hub_snapshot_id is not None:
        fetch_note += f"; hub_snapshot_id={hub_snapshot_id}"
    lines = [
        f"Observation analysis at {format_local_datetime(datetime.now(tz=UTC))} (Europe/Stockholm)",
        f"Observation reports: {len(observations)} ({fetch_note})",
        f"Unique observations: {unique_observation_count(observations)}",
        (
            "Ground-truth simulator IDs are not used for grouping or correlation."
        ),
        (
            "Timestamps: association uses acoustic event_time_utc; "
            "Hub received_time_utc is ingestion only."
        ),
    ]
    if filter_status_lines:
        lines.extend(filter_status_lines)
    if include_observation_details:
        lines.append(
            "Observation reports (detail): each report listed separately."
        )
        candidates = candidate_groups(observations)
        if candidates:
            for index, (_, items) in enumerate(candidates, start=1):
                candidate_node_ids = sorted(
                    {
                        str(observation_fields(item).get("node_id", "unknown-node"))
                        for item in items
                    }
                )
                lines.append(
                    f"  Report R{index}: {len(items)} independent report(s), "
                    f"{len(candidate_node_ids)} Ear(s) ({', '.join(candidate_node_ids)})"
                )
                for item in items:
                    lines.append(f"    {format_observation(item)}")
        else:
            lines.append("  none")

    if include_site_context:
        observed_node_ids = sorted(
            {
                nid
                for item in observations
                for nid in [observation_fields(item).get("node_id")]
                if isinstance(nid, str)
            }
        )
        if observed_node_ids:
            lines.append(
                "Node installation metadata (mount height is Ear height, not source altitude):"
            )
            for node_id in observed_node_ids:
                lines.append(f"  {format_installation(node_id, nodes.get(node_id))}")
        distance_lines = report_site_distances(
            observations,
            nodes,
            max_association_distance_m=max_association_distance_m,
            allow_long_range_sim_ears=allow_long_range_sim_ears,
        )
        lines.extend(distance_lines)
        if allow_long_range_sim_ears and any(
            "SIM eligible" in line for line in distance_lines
        ):
            lines.append(
                "Note: SIM eligible = long-range SIM-EAR pair kept for analysis "
                f"(--allow-long-range-sim-ears); not an association decision. "
                f"Typical range remains {max_association_distance_m:g}m."
            )
        lines.extend(format_environmental_context_lines(environmental_context))
        if include_cross_ear_geometry:
            flat_observations = [observation_fields(item) for item in observations]
            geometry_report = analyze_cross_ear_geometry(
                flat_observations,
                nodes,
                environmental_context=environmental_context,
            )
            lines.extend(
                format_cross_ear_geometry_lines(
                    geometry_report,
                    detail=cross_ear_geometry_detail,
                    format_local_datetime=format_local_datetime,
                )
            )

    correlation: CorrelationResult | None = None
    if include_cross_ear_correlation:
        correlation = precomputed_correlation or run_cross_ear_correlation(
            observations,
            nodes,
            association_temporal_gap_seconds=association_temporal_gap_seconds,
            max_association_distance_m=max_association_distance_m,
            allow_long_range_sim_ears=allow_long_range_sim_ears,
            min_ears_for_event=min_ears_for_event,
            min_promote_score=min_promote_score,
        )
        lines.extend(
            format_assembled_observation_lines(
                correlation.observations, correlation
            )
        )
        lines.extend(
            format_correlation_lines(
                correlation,
                nodes=nodes,
                include_temporal_localization=include_temporal_localization,
            )
        )

    lines.append(
        f"Per-Ear activity episodes (not Events): {event_gap_seconds:g}s of silence "
        "after interval end closes an episode. This temporal grouping does not "
        "mean observations inside an episode share one source."
    )
    observations_by_ear: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in observations:
        node_id = observation_fields(item).get("node_id")
        if isinstance(node_id, str):
            observations_by_ear[node_id].append(item)
    episode_number = 0
    for node_id, ear_observations in sorted(observations_by_ear.items()):
        for episode, reason in proposed_event_groups(
            ear_observations, event_gap_seconds
        ):
            episode_number += 1
            episode_times = [observation_time(item) for item in episode]
            known_times = [item for item in episode_times if item is not None]
            start_text = (
                format_local_datetime(min(known_times)) if known_times else "unknown"
            )
            end_text = "unknown"
            if known_times:
                last_observation = max(
                    episode,
                    key=lambda item: (
                        observation_time(item)
                        or datetime.min.replace(tzinfo=UTC)
                    ),
                )
                last_time = observation_time(last_observation)
                duration_ms = observation_fields(last_observation).get("duration_ms", 0)
                if (
                    not isinstance(duration_ms, (int, float))
                    or isinstance(duration_ms, bool)
                    or not math.isfinite(duration_ms)
                ):
                    duration_ms = 0
                if last_time is not None:
                    end_text = format_local_datetime(
                        last_time + timedelta(milliseconds=max(duration_ms, 0))
                    )
            lines.append(
                f"  Ear activity episode A{episode_number} for {node_id}: "
                f"{len(episode)} report(s), "
                f"interval {start_text} to {end_text}; {reason}"
            )
            lines.extend(format_episode_observation_summaries(episode))
    lines.append(
        "Track is not implemented. Cross-EAR Event Candidates/Events above are "
        "experimental script-local analysis only (not Hub-persisted Events). "
        "Classification, bearing, time, site distances, and bearing geometry are "
        "analysis inputs; simulator ground truth is excluded. Weather remains "
        "informational only."
    )
    return lines


def observation_report_key(observation: dict[str, Any]) -> str | None:
    fields = observation_fields(observation)
    node_id = fields.get("node_id")
    sequence = fields.get("sequence_number")
    if isinstance(node_id, str) and isinstance(sequence, int):
        return f"{node_id}:{sequence}"
    oid = fields.get("observation_id")
    return oid if isinstance(oid, str) else None


def observation_diff(
    previous_ids: set[str],
    observations: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    known_ids = {
        key
        for observation in observations
        for key in [observation_report_key(observation)]
        if isinstance(key, str)
    }
    new_observations = [
        observation
        for observation in observations
        if (key := observation_report_key(observation)) is not None
        and key not in previous_ids
    ]
    return new_observations, known_ids


def parse_positive_interval(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError("must be finite and greater than zero")
    return value


def main() -> int:
    try:
        load_project_env()
    except ValueError as exc:
        print(f"Hub configuration failed: {exc}", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(
        description=(
            "Hub observation analysis at three presentation levels: "
            "summary (operational overview), brief (analytical findings), "
            "list (full diagnostics). Also supports watch. "
            "Ground-truth simulator IDs are not used for association."
        )
    )
    add_hub_connection_arguments(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    list_command = commands.add_parser(
        "list",
        help="Full diagnostic analysis of the current complete snapshot",
    )
    brief_command = commands.add_parser(
        "brief",
        help=(
            "Analytical findings for the complete snapshot "
            "(activity, association, localization, data quality, key findings)"
        ),
    )
    watch_command = commands.add_parser(
        "watch", help="Re-fetch and report new observations (list-level detail)"
    )
    summary_command = commands.add_parser(
        "summary",
        help=(
            "Operational overview: unique/completed/open observations, "
            "durations, and per-device activity from Hub retained history"
        ),
    )
    summary_command.add_argument(
        "--node-id",
        action="append",
        default=[],
        metavar="NODE_ID",
        help=(
            "Filter reports by Node ID (repeatable). "
            "A single value is also sent to the hub API."
        ),
    )
    summary_command.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print the lifecycle summary as JSON "
            "(machine-readable; skips the human table)"
        ),
    )
    for command in (list_command, brief_command, watch_command):
        command.add_argument(
            "--event-gap-seconds",
            type=float,
            default=DEFAULT_EVENT_GAP_SECONDS,
            help=(
                "Silence after an observation interval that closes a time episode; "
                f"not a source-correlation threshold (default: {DEFAULT_EVENT_GAP_SECONDS:g})"
            ),
        )
        command.add_argument(
            "--max-association-distance-m",
            type=float,
            default=DEFAULT_MAX_ASSOCIATION_DISTANCE_M,
            help=(
                "Cross-EAR association radius for site-distance eligibility and "
                "annotations "
                f"(default: {DEFAULT_MAX_ASSOCIATION_DISTANCE_M:g}; not a Hub product rule)"
            ),
        )
        command.add_argument(
            "--allow-long-range-sim-ears",
            action="store_true",
            help=(
                "Keep SIM-EAR↔SIM-EAR pairs eligible for association analysis even "
                "when site distance exceeds --max-association-distance-m "
                "(distances are still printed; also required for Cross-EAR "
                "correlation beyond the association radius)"
            ),
        )
        command.add_argument(
            "--association-temporal-gap-seconds",
            type=float,
            default=DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS,
            help=(
                "Maximum gap between Observation intervals still treated as "
                "temporally compatible for Cross-EAR association "
                f"(default: {DEFAULT_ASSOCIATION_TEMPORAL_GAP_SECONDS:g})"
            ),
        )
        command.add_argument(
            "--min-ears-for-event",
            type=int,
            default=DEFAULT_MIN_EARS_FOR_EVENT,
            help=(
                "Minimum distinct Ears required before Event promotion is considered "
                f"(default: {DEFAULT_MIN_EARS_FOR_EVENT}; never sufficient alone)"
            ),
        )
        command.add_argument(
            "--min-promote-score",
            type=int,
            default=DEFAULT_MIN_PROMOTE_SCORE,
            help=(
                "Minimum evidence score required to promote a Candidate to Event "
                f"(default: {DEFAULT_MIN_PROMOTE_SCORE})"
            ),
        )
        command.add_argument(
            "--no-cross-ear-correlation",
            action="store_true",
            help="Omit experimental Cross-EAR Candidate/Event correlation",
        )
    for command in (list_command, watch_command):
        command.add_argument(
            "--details",
            action="store_true",
            help=(
                "Include the per-report listing (one line per MQTT observation report); "
                "default shows episode summaries only"
            ),
        )
        command.add_argument(
            "--cross-ear-geometry-detail",
            action="store_true",
            help=(
                "Print per-observation geographic bearings and pairwise ray "
                "intersection detail (diagnostic only; default is a compact summary)"
            ),
        )
        command.add_argument(
            "--no-cross-ear-geometry",
            action="store_true",
            help="Omit the Cross-Ear Bearing Geometry diagnostic section",
        )
    for command in (list_command, brief_command):
        command.add_argument(
            "--node-id",
            action="append",
            default=[],
            metavar="NODE_ID",
            help=(
                "Filter reports by Node ID (repeatable; same as the web Observations "
                "filter). A single value is also sent to the hub API."
            ),
        )
        command.add_argument(
            "--observation-id",
            action="append",
            default=[],
            metavar="OBSERVATION_ID",
            help=(
                "Filter reports by Observation ID (repeatable; same as the web "
                "Observations filter)"
            ),
        )
    brief_command.add_argument(
        "--since",
        metavar="ISO_DATETIME",
        help=(
            "Inclusive lower bound on report event_time_utc "
            "(ISO datetime with timezone; requires a complete snapshot)"
        ),
    )
    brief_command.add_argument(
        "--until",
        metavar="ISO_DATETIME",
        help=(
            "Inclusive upper bound on report event_time_utc "
            "(ISO datetime with timezone; requires a complete snapshot)"
        ),
    )
    list_command.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print the Hub observation list JSON envelope for the selected page "
            "(pagination + reports). Skips human text analysis. "
            "Pagination summary also goes to stderr."
        ),
    )
    list_command.add_argument(
        "--page",
        type=int,
        default=1,
        metavar="N",
        help="1-based page index (default: 1)",
    )
    list_command.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_OBSERVATION_PAGE_SIZE,
        metavar="N",
        help=(
            f"Reports per page (default: {DEFAULT_OBSERVATION_PAGE_SIZE}, "
            f"max: {MAX_OBSERVATION_PAGE_SIZE})"
        ),
    )
    list_command.add_argument(
        "--order",
        choices=("newest", "oldest"),
        default="newest",
        help="Page ordering by received_time_utc (default: newest)",
    )
    list_command.add_argument(
        "--temporal-localization",
        action="store_true",
        help=(
            "For each promoted Event, print an observational per-common-epoch "
            "localization diagnostic (does not replace production localization)"
        ),
    )
    watch_command.add_argument(
        "--node-id",
        help="Optionally restrict watched observations to one Ear",
    )
    watch_command.add_argument(
        "--interval-seconds",
        type=float,
        default=15,
        help="Polling interval (default: 15)",
    )
    if print_help_without_arguments(parser):
        return 0
    args = parser.parse_args()
    since: datetime | None = None
    until: datetime | None = None
    if args.command == "brief":
        try:
            since, until = parse_utc_time_range(args.since, args.until)
        except ValueError as exc:
            parser.error(str(exc))
    require_installation_role(parser, "local", feature="Observation history")
    base_url, admin_token = validate_hub_connection(args, parser, privilege="read")
    if args.command == "summary":
        try:
            summary_node_ids = {item for item in args.node_id if item}
            fetch_node_id = (
                next(iter(summary_node_ids)) if len(summary_node_ids) == 1 else None
            )
            fetched, fetch_meta = fetch_all_observation_reports(
                base_url,
                args.ca,
                admin_token,
                fetch_node_id,
                page_size=MAX_OBSERVATION_PAGE_SIZE,
                order="oldest",
            )
            observations = filter_observations(
                fetched,
                node_ids=summary_node_ids or None,
            )
            total_count = int(fetch_meta.get("total_count") or len(fetched))
            print(
                format_pagination_summary(
                    total_count=total_count,
                    page=1,
                    page_size=MAX_OBSERVATION_PAGE_SIZE,
                    total_pages=int(fetch_meta.get("total_pages") or 1),
                    order="oldest",
                )
                + f"; complete_snapshot_reports={len(fetched)}"
                + (
                    f"; hub_snapshot_id={fetch_meta.get('snapshot_id')}"
                    if fetch_meta.get("snapshot_id") is not None
                    else ""
                ),
                file=sys.stderr,
            )
            if summary_node_ids and not args.json:
                for line in format_filter_status(
                    node_ids=summary_node_ids,
                    observation_ids=set(),
                    fetched_count=len(fetched),
                    filtered_count=len(observations),
                ):
                    print(line)
            fetched_at = datetime.now(tz=UTC)
            summary = summarize_observation_lifecycles(
                observations,
                fetched_at=fetched_at,
            )
            if args.json:
                print(
                    format_observation_lifecycle_summary_json(
                        summary,
                        fetch_meta=fetch_meta,
                    )
                )
            else:
                for line in format_observation_lifecycle_summary(
                    summary,
                    fetch_meta=fetch_meta,
                ):
                    print(line)
            return 0
        except (OSError, ValueError, HubApiError) as exc:
            print(f"Hub event/track report failed: {exc}", file=sys.stderr)
            return 1

    watching = args.command == "watch"
    briefing = args.command == "brief"
    intervals = [
        ("event gap", args.event_gap_seconds),
        ("max association distance", args.max_association_distance_m),
        (
            "association temporal gap",
            args.association_temporal_gap_seconds,
        ),
    ]
    if watching:
        intervals.append(("watch interval", args.interval_seconds))
    for label, value in intervals:
        try:
            parse_positive_interval(value)
        except ValueError as exc:
            parser.error(f"{label} {exc}")
    if args.min_ears_for_event < 2:
        parser.error("min-ears-for-event must be at least 2")
    if args.min_promote_score < 1:
        parser.error("min-promote-score must be at least 1")
    try:
        list_node_ids: set[str] = set()
        list_observation_ids: set[str] = set()
        watch_node_id: str | None = None
        page = 1
        page_size = MAX_OBSERVATION_PAGE_SIZE
        order = "oldest"
        single_page_json = False
        if watching:
            watch_node_id = args.node_id
            fetch_node_id = watch_node_id
            fetch_observation_id = None
        else:
            list_node_ids = {item for item in args.node_id if item}
            list_observation_ids = {
                item for item in getattr(args, "observation_id", []) if item
            }
            fetch_node_id = (
                next(iter(list_node_ids)) if len(list_node_ids) == 1 else None
            )
            fetch_observation_id = (
                next(iter(list_observation_ids))
                if len(list_observation_ids) == 1
                else None
            )
            if args.command == "list":
                try:
                    page = parse_positive_int(args.page, label="page")
                    page_size = parse_positive_int(
                        args.page_size, label="page-size"
                    )
                except ValueError as exc:
                    parser.error(str(exc))
                if page_size > MAX_OBSERVATION_PAGE_SIZE:
                    parser.error(
                        f"page-size must be <= {MAX_OBSERVATION_PAGE_SIZE}"
                    )
                order = args.order
                single_page_json = bool(getattr(args, "json", False))

        filter_status: list[str] = []
        if single_page_json:
            # JSON dump remains a single-page Hub envelope for API debugging.
            fetched, page_meta, envelope = fetch_observations(
                base_url,
                args.ca,
                admin_token,
                fetch_node_id,
                observation_id=fetch_observation_id,
                page=page,
                page_size=page_size,
                order=order,
            )
            observations = filter_observations(
                fetched,
                node_ids=list_node_ids,
                observation_ids=list_observation_ids,
            )
            if len(observations) == len(fetched):
                print(format_observation_envelope_json(envelope))
            else:
                print(
                    format_observation_envelope_json(
                        {
                            "pagination": {
                                "total_count": page_meta["total_count"],
                                "page": page_meta["page"],
                                "page_size": page_meta["page_size"],
                                "total_pages": page_meta["total_pages"],
                                "order": page_meta["order"],
                                "snapshot_id": page_meta.get("snapshot_id"),
                            },
                            "reports": observations,
                        }
                    )
                )
            return 0

        # B2.7 Phase A: analysis always uses a complete multi-page snapshot.
        fetched, fetch_meta = fetch_all_observation_reports(
            base_url,
            args.ca,
            admin_token,
            fetch_node_id,
            observation_id=fetch_observation_id,
            page_size=MAX_OBSERVATION_PAGE_SIZE,
            order="oldest",
        )
        time_filtering = briefing and (since is not None or until is not None)
        if time_filtering and fetch_meta.get("complete_snapshot") is not True:
            raise HubApiError(
                "time-filtered brief requires a complete paginated snapshot; "
                f"Hub reported complete_snapshot={fetch_meta.get('complete_snapshot')!r}"
            )
        total_count = int(fetch_meta.get("total_count") or len(fetched))
        print(
            format_pagination_summary(
                total_count=total_count,
                page=1,
                page_size=MAX_OBSERVATION_PAGE_SIZE,
                total_pages=int(fetch_meta.get("total_pages") or 1),
                order="oldest",
            )
            + f"; complete_snapshot_reports={len(fetched)}"
            + (
                f"; hub_snapshot_id={fetch_meta.get('snapshot_id')}"
                if fetch_meta.get("snapshot_id") is not None
                else ""
            ),
            file=sys.stderr,
        )
        if watching:
            observations = fetched
        else:
            id_filtered = filter_observations(
                fetched,
                node_ids=list_node_ids,
                observation_ids=list_observation_ids,
            )
            missing_event_time_count = (
                sum(observation_time(item) is None for item in id_filtered)
                if time_filtering
                else None
            )
            observations = filter_reports_by_event_time(
                id_filtered,
                since=since if time_filtering else None,
                until=until if time_filtering else None,
            )
            span_start, span_end, _ = report_time_span(observations)
            filter_status = format_filter_status(
                node_ids=list_node_ids,
                observation_ids=list_observation_ids,
                fetched_count=len(fetched),
                filtered_count=len(observations),
                since=since if time_filtering else None,
                until=until if time_filtering else None,
                retained_time_span=(
                    (span_start, span_end) if time_filtering else None
                ),
                missing_event_time_count=missing_event_time_count,
            )
        nodes = fetch_nodes(base_url, args.ca, admin_token)
        reference_times = [
            observation_time(item)
            for item in observations
            if observation_time(item) is not None
        ]
        weather_at = max(reference_times) if reference_times else None
        # Brief omits site/weather/geometry dump; still fetch weather only for list/watch.
        weather = None
        if not briefing:
            weather = fetch_environmental_context(
                base_url,
                args.ca,
                admin_token,
                at=weather_at,
                ensure=True,
            )
        presentation: PresentationLevel = "brief" if briefing else "list"
        analysis_config = AnalysisConfig(
            event_gap_seconds=args.event_gap_seconds,
            max_association_distance_m=args.max_association_distance_m,
            allow_long_range_sim_ears=args.allow_long_range_sim_ears,
            association_temporal_gap_seconds=args.association_temporal_gap_seconds,
            min_ears_for_event=args.min_ears_for_event,
            min_promote_score=args.min_promote_score,
            include_cross_ear_correlation=not args.no_cross_ear_correlation,
            include_cross_ear_geometry=(
                False
                if briefing
                else not getattr(args, "no_cross_ear_geometry", False)
            ),
            cross_ear_geometry_detail=(
                False
                if briefing
                else bool(getattr(args, "cross_ear_geometry_detail", False))
            ),
            include_site_context=not briefing,
            include_observation_details=(
                False if briefing else bool(getattr(args, "details", False))
            ),
            include_temporal_localization=(
                False
                if briefing
                else bool(getattr(args, "temporal_localization", False))
            ),
            presentation=presentation,
        )
        snapshot = AnalysisSnapshot(
            reports=observations,
            nodes=nodes,
            config=analysis_config,
            snapshot_id=(
                int(fetch_meta["snapshot_id"])
                if fetch_meta.get("snapshot_id") is not None
                else None
            ),
            environmental_context=weather,
            filter_status_lines=filter_status,
            fetch_meta=fetch_meta,
        )
        result = analyze(snapshot)
        for line in result.lines:
            print(line)
        known_ids = {
            key
            for observation in observations
            for key in [observation_report_key(observation)]
            if isinstance(key, str)
        }
        if not watching:
            return 0

        count = fetch_observation_count(
            base_url, args.ca, admin_token, watch_node_id
        )
        last_total = count["total"]
        print(
            f"Watching for new observations every {args.interval_seconds:g}s "
            f"(count probe, then complete-snapshot reanalyze on change); "
            f"press Ctrl+C to stop."
        )
        while True:
            time.sleep(args.interval_seconds)
            count = fetch_observation_count(
                base_url, args.ca, admin_token, watch_node_id
            )
            if count["total"] == last_total:
                continue
            last_total = count["total"]
            current, current_meta = fetch_all_observation_reports(
                base_url,
                args.ca,
                admin_token,
                watch_node_id,
                page_size=MAX_OBSERVATION_PAGE_SIZE,
                order="oldest",
            )
            new_observations, known_ids = observation_diff(known_ids, current)
            if not new_observations:
                continue
            print(
                f"Reanalyzing complete snapshot after "
                f"{len(new_observations)} new report key(s) "
                f"({len(current)} reports in snapshot):",
                flush=True,
            )
            nodes = fetch_nodes(base_url, args.ca, admin_token)
            reference_times = [
                observation_time(item)
                for item in current
                if observation_time(item) is not None
            ]
            weather_at = max(reference_times) if reference_times else None
            weather = fetch_environmental_context(
                base_url,
                args.ca,
                admin_token,
                at=weather_at,
                ensure=True,
            )
            watch_config = AnalysisConfig(
                event_gap_seconds=args.event_gap_seconds,
                max_association_distance_m=args.max_association_distance_m,
                allow_long_range_sim_ears=args.allow_long_range_sim_ears,
                association_temporal_gap_seconds=args.association_temporal_gap_seconds,
                min_ears_for_event=args.min_ears_for_event,
                min_promote_score=args.min_promote_score,
                include_cross_ear_correlation=not args.no_cross_ear_correlation,
                include_cross_ear_geometry=not args.no_cross_ear_geometry,
                cross_ear_geometry_detail=args.cross_ear_geometry_detail,
                include_site_context=True,
                include_observation_details=args.details,
            )
            watch_snapshot = AnalysisSnapshot(
                reports=current,
                nodes=nodes,
                config=watch_config,
                snapshot_id=(
                    int(current_meta["snapshot_id"])
                    if current_meta.get("snapshot_id") is not None
                    else None
                ),
                environmental_context=weather,
                fetch_meta=current_meta,
            )
            watch_result = analyze(watch_snapshot)
            for line in watch_result.lines:
                print(line, flush=True)
    except KeyboardInterrupt:
        print("Stopped watching.")
        return 0
    except (OSError, ValueError, HubApiError) as exc:
        print(f"Hub event/track report failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
