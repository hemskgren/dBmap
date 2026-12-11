"""Persistent Event rows and Observation membership references.

The integer ``id`` is the pagination snapshot boundary. ``event_id`` is the
stable identity and does not change when membership, state, or analysis
content changes. Membership stores device and Observation identifiers only.
"""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column


class EventColumns:
    """One Event. Analysis content is an opaque JSON object."""

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_events_event_id"),
        Index("ix_events_state", "state"),
        Index("ix_events_updated_at", "updated_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    interval_start_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interval_end_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    analysis_ref: Mapped[str | None] = mapped_column(String(128))
    analysis_json: Mapped[str] = mapped_column(Text, nullable=False)


class EventMemberColumns:
    """One device plus Observation reference belonging to an Event."""

    __tablename__ = "event_members"
    __table_args__ = (
        UniqueConstraint(
            "event_id",
            "device_id",
            "observation_id",
            name="uq_event_members_identity",
        ),
        Index("ix_event_members_observation", "device_id", "observation_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("events.event_id"), nullable=False, index=True
    )
    device_id: Mapped[str] = mapped_column(String(128), nullable=False)
    observation_id: Mapped[str] = mapped_column(String(128), nullable=False)
