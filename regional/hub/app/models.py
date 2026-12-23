from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.config import settings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'member')"),
        CheckConstraint("status IN ('active', 'disabled')"),
        Index("ix_users_display_name", "display_name"),
        Index("ix_users_created_id", "created_at", "user_id"),
        Index("ix_users_status_created", "status", "created_at"),
        Index("ix_users_role_status", "role", "status"),
    )

    user_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    username: Mapped[str | None] = mapped_column(
        String(128), unique=True, index=True, nullable=True
    )
    display_name: Mapped[str] = mapped_column(String(128))
    password_hash: Mapped[str | None] = mapped_column(String(256), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="member")
    status: Mapped[str] = mapped_column(String(16), default="active")
    identity_source: Mapped[str] = mapped_column(String(16), default="regional", server_default="regional")
    regional_hub_id: Mapped[str | None] = mapped_column(String(64), default=lambda: settings.hub_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    external_identities: Mapped[list["ExternalIdentity"]] = relationship(
        back_populates="user", passive_deletes="all"
    )

    @property
    def login_enabled(self) -> bool:
        return bool(self.username and self.password_hash)


class Group(Base):
    __tablename__ = "groups"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'disabled')"),
        Index("ix_groups_created_id", "created_at", "group_id"),
        Index("ix_groups_status_created", "status", "created_at"),
    )

    group_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    name: Mapped[str] = mapped_column(String(128), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="RESTRICT")
    )
    identity_source: Mapped[str] = mapped_column(String(16), default="regional", server_default="regional")
    regional_hub_id: Mapped[str | None] = mapped_column(String(64), default=lambda: settings.hub_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class GroupMembership(Base):
    __tablename__ = "group_memberships"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'member', 'viewer')"),
        Index(
            "uq_group_membership_current",
            "group_id",
            "user_id",
            unique=True,
            sqlite_where=text("valid_to IS NULL"),
        ),
        Index(
            "ix_group_memberships_current_user",
            "user_id",
            "group_id",
            sqlite_where=text("valid_to IS NULL"),
        ),
        Index(
            "ix_group_memberships_current_group_role",
            "group_id",
            "role",
            "user_id",
            sqlite_where=text("valid_to IS NULL"),
        ),
    )

    membership_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("groups.group_id", ondelete="RESTRICT"), index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="RESTRICT"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExternalIdentity(Base):
    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint(
            "provider", "provider_subject", name="uq_external_provider_subject"
        ),
        CheckConstraint("status IN ('active', 'disabled')"),
    )

    identity_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="RESTRICT"), index=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    provider_subject: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_authenticated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    user: Mapped[User] = relationship(back_populates="external_identities")


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LocalHub(Base):
    __tablename__ = "local_hubs"
    __table_args__ = (CheckConstraint("status IN ('active', 'disabled')"),)

    hub_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    https_url: Mapped[str | None] = mapped_column(String(512))
    mqtt_host: Mapped[str | None] = mapped_column(String(253))
    mqtt_port: Mapped[int | None] = mapped_column(Integer)
    mqtt_use_tls: Mapped[int | None] = mapped_column(Integer)
    route_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    route_last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    route_last_error: Mapped[str | None] = mapped_column(String(240))
    api_token_hash: Mapped[str] = mapped_column(String(64))
    security_credential_id: Mapped[str | None] = mapped_column(String(80))
    security_generation: Mapped[int | None] = mapped_column(Integer)
    security_epoch: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeviceIdPool(Base):
    __tablename__ = "device_id_pools"
    __table_args__ = (
        CheckConstraint("start_suffix >= 1 AND end_suffix <= 999999"),
        CheckConstraint("start_suffix <= end_suffix"),
        CheckConstraint("initial_suffix >= start_suffix AND initial_suffix <= end_suffix"),
        Index("ix_device_id_pools_hub", "hub_id"),
    )

    pool_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    hub_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("local_hubs.hub_id", ondelete="RESTRICT")
    )
    start_suffix: Mapped[int] = mapped_column(Integer)
    end_suffix: Mapped[int] = mapped_column(Integer)
    initial_suffix: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        CheckConstraint("node_type IN ('ear', 'output')"),
        UniqueConstraint("hub_id", "local_device_id", name="uq_device_local_identity"),
        Index("ix_devices_hub_sync", "hub_id", "source_revision"),
        Index("ix_devices_created", "created_at", "device_id"),
        Index("ix_devices_type_created", "node_type", "created_at", "device_id"),
        Index("ix_devices_chip_mac", "chip_mac", unique=True),
    )

    device_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    hub_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("local_hubs.hub_id", ondelete="RESTRICT"), index=True
    )
    management_source: Mapped[str] = mapped_column(String(16), default="regional", server_default="regional")
    regional_hub_id: Mapped[str | None] = mapped_column(String(64), default=lambda: settings.hub_id)
    local_device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(128))
    chip_mac: Mapped[str | None] = mapped_column(String(12))
    node_type: Mapped[str] = mapped_column(String(16))
    registration_state: Mapped[str] = mapped_column(String(24), default="requested")
    regional_labels_json: Mapped[str] = mapped_column(Text, default="[]")
    member_reference_url: Mapped[str | None] = mapped_column(String(2048))
    admin_reference_url: Mapped[str | None] = mapped_column(String(2048))
    source_revision: Mapped[int] = mapped_column(Integer, default=0)
    source_hash: Mapped[str | None] = mapped_column(String(64))
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    local_status: Mapped[str] = mapped_column(String(16), default="unknown")
    health: Mapped[str] = mapped_column(String(16), default="unknown")
    availability: Mapped[str] = mapped_column(String(16), default="unobserved")
    lifecycle_state: Mapped[str] = mapped_column(String(16), default="unknown")
    provisioning_state: Mapped[str] = mapped_column(String(32), default="unknown")
    firmware_version: Mapped[str | None] = mapped_column(String(64))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    installation_json: Mapped[str | None] = mapped_column(Text)
    availability_windows_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class DeviceOwnership(Base):
    __tablename__ = "device_ownership"
    __table_args__ = (
        CheckConstraint("owner_type IN ('user', 'group')"),
        CheckConstraint(
            "(owner_type = 'user' AND owner_user_id IS NOT NULL AND owner_group_id IS NULL) OR "
            "(owner_type = 'group' AND owner_group_id IS NOT NULL AND owner_user_id IS NULL)"
        ),
        Index("ix_device_ownership_current_user", "owner_user_id", "device_id",
              sqlite_where=text("valid_to IS NULL")),
        Index("ix_device_ownership_current_group", "owner_group_id", "device_id",
              sqlite_where=text("valid_to IS NULL")),
        Index(
            "uq_device_ownership_current",
            "device_id",
            unique=True,
            sqlite_where=text("valid_to IS NULL"),
        ),
    )

    assignment_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    device_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("devices.device_id", ondelete="RESTRICT"), index=True
    )
    owner_type: Mapped[str] = mapped_column(String(8))
    owner_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="RESTRICT")
    )
    owner_group_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("groups.group_id", ondelete="RESTRICT")
    )
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RegistrationRequest(Base):
    __tablename__ = "registration_requests"
    __table_args__ = (UniqueConstraint("device_id", name="uq_registration_device"),)

    request_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    device_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("devices.device_id", ondelete="RESTRICT")
    )
    hub_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    requested_by_user_id: Mapped[str] = mapped_column(String(36))
    local_device_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class USBRegistrationAttempt(Base):
    __tablename__ = "usb_registration_attempts"
    __table_args__ = (Index("ix_usb_attempt_hub_chip", "hub_id", "chip_mac", "created_at"),)

    attempt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    hub_id: Mapped[str] = mapped_column(String(64), ForeignKey("local_hubs.hub_id", ondelete="RESTRICT"))
    chip_mac: Mapped[str] = mapped_column(String(12))
    requested_by_user_id: Mapped[str] = mapped_column(String(36))
    request_json: Mapped[str] = mapped_column(Text)
    firmware_version: Mapped[str] = mapped_column(String(64))
    hardware_revision: Mapped[str] = mapped_column(String(128))
    local_device_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncBatch(Base):
    __tablename__ = "sync_batches"
    __table_args__ = (UniqueConstraint("hub_id", "batch_id", name="uq_sync_batch"),)

    sync_batch_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    hub_id: Mapped[str] = mapped_column(String(64), index=True)
    batch_id: Mapped[str] = mapped_column(String(64))
    payload_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FirmwareCatalogEntry(Base):
    __tablename__ = "firmware_catalog"
    __table_args__ = (CheckConstraint("status IN ('candidate', 'registered')"),)

    firmware_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="candidate")
    metadata_json: Mapped[str] = mapped_column(Text)
    artifact_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    registered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DeploymentAttempt(Base):
    __tablename__ = "deployment_attempts"
    __table_args__ = (
        CheckConstraint("status IN ('in_progress', 'succeeded', 'failed', 'unknown')"),
    )

    attempt_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    device_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("devices.device_id", ondelete="RESTRICT")
    )
    firmware_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="in_progress")
