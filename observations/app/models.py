from datetime import datetime

from sensor_platform.event import EventColumns, EventMemberColumns
from sensor_platform.observation import ReportColumns
from sensor_platform.observation.counters import AdmissionBucket, AdmissionTotals
from sensor_platform.weather import WeatherRecordColumns, WeatherSupplierColumns
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class MapObject(Base):
    """Ephemeral script-uploaded data. Not used for persistent analysis records."""

    __tablename__ = "map_objects"
    __table_args__ = (
        Index("ix_map_objects_expires_at", "expires_at"),
        Index("ix_map_objects_namespace", "namespace"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(64), nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    content_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_role: Mapped[str] = mapped_column(String(16), nullable=False)


class Observation(ReportColumns, Base):
    """An authenticated and validated dBmap report."""


class ObservationAdmissionTotals(AdmissionTotals, Base):
    pass


class ObservationAdmissionBucket(AdmissionBucket, Base):
    pass


class Event(EventColumns, Base):
    """A persistent Event. Membership and analysis live beside it, not in reports."""


class EventMember(EventMemberColumns, Base):
    """Device and Observation reference for one Event."""


class WeatherSupplier(WeatherSupplierColumns, Base):
    """Stable weather provider identity. An id is never reused for another provider."""


class WeatherRecord(WeatherRecordColumns, Base):
    """One retrieved weather sample for a supplier, cell, and validity hour."""


class EventWeatherRef(Base):
    """Event identity pointing at a weather record. Measurements stay on the record."""

    __tablename__ = "event_weather_refs"
    __table_args__ = (
        UniqueConstraint("event_id", "weather_record_id", name="uq_event_weather_ref"),
        Index("ix_event_weather_refs_record", "weather_record_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    weather_record_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("weather_records.record_id"), nullable=False,
    )
