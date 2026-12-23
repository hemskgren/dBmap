"""Monitor tables. The host declarative base keeps them in its database metadata."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column


def bind_monitor_models(base):
    """Declare the monitor tables on the host's SQLAlchemy base exactly once."""

    class DeviceMonitorCheckpoint(base):
        __tablename__ = "device_monitor_checkpoints"

        hub_id: Mapped[str] = mapped_column(String(64), primary_key=True)
        last_check_at: Mapped[str] = mapped_column(String(40))
        diagnostics: Mapped[str | None] = mapped_column(Text, nullable=True)
        gaps_reliable_after: Mapped[str | None] = mapped_column(String(40), nullable=True)

    class DeviceMonitorGap(base):
        """One host-wide monitoring interruption. Not copied onto each device."""

        __tablename__ = "device_monitor_gaps"
        __table_args__ = (
            Index("ix_device_monitor_gaps_hub_ended", "hub_id", "ended_at"),
        )

        gap_id: Mapped[str] = mapped_column(
            String(36), primary_key=True, default=lambda: str(uuid4())
        )
        hub_id: Mapped[str] = mapped_column(String(64), index=True)
        started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
        ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
        reason: Mapped[str] = mapped_column(String(32))
        basis: Mapped[str] = mapped_column(String(32), default="since_last_checkpoint")

    class DeviceMonitorSample(base):
        """Sparse connectivity samples. Administrative exclusion is one of the states."""

        __tablename__ = "device_monitor_samples"
        __table_args__ = (
            Index("ix_device_monitor_samples_node_observed", "node_id", "observed_at"),
            CheckConstraint(
                "overall_availability IN "
                "('available', 'degraded', 'unavailable', 'unobserved', 'excluded')"
            ),
            CheckConstraint(
                "overall_health IN ('healthy', 'degraded', 'unhealthy', 'unknown')"
            ),
        )

        sample_id: Mapped[str] = mapped_column(
            String(36), primary_key=True, default=lambda: str(uuid4())
        )
        hub_id: Mapped[str] = mapped_column(String(64), index=True)
        node_id: Mapped[str] = mapped_column(String(64), index=True)
        observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
        overall_availability: Mapped[str] = mapped_column(String(16))
        overall_health: Mapped[str] = mapped_column(String(16), default="unknown")
        source: Mapped[str] = mapped_column(String(32), default="hub_observed")

    class DeviceMonitorEvent(base):
        __tablename__ = "device_monitor_events"
        __table_args__ = (
            Index("ix_device_monitor_events_node_occurred", "node_id", "occurred_at"),
            CheckConstraint("certainty IN ('confirmed', 'inferred')"),
        )

        event_id: Mapped[str] = mapped_column(
            String(36), primary_key=True, default=lambda: str(uuid4())
        )
        event_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", index=True)
        hub_id: Mapped[str] = mapped_column(String(64), index=True)
        node_id: Mapped[str] = mapped_column(String(64), index=True)
        occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
        observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
        event_type: Mapped[str] = mapped_column(String(64))
        previous_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
        new_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
        reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
        source: Mapped[str] = mapped_column(String(32), default="hub_observed")
        certainty: Mapped[str] = mapped_column(String(16), default="confirmed")

    return (
        DeviceMonitorCheckpoint,
        DeviceMonitorGap,
        DeviceMonitorSample,
        DeviceMonitorEvent,
    )
