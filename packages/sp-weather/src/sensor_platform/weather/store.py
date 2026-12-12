"""Cache weather by supplier, geographic cell, and validity hour.

A later retrieval inserts a new row. It does not rewrite an earlier record.
Concurrent callers for the same identity share one provider request.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .grid import WeatherCell, cell_for
from .model import WeatherRecordColumns, WeatherSupplierColumns
from .provider import (
    OPEN_METEO_ATTRIBUTION,
    OPEN_METEO_ID,
    OPEN_METEO_LICENSE,
    OPEN_METEO_NAME,
    OpenMeteoAdapter,
    WeatherProviderError,
    WeatherSample,
)

_inflight: set[tuple[str, str, str, str]] = set()
_inflight_lock = threading.Lock()
_wait = threading.Condition(_inflight_lock)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def hour_bucket(value: datetime) -> datetime:
    aware = _utc(value)
    return aware.replace(minute=0, second=0, microsecond=0)


def source_mode_for(
    event_time: datetime, *, now: datetime, live_max_age_hours: float,
) -> str:
    age = _utc(now) - _utc(event_time)
    if timedelta(hours=-1) <= age <= timedelta(hours=live_max_age_hours):
        return "live"
    return "historical"


@dataclass(frozen=True)
class WeatherSnapshot:
    record_id: str | None
    supplier_id: str
    supplier_code: int | None
    condition: str | None
    cell_id: str | None
    cell_km: float
    latitude: float
    longitude: float
    valid_from: datetime | None
    valid_until: datetime | None
    retrieved_at: datetime | None
    source_mode: str | None
    availability: str
    from_cache: bool
    temperature_c: float | None
    relative_humidity_pct: float | None
    wind_speed_ms: float | None
    wind_direction_deg: float | None
    wind_gusts_ms: float | None
    pressure_hpa: float | None
    precipitation_mm: float | None
    attribution: str
    license_url: str

    def as_dict(self) -> dict[str, Any]:
        def stamp(value: datetime | None) -> str | None:
            return _utc(value).isoformat() if value is not None else None

        return {
            "record_id": self.record_id,
            "supplier_id": self.supplier_id,
            "supplier_code": self.supplier_code,
            "condition": self.condition,
            "cell_id": self.cell_id,
            "cell_km": self.cell_km,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "valid_from": stamp(self.valid_from),
            "valid_until": stamp(self.valid_until),
            "retrieved_at": stamp(self.retrieved_at),
            "source_mode": self.source_mode,
            "availability": self.availability,
            "from_cache": self.from_cache,
            "temperature_c": self.temperature_c,
            "relative_humidity_pct": self.relative_humidity_pct,
            "wind_speed_ms": self.wind_speed_ms,
            "wind_direction_deg": self.wind_direction_deg,
            "wind_gusts_ms": self.wind_gusts_ms,
            "pressure_hpa": self.pressure_hpa,
            "precipitation_mm": self.precipitation_mm,
            "attribution": self.attribution,
            "license_url": self.license_url,
        }


def ensure_supplier(
    db: Session,
    supplier_model: type[WeatherSupplierColumns],
    *,
    supplier_id: str = OPEN_METEO_ID,
    name: str = OPEN_METEO_NAME,
    attribution: str = OPEN_METEO_ATTRIBUTION,
    license_url: str = OPEN_METEO_LICENSE,
) -> WeatherSupplierColumns:
    row = db.get(supplier_model, supplier_id)
    if row is not None:
        return row
    row = supplier_model(
        supplier_id=supplier_id, name=name, attribution=attribution, license_url=license_url,
    )
    db.add(row)
    db.flush()
    return row


class WeatherStore:
    def __init__(
        self,
        supplier_model: type[WeatherSupplierColumns],
        record_model: type[WeatherRecordColumns],
        adapter: OpenMeteoAdapter,
        *,
        cell_km: float,
        cache_ttl_s: float,
        live_max_age_hours: float,
    ) -> None:
        self.supplier_model = supplier_model
        self.record_model = record_model
        self.adapter = adapter
        self.cell_km = cell_km
        self.cache_ttl_s = cache_ttl_s
        self.live_max_age_hours = live_max_age_hours

    def resolve(
        self,
        db: Session,
        *,
        latitude: float,
        longitude: float,
        at: datetime,
        ensure: bool,
        now: datetime | None = None,
    ) -> WeatherSnapshot:
        moment = _utc(now or datetime.now(UTC))
        cell = cell_for(latitude, longitude, self.cell_km)
        hour = hour_bucket(at)
        mode = source_mode_for(at, now=moment, live_max_age_hours=self.live_max_age_hours)
        supplier = ensure_supplier(db, self.supplier_model)
        db.commit()
        current = self._latest(db, supplier.supplier_id, cell, hour)
        if current is not None and self._fresh(current, moment):
            return self._snapshot(current, supplier, from_cache=True, availability="ok")
        if not ensure:
            if current is None:
                return self._unavailable(supplier, cell)
            return self._snapshot(current, supplier, from_cache=True, availability="stale")
        key = (supplier.supplier_id, cell.cell_id, hour.isoformat(), mode)
        owner = False
        with _wait:
            while key in _inflight:
                _wait.wait(timeout=self.adapter.timeout_s + 1)
                current = self._latest(db, supplier.supplier_id, cell, hour)
                if current is not None and self._fresh(current, moment):
                    return self._snapshot(current, supplier, from_cache=True, availability="ok")
            _inflight.add(key)
            owner = True
        try:
            current = self._latest(db, supplier.supplier_id, cell, hour)
            if current is not None and self._fresh(current, moment):
                return self._snapshot(current, supplier, from_cache=True, availability="ok")
            try:
                sample = self.adapter.fetch(
                    latitude=cell.latitude, longitude=cell.longitude, hour=hour, source_mode=mode,
                )
            except WeatherProviderError:
                if current is None:
                    return self._unavailable(supplier, cell)
                return self._snapshot(current, supplier, from_cache=True, availability="stale")
            row = self._insert(db, supplier.supplier_id, cell, hour, mode, sample, retrieved_at=moment)
            db.commit()
            return self._snapshot(row, supplier, from_cache=False, availability="ok")
        finally:
            if owner:
                with _wait:
                    _inflight.discard(key)
                    _wait.notify_all()

    def get(self, db: Session, record_id: str) -> WeatherRecordColumns | None:
        return db.scalar(select(self.record_model).where(self.record_model.record_id == record_id))

    def delete_record(self, db: Session, record_id: str) -> None:
        row = self.get(db, record_id)
        if row is not None:
            db.delete(row)

    def _latest(
        self, db: Session, supplier_id: str, cell: WeatherCell, hour: datetime,
    ) -> WeatherRecordColumns | None:
        model = self.record_model
        return db.scalar(
            select(model)
            .where(
                model.supplier_id == supplier_id,
                model.cell_id == cell.cell_id,
                model.valid_from == hour,
            )
            .order_by(model.retrieved_at.desc())
        )

    def _fresh(self, row: WeatherRecordColumns, now: datetime) -> bool:
        return (_utc(now) - _utc(row.retrieved_at)) <= timedelta(seconds=self.cache_ttl_s)

    def _insert(
        self, db: Session, supplier_id: str, cell: WeatherCell, hour: datetime,
        mode: str, sample: WeatherSample, retrieved_at: datetime,
    ) -> WeatherRecordColumns:
        row = self.record_model(
            record_id=str(uuid4()),
            supplier_id=supplier_id,
            cell_id=cell.cell_id,
            cell_km=cell.cell_km,
            latitude=cell.latitude,
            longitude=cell.longitude,
            supplier_code=sample.supplier_code,
            condition=sample.condition,
            valid_from=hour,
            valid_until=hour + timedelta(hours=1),
            retrieved_at=retrieved_at,
            source_mode=mode,
            temperature_c=sample.temperature_c,
            relative_humidity_pct=sample.relative_humidity_pct,
            wind_speed_ms=sample.wind_speed_ms,
            wind_direction_deg=sample.wind_direction_deg,
            wind_gusts_ms=sample.wind_gusts_ms,
            pressure_hpa=sample.pressure_hpa,
            precipitation_mm=sample.precipitation_mm,
        )
        db.add(row)
        db.flush()
        return row

    def _snapshot(
        self, row: WeatherRecordColumns, supplier: WeatherSupplierColumns, *,
        from_cache: bool, availability: str,
    ) -> WeatherSnapshot:
        return WeatherSnapshot(
            record_id=row.record_id,
            supplier_id=row.supplier_id,
            supplier_code=row.supplier_code,
            condition=row.condition,
            cell_id=row.cell_id,
            cell_km=row.cell_km,
            latitude=row.latitude,
            longitude=row.longitude,
            valid_from=_utc(row.valid_from),
            valid_until=_utc(row.valid_until),
            retrieved_at=_utc(row.retrieved_at),
            source_mode=row.source_mode,
            availability=availability,
            from_cache=from_cache,
            temperature_c=row.temperature_c,
            relative_humidity_pct=row.relative_humidity_pct,
            wind_speed_ms=row.wind_speed_ms,
            wind_direction_deg=row.wind_direction_deg,
            wind_gusts_ms=row.wind_gusts_ms,
            pressure_hpa=row.pressure_hpa,
            precipitation_mm=row.precipitation_mm,
            attribution=supplier.attribution,
            license_url=supplier.license_url,
        )

    def _unavailable(self, supplier: WeatherSupplierColumns, cell: WeatherCell) -> WeatherSnapshot:
        return WeatherSnapshot(
            record_id=None, supplier_id=supplier.supplier_id, supplier_code=None, condition=None,
            cell_id=cell.cell_id, cell_km=cell.cell_km, latitude=cell.latitude,
            longitude=cell.longitude, valid_from=None, valid_until=None, retrieved_at=None,
            source_mode=None, availability="unavailable", from_cache=False,
            temperature_c=None, relative_humidity_pct=None, wind_speed_ms=None,
            wind_direction_deg=None, wind_gusts_ms=None, pressure_hpa=None,
            precipitation_mm=None, attribution=supplier.attribution, license_url=supplier.license_url,
        )
