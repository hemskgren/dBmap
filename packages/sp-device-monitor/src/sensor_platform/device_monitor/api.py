"""Read-only Device Monitoring API mounted by an authorized host."""

from collections.abc import Callable
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import runtime

_SUMMARY_PATH = "/{node_id}/monitoring"
_EVENTS_PATH = _SUMMARY_PATH + "/events"


class DeviceMonitoringEvent(BaseModel):
    event_id: str
    node_id: str
    occurred_at: str
    observed_at: str
    event_type: str
    reason: str | None
    source: str
    certainty: str


class ConnectivityEvent(DeviceMonitoringEvent):
    kind: Literal["monitor"]
    previous_state: str | None
    new_state: str | None


class DiagnosticEvent(DeviceMonitoringEvent):
    kind: Literal["diag"]
    first_at: str
    last_at: str
    count: int
    detail: dict[str, Any]


class DeviceMonitoringPagination(BaseModel):
    total_count: int
    page: int
    page_size: int
    total_pages: int
    order: Literal["newest", "oldest"]
    snapshot_id: int | None


class DeviceMonitoringEvents(BaseModel):
    node_id: str
    items: list[Annotated[ConnectivityEvent | DiagnosticEvent, Field(discriminator="kind")]]
    pagination: DeviceMonitoringPagination


class DeviceAvailability(BaseModel):
    current_state: str
    online_window_seconds: int
    last_seen_at: str | None
    windows: dict[str, dict[str, Any]]
    gaps: list[dict[str, Any]]
    insufficient_data: bool


class DeviceMonitoringSummary(BaseModel):
    enabled: bool
    phase: str
    eligibility: str
    health: dict[str, Any]
    availability: DeviceAvailability
    last_state_change: ConnectivityEvent | None
    events_endpoint: str
    sample_count: int
    config: dict[str, Any]
    notes: list[str]


class DeviceMonitoringAPI:
    """Own the route and link contract for one host-selected device prefix."""

    def __init__(self, *, prefix: str):
        self.prefix = prefix

    def events_url(self, node_id: str) -> str:
        return self.prefix + _EVENTS_PATH.format(node_id=quote(node_id, safe=""))

    def summary(self, db: Session, node_id: str) -> DeviceMonitoringSummary:
        return DeviceMonitoringSummary(
            **runtime.build_monitoring_summary(db, node_id),
            events_endpoint=self.events_url(node_id),
        )

    def router(
        self,
        *,
        authorize: Callable,
        get_db: Callable,
        normalize_id: Callable[[str], str] = str,
    ) -> APIRouter:
        router = APIRouter(prefix=self.prefix, dependencies=[Depends(authorize)])

        @router.get(
            _SUMMARY_PATH,
            response_model=DeviceMonitoringSummary,
            summary="Read device monitoring summary",
            operation_id="getDeviceMonitoringSummary",
        )
        def get_monitoring_summary(node_id: str, db: Session = Depends(get_db)):
            try:
                return self.summary(db, normalize_id(node_id))
            except KeyError:
                raise HTTPException(status_code=404, detail="unknown node") from None

        @router.get(
            _EVENTS_PATH,
            response_model=DeviceMonitoringEvents,
            summary="List recent device monitoring events",
            operation_id="getNodeMonitoringEvents",
        )
        def get_monitoring_events(
            node_id: str,
            page: int = Query(default=1, ge=1),
            page_size: int = Query(default=runtime.RECENT_EVENT_LIMIT, ge=1, le=500),
            order: Literal["newest", "oldest"] = Query(default="newest"),
            snapshot_id: int | None = Query(default=None, ge=1),
            db: Session = Depends(get_db),
        ):
            canonical_id = normalize_id(node_id)
            if runtime.device_identity(db, canonical_id) is None:
                raise HTTPException(status_code=404, detail="unknown node")
            return runtime.list_recent_events(
                db, canonical_id, page=page, page_size=page_size,
                order=order, snapshot_id=snapshot_id,
            )

        return router
