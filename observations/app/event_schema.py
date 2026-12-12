"""HTTP shapes for the Observations Events resource."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.report_schema import PaginationMeta

EventState = Literal["candidate", "promoted"]
WriteOutcome = Literal["created", "updated", "unchanged"]


class EventMemberView(BaseModel):
    device_id: str
    observation_id: str


class EventWriteBody(BaseModel):
    state: EventState
    members: list[EventMemberView] = Field(min_length=1)
    interval_start_utc: datetime | None = None
    interval_end_utc: datetime | None = None
    analysis_ref: str | None = None
    analysis: dict[str, Any]
    promoted_at: datetime | None = None
    weather_record_ids: list[str] = Field(default_factory=list)


class EventView(BaseModel):
    event_id: str
    state: EventState
    interval_start_utc: datetime | None
    interval_end_utc: datetime | None
    created_at: datetime
    updated_at: datetime
    promoted_at: datetime | None
    analysis_ref: str | None
    members: list[EventMemberView]
    analysis: dict[str, Any]
    weather_record_ids: list[str] = Field(default_factory=list)


class EventListEnvelope(BaseModel):
    pagination: PaginationMeta
    events: list[EventView]


class EventWriteResult(BaseModel):
    outcome: WriteOutcome
    previous_state: EventState | None = None
    event: EventView


class DeleteResult(BaseModel):
    deleted: int
    remaining: int
