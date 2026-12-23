"""In-process host for the device monitor. No Hub, product, or broker models."""

from datetime import UTC, datetime

from sensor_platform.device_monitor.runtime import install as _install
from sensor_platform.device_monitor.schema import bind_monitor_models
from sqlalchemy import DateTime, String, Text, create_engine, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Settings:
    device_monitor_enabled = True
    hub_id = "local-test"
    device_monitor_gap_threshold_s = 120
    device_online_window_s = 90
    device_monitor_retention_days = 90
    device_monitor_max_samples_per_device = 500
    device_monitor_max_events_per_device = 500
    device_monitor_interval_s = 30
    device_diag_max_events_per_device = 30
    device_diag_rssi_degraded_dbm = -80


settings = Settings()


class Base(DeclarativeBase):
    pass


class HostDevice(Base):
    """The device record the monitor is allowed to see during tests."""

    __tablename__ = "monitor_host_devices"

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lifecycle_state: Mapped[str] = mapped_column(String(32), default="active")
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)


(
    DeviceMonitorCheckpoint,
    DeviceMonitorGap,
    DeviceMonitorSample,
    DeviceMonitorEvent,
) = bind_monitor_models(Base)

engine = create_engine(
    "sqlite:////tmp/sp-device-monitor-test.db",
    connect_args={"check_same_thread": False},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _list_active(db):
    rows = db.scalars(
        select(HostDevice)
        .where(HostDevice.lifecycle_state == "active")
        .order_by(HostDevice.device_id)
    )
    return [(row.device_id, row.last_seen_at) for row in rows]


def _disabled(db):
    return list(
        db.scalars(
            select(HostDevice.device_id)
            .where(HostDevice.lifecycle_state != "active")
            .order_by(HostDevice.device_id)
        )
    )


def _identity(db, device_id: str):
    row = db.get(HostDevice, device_id)
    if row is None:
        return None
    return row.lifecycle_state, row.last_seen_at, None


def _health_summary(db, device_id, *, online, reported_payload):
    return {"state": "unknown", "has_diag_evidence": False}


def _cleanup_diagnostics(db, now):
    return {"diag_events_deleted": 0}


def _list_diagnostic_events(db, device_id, *, snapshot_id):
    return []


def _max_event_sequence(db, device_id):
    return 0


def _allocate_event_sequence(db):
    from sqlalchemy import func, select

    return int(db.scalar(select(func.max(DeviceMonitorEvent.event_sequence))) or 0) + 1


def _legacy_pending():
    return False


def _legacy_cleanup():
    return ()


def _lock_writes(db) -> None:
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))


def bind() -> None:
    """Point the shared monitor at this test host."""
    _install(
        settings=settings,
        session_factory=SessionLocal,
        checkpoint_model=DeviceMonitorCheckpoint,
        event_model=DeviceMonitorEvent,
        gap_model=DeviceMonitorGap,
        sample_model=DeviceMonitorSample,
        lock_writes=_lock_writes,
        list_active_devices=_list_active,
        disabled_device_ids=_disabled,
        device_identity=_identity,
        health_summary=_health_summary,
        cleanup_diagnostics=_cleanup_diagnostics,
        list_diagnostic_events=_list_diagnostic_events,
        allocate_event_sequence=_allocate_event_sequence,
        max_event_sequence=_max_event_sequence,
        legacy_cleanup_pending=_legacy_pending,
        legacy_cleanup=_legacy_cleanup,
    )


def utcnow() -> datetime:
    return datetime.now(UTC)


def reset_db() -> None:
    from sensor_platform.device_monitor import runtime

    bind()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    runtime._cycles_since_cleanup = 0
    runtime._last_check_at = None
