"""Validate Event revisions without interpreting consumer analysis."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

CANDIDATE = "candidate"
PROMOTED = "promoted"
STATES = frozenset({CANDIDATE, PROMOTED})
_MAX_IDENTIFIER = 128
_MAX_ANALYSIS_BYTES = 65_536


@dataclass(frozen=True)
class MemberRef:
    device_id: str
    observation_id: str

    def key(self) -> tuple[str, str]:
        return (self.device_id, self.observation_id)


@dataclass(frozen=True)
class EventRevision:
    state: str
    members: tuple[MemberRef, ...]
    interval_start_utc: datetime | None
    interval_end_utc: datetime | None
    analysis_ref: str | None
    analysis: dict[str, Any]
    promoted_at: datetime | None = None


def _identifier(value: Any, *, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    text = value.strip()
    if not text or len(text) > _MAX_IDENTIFIER:
        raise ValueError(f"{label} must be 1 to {_MAX_IDENTIFIER} characters")
    if any(ord(char) < 32 for char in text):
        raise ValueError(f"{label} contains a control character")
    return text


def _aware(value: datetime | None, *, label: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def validate_revision(
    *,
    state: str,
    members: list[MemberRef] | tuple[MemberRef, ...],
    interval_start_utc: datetime | None,
    interval_end_utc: datetime | None,
    analysis_ref: str | None,
    analysis: Any,
    promoted_at: datetime | None = None,
) -> EventRevision:
    if state not in STATES:
        raise ValueError("state must be candidate or promoted")
    if not isinstance(members, (list, tuple)) or not members:
        raise ValueError("an event requires at least one member")
    unique: dict[tuple[str, str], MemberRef] = {}
    for member in members:
        device_id = _identifier(member.device_id, label="device_id")
        observation_id = _identifier(member.observation_id, label="observation_id")
        unique[(device_id, observation_id)] = MemberRef(device_id, observation_id)
    start = _aware(interval_start_utc, label="interval_start_utc")
    end = _aware(interval_end_utc, label="interval_end_utc")
    if start is not None and end is not None and end < start:
        raise ValueError("interval_end_utc must not precede interval_start_utc")
    if analysis_ref is not None:
        analysis_ref = _identifier(analysis_ref, label="analysis_ref")
    if not isinstance(analysis, dict):
        raise TypeError("analysis must be a JSON object")
    encoded = json.dumps(analysis, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode()) > _MAX_ANALYSIS_BYTES:
        raise ValueError("analysis object is too large")
    if state == CANDIDATE and promoted_at is not None:
        raise ValueError("candidate events do not have promoted_at")
    return EventRevision(
        state=state,
        members=tuple(unique.values()),
        interval_start_utc=start,
        interval_end_utc=end,
        analysis_ref=analysis_ref,
        analysis=json.loads(encoded),
        promoted_at=_aware(promoted_at, label="promoted_at"),
    )
