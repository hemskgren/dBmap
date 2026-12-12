"""Observations integration of SP Weather and Event weather references.

SP Event and SP Weather stay independent. This module coordinates them.
"""

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sensor_platform.weather import WeatherStore
from sensor_platform.weather.provider import OpenMeteoAdapter
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Event, EventWeatherRef, WeatherRecord, WeatherSupplier

_store: WeatherStore | None = None


def weather_store() -> WeatherStore:
    global _store
    if _store is None or _store.cell_km != settings.weather_cell_km:
        _store = WeatherStore(
            WeatherSupplier,
            WeatherRecord,
            OpenMeteoAdapter(
                forecast_url=settings.weather_forecast_base_url,
                archive_url=settings.weather_archive_base_url,
                timeout_s=settings.weather_timeout_s,
            ),
            cell_km=settings.weather_cell_km,
            cache_ttl_s=settings.weather_cache_ttl_s,
            live_max_age_hours=settings.weather_live_max_age_hours,
        )
    return _store


def read_weather(
    db: Session, *, latitude: float, longitude: float, at: datetime | None, ensure: bool,
) -> dict:
    if not settings.weather_enabled:
        raise HTTPException(status_code=404, detail="weather is disabled")
    snapshot = weather_store().resolve(
        db, latitude=latitude, longitude=longitude, at=at or datetime.now(UTC), ensure=ensure,
    )
    return snapshot.as_dict()


def read_stored_weather(db: Session, record_id: str) -> dict:
    """Return one stored weather record. This does not contact the supplier."""
    if not settings.weather_enabled:
        raise HTTPException(status_code=404, detail="weather is disabled")
    store = weather_store()
    row = store.get(db, record_id)
    if row is None:
        raise HTTPException(status_code=404, detail="weather record not found")
    supplier = db.scalar(
        select(WeatherSupplier).where(WeatherSupplier.supplier_id == row.supplier_id)
    )
    if supplier is None:
        raise HTTPException(status_code=404, detail="weather record not found")
    return store._snapshot(row, supplier, from_cache=True, availability="ok").as_dict()


def weather_ids_for(db: Session, event_ids: list[str]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {event_id: [] for event_id in event_ids}
    if not event_ids:
        return grouped
    rows = db.execute(
        select(EventWeatherRef.event_id, EventWeatherRef.weather_record_id)
        .where(EventWeatherRef.event_id.in_(event_ids))
        .order_by(EventWeatherRef.id)
    )
    for event_id, record_id in rows:
        grouped.setdefault(event_id, []).append(record_id)
    return grouped


def link_weather(db: Session, event_id: str, record_ids: list[str]) -> None:
    """Add a reference for a validity hour the Event does not already cover.

    An existing reference for that hour stays. The same pair is not inserted twice.
    """
    if not record_ids:
        return
    covered = set(db.scalars(
        select(WeatherRecord.valid_from)
        .join(EventWeatherRef, EventWeatherRef.weather_record_id == WeatherRecord.record_id)
        .where(EventWeatherRef.event_id == event_id)
    ))
    seen = set(db.scalars(
        select(EventWeatherRef.weather_record_id).where(EventWeatherRef.event_id == event_id)
    ))
    for record_id in record_ids:
        if record_id in seen:
            continue
        record = db.scalar(select(WeatherRecord).where(WeatherRecord.record_id == record_id))
        if record is None:
            raise HTTPException(status_code=422, detail="unknown weather record")
        if record.valid_from in covered:
            continue
        db.add(EventWeatherRef(event_id=event_id, weather_record_id=record_id))
        covered.add(record.valid_from)
        seen.add(record_id)
    db.flush()


def release_weather(db: Session, event_id: str) -> None:
    """Drop this Event's weather references and records nobody else still uses."""
    record_ids = list(db.scalars(
        select(EventWeatherRef.weather_record_id).where(EventWeatherRef.event_id == event_id)
    ))
    db.execute(delete(EventWeatherRef).where(EventWeatherRef.event_id == event_id))
    for record_id in record_ids:
        remaining = db.scalar(
            select(func.count()).select_from(EventWeatherRef).where(
                EventWeatherRef.weather_record_id == record_id,
            )
        )
        if not remaining:
            weather_store().delete_record(db, record_id)
    db.flush()


def event_ids_older_than(db: Session, cutoff: datetime) -> list[str]:
    return list(db.scalars(
        select(Event.event_id).where(
            Event.interval_end_utc.is_not(None),
            Event.interval_end_utc < cutoff,
        )
    ))


def all_event_ids(db: Session) -> list[str]:
    return list(db.scalars(select(Event.event_id)))


def cutoff_from_hours(hours: float, *, now: datetime | None = None) -> datetime:
    if hours < 0:
        raise HTTPException(status_code=422, detail="older_than_hours must be at least zero")
    return (now or datetime.now(UTC)) - timedelta(hours=hours)
