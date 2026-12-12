"""Observations adapter over SP Event storage."""

from datetime import datetime

from fastapi import HTTPException
from sensor_platform.event import EventRevision, EventStore, MemberRef, RevisionRejected
from sensor_platform.observation.pagination import DEFAULT_PAGE_SIZE, ListOrder
from sqlalchemy.orm import Session

from app.event_schema import (
    EventMemberView,
    EventView,
    EventWriteBody,
    EventWriteResult,
)
from app.models import Event, EventMember
from app.weather_service import link_weather, release_weather, weather_ids_for

store = EventStore(Event, EventMember)


def event_view(event, weather_record_ids: list[str] | None = None) -> EventView:
    return EventView(
        event_id=event.event_id,
        state=event.state,
        interval_start_utc=event.interval_start_utc,
        interval_end_utc=event.interval_end_utc,
        created_at=event.created_at,
        updated_at=event.updated_at,
        promoted_at=event.promoted_at,
        analysis_ref=event.analysis_ref,
        members=[
            EventMemberView(device_id=member.device_id, observation_id=member.observation_id)
            for member in event.members
        ],
        analysis=event.analysis,
        weather_record_ids=list(weather_record_ids or []),
    )


def _revision(body: EventWriteBody) -> EventRevision:
    return EventRevision(
        state=body.state,
        members=tuple(
            MemberRef(member.device_id, member.observation_id) for member in body.members
        ),
        interval_start_utc=body.interval_start_utc,
        interval_end_utc=body.interval_end_utc,
        analysis_ref=body.analysis_ref,
        analysis=body.analysis,
        promoted_at=body.promoted_at,
    )


def list_events(
    db: Session,
    *,
    state: str | None,
    device_id: str | None,
    observation_id: str | None,
    analysis_ref: str | None,
    interval_from: datetime | None,
    interval_until: datetime | None,
    page: int,
    page_size: int | None,
    order: ListOrder,
    snapshot_id: int | None,
):
    try:
        return store.page(
            db,
            state=state,
            device_id=device_id,
            observation_id=observation_id,
            analysis_ref=analysis_ref,
            interval_from=interval_from,
            interval_until=interval_until,
            page=page,
            page_size=page_size or DEFAULT_PAGE_SIZE,
            order=order,
            snapshot_id=snapshot_id,
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def get_event(db: Session, event_id: str) -> EventView:
    event = store.get(db, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    return event_view(event, weather_ids_for(db, [event_id]).get(event_id, []))


def create_event(db: Session, body: EventWriteBody) -> EventWriteResult:
    try:
        event = store.create(db, _revision(body))
        link_weather(db, event.event_id, body.weather_record_ids)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return EventWriteResult(
        outcome="created",
        event=event_view(event, weather_ids_for(db, [event.event_id]).get(event.event_id, [])),
    )


def update_event(db: Session, event_id: str, body: EventWriteBody) -> EventWriteResult:
    try:
        result = store.apply(db, event_id, _revision(body))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="event not found") from exc
    except RevisionRejected as exc:
        detail = (
            "promoted event cannot return to candidate"
            if exc.reason == "demotion"
            else "event membership cannot shrink"
        )
        raise HTTPException(status_code=409, detail=detail) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    link_weather(db, event_id, body.weather_record_ids)
    db.commit()
    return EventWriteResult(
        outcome=result.outcome,
        previous_state=result.previous_state,
        event=event_view(
            result.event, weather_ids_for(db, [event_id]).get(event_id, []),
        ),
    )


def delete_event(db: Session, event_id: str) -> None:
    if store.get(db, event_id) is None:
        raise HTTPException(status_code=404, detail="event not found")
    release_weather(db, event_id)
    store.delete(db, event_id)
    db.commit()


def delete_events(db: Session, event_ids: list[str]) -> int:
    deleted = 0
    for event_id in event_ids:
        if store.get(db, event_id) is None:
            continue
        release_weather(db, event_id)
        if store.delete(db, event_id):
            deleted += 1
    db.commit()
    return deleted
