from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import AwareDatetime
from sensor_platform.observation.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ListOrder,
)
from sensor_platform.security.instrumentation import note_audit, note_principal
from sqlalchemy.orm import Session

from app import policy, service
from app.config import settings
from app.database_status import database_status
from app.db import get_db
from app.event_schema import (
    DeleteResult,
    EventListEnvelope,
    EventView,
    EventWriteBody,
    EventWriteResult,
)
from app.event_service import (
    create_event,
    delete_event,
    delete_events,
    event_view,
    get_event,
    list_events,
    update_event,
)
from app.policy import PolicyUnavailable
from app.report_schema import (
    ObservationAdmissionView,
    ObservationCountView,
    ObservationListEnvelope,
    PaginationMeta,
)
from app.reports import admissions, delete_reports, public_report, store
from app.schemas import (
    NAMESPACE_PATTERN,
    MapObjectCreateBody,
    MapObjectDeleteResult,
    MapObjectListView,
    MapObjectReplacementView,
    MapObjectUpdateBody,
    MapObjectView,
)
from app.sp_security import security, track_configured
from app.weather_service import (
    all_event_ids,
    cutoff_from_hours,
    event_ids_older_than,
    read_stored_weather,
    read_weather,
    weather_ids_for,
)

router = APIRouter()

_NAMESPACE_RE = re.compile(NAMESPACE_PATTERN)


@dataclass(frozen=True)
class Principal:
    subject_id: str
    role: str


def timing_safe_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "observations"}


def _authenticate(authorization: str | None) -> Principal:
    if authorization is not None:
        scheme, separator, token = authorization.partition(" ")
        if separator and scheme.lower() == "bearer":
            if settings.admin_token and timing_safe_eq(token, settings.admin_token):
                return Principal(subject_id="local-admin", role="admin")
            if settings.viewer_token and timing_safe_eq(token, settings.viewer_token):
                return Principal(subject_id="local-viewer", role="viewer")
            note_audit(
                operation="observations.api",
                reason="credential_unrecognized",
                mechanism="bearer",
            )
            raise HTTPException(status_code=401, detail="valid local access token required")
        note_audit(
            operation="observations.api",
            reason="credential_missing",
            mechanism="bearer",
        )
    else:
        note_audit(
            operation="observations.api",
            reason="credential_missing",
            mechanism="bearer",
        )
    raise HTTPException(status_code=401, detail="valid local access token required")


def require_policy(action: str, resource_type: str = "map_objects"):
    def dependency(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> Principal:
        principal = _authenticate(authorization)
        note_principal(principal.subject_id)
        track_configured(principal.subject_id)
        resource: dict[str, str] = {"type": resource_type}
        resource_id = request.path_params.get("object_id") or request.path_params.get("event_id")
        if resource_id is not None:
            resource["id"] = resource_id
        decision_input = {
            "subject": {
                "id": principal.subject_id,
                "role": principal.role,
                "authenticated": True,
            },
            "action": action,
            "resource": resource,
            "context": {},
        }
        try:
            allowed = policy.evaluate(decision_input)
        except PolicyUnavailable as exc:
            security.note_policy_unavailable()
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not allowed:
            note_audit(
                operation="observations.api",
                reason="not_authorized",
                mechanism="bearer",
            )
            raise HTTPException(status_code=403, detail="access denied by policy")
        return principal

    return dependency


@router.get(
    "/api/v1/observations/components/database/details",
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def observations_database(db: Session = Depends(get_db)) -> dict:
    """Internal database diagnostic for Operations.

    Same component-details shape Hub exposes for bootstrap.db. Operations calls
    this on the Observations container with the admin token. Nginx does not
    publish the route. There is no separate database permission.
    """
    return database_status(db)


def _optional_namespace(namespace: str | None) -> str | None:
    if namespace is None:
        return None
    if not _NAMESPACE_RE.fullmatch(namespace):
        raise HTTPException(status_code=422, detail="invalid namespace")
    return namespace


@router.get("/api/v1/map-objects", response_model=MapObjectListView)
def list_map_objects(
    namespace: str | None = Query(default=None),
    include_content: bool = Query(
        default=True,
        description=(
            "When false, omit content bodies and return metadata only "
            "(for map dataset discovery)."
        ),
    ),
    _: Principal = Depends(require_policy("map_objects.read")),
    db: Session = Depends(get_db),
) -> MapObjectListView:
    objects = service.list_map_objects(
        db,
        namespace=_optional_namespace(namespace),
        include_content=include_content,
    )
    return MapObjectListView(objects=objects, count=len(objects))


@router.post("/api/v1/map-objects", response_model=MapObjectView)
def create_map_object(
    body: MapObjectCreateBody,
    principal: Principal = Depends(require_policy("map_objects.write")),
    db: Session = Depends(get_db),
) -> MapObjectView:
    return service.create_map_object(
        db,
        namespace=body.namespace,
        content=body.content,
        ttl_seconds=body.ttl_seconds,
        created_by=principal.subject_id,
        created_role=principal.role,
    )


@router.put(
    "/api/v1/map-objects",
    response_model=MapObjectReplacementView,
    dependencies=[Depends(require_policy("map_objects.delete"))],
)
def replace_map_layer(
    body: MapObjectCreateBody,
    principal: Principal = Depends(require_policy("map_objects.write")),
    db: Session = Depends(get_db),
) -> MapObjectReplacementView:
    """Atomically replace a layer within its namespace and dataset."""
    return service.replace_map_layer(
        db, namespace=body.namespace, content=body.content, ttl_seconds=body.ttl_seconds,
        created_by=principal.subject_id, created_role=principal.role,
    )


@router.get("/api/v1/map-objects/{object_id}", response_model=MapObjectView)
def get_map_object(
    object_id: str,
    _: Principal = Depends(require_policy("map_objects.read")),
    db: Session = Depends(get_db),
) -> MapObjectView:
    return service.get_map_object(db, object_id)


@router.put("/api/v1/map-objects/{object_id}", response_model=MapObjectView)
def update_map_object(
    object_id: str,
    body: MapObjectUpdateBody,
    _: Principal = Depends(require_policy("map_objects.write")),
    db: Session = Depends(get_db),
) -> MapObjectView:
    return service.update_map_object(
        db,
        object_id,
        content=body.content,
        ttl_seconds=body.ttl_seconds,
    )


@router.delete(
    "/api/v1/map-objects/{object_id}", response_model=MapObjectDeleteResult
)
def delete_map_object(
    object_id: str,
    _: Principal = Depends(require_policy("map_objects.delete")),
    db: Session = Depends(get_db),
) -> MapObjectDeleteResult:
    return MapObjectDeleteResult(deleted=service.delete_map_object(db, object_id))


@router.delete("/api/v1/map-objects", response_model=MapObjectDeleteResult)
def clear_map_objects(
    namespace: str | None = Query(default=None),
    _: Principal = Depends(require_policy("map_objects.delete")),
    db: Session = Depends(get_db),
) -> MapObjectDeleteResult:
    return MapObjectDeleteResult(
        deleted=service.clear_map_objects(db, namespace=_optional_namespace(namespace))
    )


@router.get(
    "/api/v1/observations/count",
    response_model=ObservationCountView,
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def count_observations(
    node_id: str | None = None,
    observation_id: str | None = None,
    db: Session = Depends(get_db),
) -> ObservationCountView:
    node = node_id.upper() if node_id is not None else None
    return ObservationCountView(
        total=store.count(db, node_id=node, observation_id=observation_id),
        unique_observations=store.count_unique(db, node_id=node, observation_id=observation_id, per_device=False),
    )


@router.get(
    "/api/v1/observations",
    response_model=ObservationListEnvelope,
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def list_observations(
    node_id: str | None = None,
    observation_id: str | None = None,
    page: int = Query(default=1, ge=1, description="1-based page index"),
    page_size: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Reports per page (default 200, max 500)",
    ),
    limit: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Deprecated alias for page_size",
    ),
    order: ListOrder = Query(
        default="newest",
        description="newest = received_time_utc DESC; oldest = ASC",
    ),
    snapshot_id: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Optional freeze boundary (Observation.id). Reuse pagination.snapshot_id "
            "from a prior page to avoid duplicates when new reports arrive."
        ),
    ),
    received_from: AwareDatetime | None = None,
    received_before: AwareDatetime | None = None,
    db: Session = Depends(get_db),
) -> ObservationListEnvelope:
    """List observation reports with a JSON pagination envelope."""
    try:
        result = store.page(
            db,
            node_id=node_id.upper() if node_id is not None else None,
            observation_id=observation_id,
            page=page,
            page_size=page_size or limit or DEFAULT_PAGE_SIZE,
            order=order,
            snapshot_id=snapshot_id,
            received_from=received_from,
            received_before=received_before,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ObservationListEnvelope(
        pagination=PaginationMeta(
            total_count=result.total, page=result.page, page_size=result.page_size,
            total_pages=result.total_pages, order=result.order, snapshot_id=result.snapshot_id,
        ),
        reports=[public_report(row) for row in result.items],
    )


@router.get(
    "/api/v1/observations/components/reports/summary",
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def report_summary(db: Session = Depends(get_db)) -> dict:
    latest = store.latest(db)
    if latest is not None and latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    return {
        "observation_count": store.count(db),
        "latest_observation_at": latest.isoformat() if latest is not None else None,
    }


@router.get(
    "/api/v1/observations/components/reports/{node_id}/admission",
    response_model=ObservationAdmissionView,
    summary="Read server-measured report admission statistics",
    dependencies=[Depends(require_policy("observations.read", "observations"))],
)
def report_admission(node_id: str, db: Session = Depends(get_db)) -> ObservationAdmissionView:
    """Return admission totals and rolling buckets independently of report retention."""
    return admissions.view(db, node_id.upper(), datetime.now(UTC))


@router.get(
    "/api/v1/events",
    response_model=EventListEnvelope,
    dependencies=[Depends(require_policy("events.read", "events"))],
)
def read_events(
    state: str | None = None,
    device_id: str | None = None,
    observation_id: str | None = None,
    analysis_ref: str | None = None,
    interval_from: AwareDatetime | None = None,
    interval_until: AwareDatetime | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=MAX_PAGE_SIZE),
    order: ListOrder = Query(default="newest"),
    snapshot_id: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
) -> EventListEnvelope:
    """List Events. snapshot_id freezes which rows are included, not later edits."""
    result = list_events(
        db,
        state=state,
        device_id=device_id,
        observation_id=observation_id,
        analysis_ref=analysis_ref,
        interval_from=interval_from,
        interval_until=interval_until,
        page=page,
        page_size=page_size,
        order=order,
        snapshot_id=snapshot_id,
    )
    ids = weather_ids_for(db, [item.event_id for item in result.items])
    return EventListEnvelope(
        pagination=PaginationMeta(
            total_count=result.total,
            page=result.page,
            page_size=result.page_size,
            total_pages=result.total_pages,
            order=result.order,
            snapshot_id=result.snapshot_id,
        ),
        events=[event_view(item, ids.get(item.event_id, [])) for item in result.items],
    )


@router.post(
    "/api/v1/events",
    response_model=EventWriteResult,
    status_code=201,
)
def post_event(
    body: EventWriteBody,
    _: Principal = Depends(require_policy("events.write", "events")),
    db: Session = Depends(get_db),
) -> EventWriteResult:
    return create_event(db, body)


@router.get(
    "/api/v1/events/{event_id}",
    response_model=EventView,
    dependencies=[Depends(require_policy("events.read", "events"))],
)
def read_event(event_id: str, db: Session = Depends(get_db)) -> EventView:
    return get_event(db, event_id)


@router.put(
    "/api/v1/events/{event_id}",
    response_model=EventWriteResult,
)
def put_event(
    event_id: str,
    body: EventWriteBody,
    _: Principal = Depends(require_policy("events.write", "events")),
    db: Session = Depends(get_db),
) -> EventWriteResult:
    return update_event(db, event_id, body)


@router.delete(
    "/api/v1/events/{event_id}",
    response_model=DeleteResult,
)
def remove_event(
    event_id: str,
    _: Principal = Depends(require_policy("events.admin", "events")),
    db: Session = Depends(get_db),
) -> DeleteResult:
    delete_event(db, event_id)
    return DeleteResult(deleted=1, remaining=len(all_event_ids(db)))


@router.delete(
    "/api/v1/events",
    response_model=DeleteResult,
)
def remove_events(
    older_than_hours: float | None = Query(default=None, ge=0),
    _: Principal = Depends(require_policy("events.admin", "events")),
    db: Session = Depends(get_db),
) -> DeleteResult:
    if older_than_hours is None or older_than_hours == 0:
        selected = all_event_ids(db)
    else:
        selected = event_ids_older_than(db, cutoff_from_hours(older_than_hours))
    deleted = delete_events(db, selected)
    return DeleteResult(deleted=deleted, remaining=len(all_event_ids(db)))


@router.get(
    "/api/v1/weather",
    dependencies=[Depends(require_policy("weather.read", "weather"))],
)
def get_weather(
    latitude: float | None = Query(default=None, ge=-90, le=90),
    longitude: float | None = Query(default=None, ge=-180, le=180),
    at: AwareDatetime | None = None,
    ensure: bool = False,
    record_id: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Weather for one geographic point, or one stored record.

    ``record_id`` returns that historical record and does not contact the supplier.
    A point query snaps coordinates to the configured grid. ``ensure=true`` may
    retrieve a missing hour; Event Details must not set it.
    """
    if record_id:
        return read_stored_weather(db, record_id)
    if latitude is None or longitude is None:
        raise HTTPException(status_code=422, detail="latitude and longitude are required")
    return read_weather(db, latitude=latitude, longitude=longitude, at=at, ensure=ensure)


@router.delete(
    "/api/v1/observations",
    response_model=DeleteResult,
)
def remove_observations(
    node_id: str | None = None,
    observation_id: str | None = None,
    older_than_hours: float | None = Query(default=None, ge=0),
    _: Principal = Depends(require_policy("observations.admin", "observations")),
    db: Session = Depends(get_db),
) -> DeleteResult:
    if (node_id is None) != (observation_id is None):
        raise HTTPException(status_code=422, detail="provide both node_id and observation_id")
    if older_than_hours is not None and node_id is not None:
        raise HTTPException(status_code=422, detail="selectors cannot be combined with older_than_hours")
    received_before = None
    if older_than_hours not in (None, 0):
        received_before = cutoff_from_hours(older_than_hours)
    deleted, remaining = delete_reports(
        db, node_id=node_id.upper() if node_id else None, observation_id=observation_id,
        received_before=received_before,
    )
    return DeleteResult(deleted=deleted, remaining=remaining)
