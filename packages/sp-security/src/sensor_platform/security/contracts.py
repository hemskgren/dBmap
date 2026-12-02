"""Safe shared inventory contracts and deployment integration interfaces."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, field_validator


def _unknown_policy_revision() -> dict:
    return {
        "policy_description_status": "active revision unavailable",
        "active_policy_revision": None,
        "described_policy_revision": None,
    }


class Principal(BaseModel):
    id: str
    kind: str
    label: str
    status: str


class Credential(BaseModel):
    id: str
    principal_id: str
    purpose: str
    method: str
    direction: Literal["inbound", "outbound"]
    status: str
    created_at: datetime | None = None
    created_by: str | None = None
    established_at: datetime | None = None
    rotated_at: datetime | None = None
    expires_at: datetime | None = None
    rotation_due_at: datetime | None = None
    tracking: Literal["available", "unavailable"] = "unavailable"
    generation: int | None = None
    epoch: str | None = None
    binding_state: Literal["established", "initialized", "mismatch", "unavailable"] | None = None
    correlation: Literal["unverified"] | None = None

    @field_validator("created_at", "established_at", "rotated_at", "expires_at", "rotation_due_at")
    @classmethod
    def normalize_time(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class PolicyDescription(BaseModel):
    id: str
    layer: str
    action: str
    predicate: str
    enforcement: Literal["enforced", "unreachable", "unsupported"]
    revision: str | None = None


@dataclass(frozen=True)
class Inventory:
    principals: Callable[[], Iterable[Principal]]
    credentials: Callable[[], Iterable[Credential]]
    policies: Callable[[], Iterable[PolicyDescription]]
    roles: Callable[[], Iterable[dict]] = tuple
    bindings: Callable[[], Iterable[dict]] = tuple
    conditions: Callable[[], Iterable[PolicyDescription]] = tuple
    policy_revision: Callable[[], dict] = _unknown_policy_revision
