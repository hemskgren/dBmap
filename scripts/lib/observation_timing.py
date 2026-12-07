"""Read Observation timing fields without collapsing the acoustic contract.

``event_time_utc`` is the start of the reported measurement interval. On a
verified Observation Manager START it is also the frozen acoustic start.
``acoustic_start_utc`` omitted means the report does not state an acoustic
start. JSON null means the publisher states that the start is unknown.
``episode_duration_ms`` null is an unknown episode, not zero. Reception and
report generation stay separate clocks.
"""

from __future__ import annotations

from typing import Any


def report_context(observation: dict[str, Any]) -> dict[str, Any]:
    """Return the hierarchical context, or the flat payload for legacy rows."""
    context = observation.get("context")
    if isinstance(context, dict):
        return context
    return observation


def statement(mapping: dict[str, Any], key: str) -> tuple[str, Any]:
    """Classify a field as omitted, unknown (JSON null), or known."""
    if key not in mapping:
        return "omitted", None
    value = mapping.get(key)
    if value is None:
        return "unknown", None
    return "known", value


def event_time_text(observation: dict[str, Any]) -> str | None:
    value = report_context(observation).get("event_time_utc")
    if isinstance(value, str) and value:
        return value
    return None


def interval_duration_ms(observation: dict[str, Any]) -> float | None:
    context = report_context(observation)
    raw = context.get("interval_duration_ms")
    if raw is None and "interval_duration_ms" not in context:
        raw = context.get("duration_ms")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def signal_level_dbfs(observation: dict[str, Any]) -> float | None:
    acoustic = observation.get("acoustic")
    raw = None
    if isinstance(acoustic, dict):
        raw = acoustic.get("signal_level_dbfs")
    if raw is None:
        raw = observation.get("signal_level_dbfs")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def acoustic_start_label(state: str, value: Any) -> str:
    if state == "known" and isinstance(value, str):
        return value
    if state == "unknown":
        return "unknown"
    return "not stated"


def episode_label(state: str, value: Any) -> str:
    if state == "known" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if state == "unknown":
        return "unknown"
    return "not stated"
