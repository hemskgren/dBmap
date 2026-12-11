"""Reusable persistence for reports with host-validated opaque JSON payloads."""

from datetime import UTC, datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class ReportColumns:
    """One Observation report. Dedup key: (node_id, sequence_number)."""

    __tablename__ = "observations"
    __table_args__ = (
        UniqueConstraint(
            "node_id",
            "sequence_number",
            name="uq_observations_node_sequence",
        ),
        Index("ix_observations_observation_id", "observation_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    observation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_time_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True
    )
    received_time_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    payload_json: Mapped[str] = mapped_column(Text)
