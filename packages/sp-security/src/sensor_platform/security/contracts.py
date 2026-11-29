"""Safe shared inventory contracts and deployment integration interfaces."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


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
    rotated_at: datetime | None = None
    expires_at: datetime | None = None
    rotation_due_at: datetime | None = None
    tracking: Literal["available", "unavailable"] = "unavailable"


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
