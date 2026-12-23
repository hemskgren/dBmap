import logging
from collections.abc import Generator
from datetime import UTC, datetime

from sensor_platform.device_monitor.migrate import (
    migrate_checkpoint_diagnostics,
    migrate_excluded_state,
    migrate_gap_watermark,
)
from sqlalchemy import MetaData, create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateTable

from app.config import settings
from app.models import Base, Group, User

log = logging.getLogger("hub-bootstrap.db")

LEGACY_MONITOR_CHECKPOINT_TABLE = "hub_monitor_checkpoints"
LEGACY_MONITOR_TABLES = (
    "hub_monitor_samples",
    "hub_monitor_events",
    LEGACY_MONITOR_CHECKPOINT_TABLE,
    "public_monitor_samples",
    "public_monitor_events",
    "public_monitor_checkpoints",
    "public_monitor_transitions",
)

connect_args = {}
if settings.database_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_engine(settings.database_url, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
_legacy_monitor_cleanup_pending = False


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _migrate_device_event_sequence()
    _migrate_management_sources()
    if "first_completed_at" not in {
        column["name"] for column in inspect(engine).get_columns("installation_metadata")
    }:
        with engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE installation_metadata ADD COLUMN first_completed_at DATETIME")
    _migrate_bootstrap_token_active_index()
    _migrate_device_ownership_to_user_or_group()
    _migrate_regional_ownership()
    _migrate_desired_state_firmware_id()
    node_columns = {column["name"] for column in inspect(engine).get_columns("nodes")}
    if "lifecycle_state" not in node_columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE nodes ADD COLUMN lifecycle_state "
                    "VARCHAR(16) NOT NULL DEFAULT 'active'"
                )
            )
    columns = {
        column["name"] for column in inspect(engine).get_columns("node_credentials")
    }
    if "mqtt_password_plain_once" in columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE node_credentials DROP COLUMN mqtt_password_plain_once"
                )
            )
    _migrate_device_https_credentials()
    _migrate_device_diag_pending_ota()
    _migrate_node_chip_identity()
    _migrate_device_monitor_excluded_state()
    _migrate_device_monitor_checkpoint_diagnostics()
    _migrate_device_monitor_gap_watermark()
    cleanup_legacy_monitor_tables(force=True)


def _migrate_management_sources() -> None:
    with engine.begin() as connection:
        for table, source in (
            ("users", "identity_source"), ("groups", "identity_source"), ("nodes", "management_source"),
        ):
            columns = {column["name"] for column in inspect(connection).get_columns(table)}
            if source not in columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE {table} ADD COLUMN {source} VARCHAR(16) NOT NULL DEFAULT 'local'"
                )
            if "regional_hub_id" not in columns:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN regional_hub_id VARCHAR(64)")
    creator = next(c for c in inspect(engine).get_columns("groups") if c["name"] == "created_by_user_id")
    if creator["nullable"]:
        return

    # SQLite cannot drop a NOT NULL constraint in place. Copy IDs and history
    # links to a replacement of the same table with a nullable creator.
    with engine.connect() as connection:
        foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            metadata = MetaData()
            User.__table__.to_metadata(metadata)
            replacement = Group.__table__.to_metadata(metadata, name="groups_source_migration")
            connection.execute(CreateTable(replacement))
            columns = ", ".join(column.name for column in Group.__table__.columns)
            connection.exec_driver_sql(
                f"INSERT INTO groups_source_migration ({columns}) SELECT {columns} FROM groups"
            )
            connection.exec_driver_sql("DROP TABLE groups")
            connection.exec_driver_sql("ALTER TABLE groups_source_migration RENAME TO groups")
            for index in Group.__table__.indexes:
                index.create(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.exec_driver_sql(f"PRAGMA foreign_keys={foreign_keys}")


def _migrate_device_monitor_checkpoint_diagnostics() -> None:
    migrate_checkpoint_diagnostics(engine)


def _migrate_device_event_sequence() -> None:
    """Add a shared stable sequence to both retained monitoring event sources."""
    tables = set(inspect(engine).get_table_names())
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS device_event_sequence "
            "(id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT OR IGNORE INTO device_event_sequence (id, value) VALUES (1, 0)"
        )
        for table in ("device_monitor_events", "device_diag_events"):
            if table not in tables:
                continue
            columns = {row["name"] for row in inspect(connection).get_columns(table)}
            if "event_sequence" not in columns:
                connection.exec_driver_sql(
                    f"ALTER TABLE {table} ADD COLUMN event_sequence INTEGER NOT NULL DEFAULT 0"
                )
            connection.exec_driver_sql(
                f"CREATE INDEX IF NOT EXISTS ix_{table}_event_sequence "
                f"ON {table} (event_sequence)"
            )
        rows = connection.exec_driver_sql(
            "SELECT source, event_id FROM ("
            "SELECT 'device_monitor_events' AS source, event_id, occurred_at "
            "FROM device_monitor_events WHERE event_sequence = 0 "
            "UNION ALL SELECT 'device_diag_events' AS source, event_id, occurred_at "
            "FROM device_diag_events WHERE event_sequence = 0"
            ") ORDER BY occurred_at, event_id"
        ).all() if {"device_monitor_events", "device_diag_events"} <= tables else []
        current = int(connection.exec_driver_sql(
            "SELECT value FROM device_event_sequence WHERE id = 1"
        ).scalar_one())
        for source, event_id in rows:
            current += 1
            connection.exec_driver_sql(
                f"UPDATE {source} SET event_sequence = ? WHERE event_id = ?",
                (current, event_id),
            )
        maximums = []
        for table in ("device_monitor_events", "device_diag_events"):
            if table in tables:
                maximums.append(int(connection.exec_driver_sql(
                    f"SELECT COALESCE(MAX(event_sequence), 0) FROM {table}"
                ).scalar_one()))
        current = max([current, *maximums])
        connection.exec_driver_sql(
            "UPDATE device_event_sequence SET value = ? WHERE id = 1", (current,)
        )


def _migrate_device_monitor_gap_watermark() -> None:
    migrate_gap_watermark(engine)


def _valid_monitor_checkpoint(value: object, now: datetime) -> bool:
    if not isinstance(value, str):
        return False
    try:
        checkpoint_at = datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        return False
    return checkpoint_at.utcoffset() is not None and checkpoint_at <= now


def _migrate_legacy_monitor_checkpoint(
    connection: Connection, tables: set[str], now: datetime
) -> bool:
    if LEGACY_MONITOR_CHECKPOINT_TABLE not in tables:
        return True
    if "device_monitor_checkpoints" not in tables:
        log.warning(
            "retaining %s: device_monitor_checkpoints table is missing",
            LEGACY_MONITOR_CHECKPOINT_TABLE,
        )
        return False

    device_value = connection.execute(
        text(
            "SELECT last_check_at FROM device_monitor_checkpoints "
            "WHERE hub_id = :hub_id"
        ),
        {"hub_id": settings.hub_id},
    ).scalar_one_or_none()
    if _valid_monitor_checkpoint(device_value, now):
        return True

    legacy_columns = {
        column["name"]
        for column in inspect(connection).get_columns(LEGACY_MONITOR_CHECKPOINT_TABLE)
    }
    if not {"hub_id", "last_check_at"} <= legacy_columns:
        log.warning(
            "retaining %s: expected hub_id and last_check_at columns",
            LEGACY_MONITOR_CHECKPOINT_TABLE,
        )
        return False

    legacy_value = connection.execute(
        text(
            "SELECT last_check_at FROM hub_monitor_checkpoints "
            "WHERE hub_id = :hub_id"
        ),
        {"hub_id": settings.hub_id},
    ).scalar_one_or_none()
    if not _valid_monitor_checkpoint(legacy_value, now):
        log.info(
            "retaining %s until Device Monitor commits a valid checkpoint for hub_id=%s",
            LEGACY_MONITOR_CHECKPOINT_TABLE,
            settings.hub_id,
        )
        return False

    connection.execute(
        text(
            "INSERT INTO device_monitor_checkpoints (hub_id, last_check_at) "
            "VALUES (:hub_id, :last_check_at) "
            "ON CONFLICT(hub_id) DO UPDATE "
            "SET last_check_at = excluded.last_check_at"
        ),
        {"hub_id": settings.hub_id, "last_check_at": legacy_value},
    )
    return True


def cleanup_legacy_monitor_tables(
    bind: Engine | None = None, *, force: bool = False
) -> tuple[str, ...]:
    """Drop only allowlisted retired monitoring tables after checkpoint handoff."""
    global _legacy_monitor_cleanup_pending
    target = bind if bind is not None else engine
    is_runtime_engine = target is engine
    if is_runtime_engine and not force and not _legacy_monitor_cleanup_pending:
        return ()
    if target.dialect.name != "sqlite":
        raise RuntimeError("legacy monitoring cleanup supports SQLite only")

    with target.connect() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            tables = set(inspect(connection).get_table_names())
            existing = [name for name in LEGACY_MONITOR_TABLES if name in tables]
            if not existing:
                connection.commit()
                if is_runtime_engine:
                    _legacy_monitor_cleanup_pending = False
                return ()

            checkpoint_ready = _migrate_legacy_monitor_checkpoint(
                connection, tables, datetime.now(UTC)
            )
            dropped = tuple(
                name
                for name in existing
                if name != LEGACY_MONITOR_CHECKPOINT_TABLE or checkpoint_ready
            )
            quote = connection.dialect.identifier_preparer.quote
            for name in dropped:
                connection.exec_driver_sql(f"DROP TABLE {quote(name)}")
            connection.commit()

            if is_runtime_engine:
                _legacy_monitor_cleanup_pending = (
                    LEGACY_MONITOR_CHECKPOINT_TABLE in existing
                    and not checkpoint_ready
                )
            if dropped:
                log.info("removed legacy monitoring tables: %s", ", ".join(dropped))
            return dropped
        except Exception:
            connection.rollback()
            raise


def legacy_monitor_cleanup_pending() -> bool:
    return _legacy_monitor_cleanup_pending


def _migrate_device_diag_pending_ota() -> None:
    tables = set(inspect(engine).get_table_names())
    if "device_diag_state" not in tables:
        return
    columns = {
        column["name"] for column in inspect(engine).get_columns("device_diag_state")
    }
    if "pending_ota_json" not in columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE device_diag_state ADD COLUMN pending_ota_json "
                    "TEXT NOT NULL DEFAULT '{}'"
                )
            )


def _migrate_node_chip_identity() -> None:
    tables = set(inspect(engine).get_table_names())
    if "nodes" not in tables:
        return
    columns = {column["name"] for column in inspect(engine).get_columns("nodes")}
    with engine.begin() as connection:
        if "chip_mac" not in columns:
            connection.execute(
                text("ALTER TABLE nodes ADD COLUMN chip_mac VARCHAR(17)")
            )
        if "chip_variant" not in columns:
            connection.execute(
                text("ALTER TABLE nodes ADD COLUMN chip_variant VARCHAR(128)")
            )
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_nodes_chip_mac "
            "ON nodes (chip_mac) WHERE chip_mac IS NOT NULL"
        )


def _migrate_desired_state_firmware_id() -> None:
    columns = {
        column["name"] for column in inspect(engine).get_columns("desired_state")
    }
    if "firmware_id" not in columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE desired_state ADD COLUMN firmware_id VARCHAR(64) NOT NULL DEFAULT ''"
                )
            )


def _migrate_device_https_credentials() -> None:
    node_columns = {column["name"] for column in inspect(engine).get_columns("nodes")}
    credential_columns = {
        column["name"] for column in inspect(engine).get_columns("node_credentials")
    }
    with engine.begin() as connection:
        if "recovery_opened_at" not in node_columns:
            connection.execute(
                text("ALTER TABLE nodes ADD COLUMN recovery_opened_at DATETIME")
            )
        if "device_api_token_hash" not in credential_columns:
            connection.execute(
                text(
                    "ALTER TABLE node_credentials ADD COLUMN device_api_token_hash VARCHAR(64)"
                )
            )
        if "device_api_issued_at" not in credential_columns:
            connection.execute(
                text(
                    "ALTER TABLE node_credentials ADD COLUMN device_api_issued_at DATETIME"
                )
            )
        if "device_api_revoked_at" not in credential_columns:
            connection.execute(
                text(
                    "ALTER TABLE node_credentials ADD COLUMN device_api_revoked_at DATETIME"
                )
            )
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_node_credentials_device_api_token_hash "
            "ON node_credentials (device_api_token_hash) WHERE device_api_token_hash IS NOT NULL"
        )


def _migrate_bootstrap_token_active_index() -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_bootstrap_tokens_one_unconsumed_per_node "
            "ON bootstrap_tokens (node_id) WHERE consumed_at IS NULL"
        )


def _migrate_device_ownership_to_user_or_group() -> None:
    columns = {
        column["name"] for column in inspect(engine).get_columns("device_ownership")
    }
    if "owner_type" in columns:
        return
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE device_ownership RENAME TO device_ownership_pre_groups"
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE device_ownership (
                assignment_id VARCHAR(36) NOT NULL PRIMARY KEY,
                node_id VARCHAR(64) NOT NULL REFERENCES nodes(node_id) ON DELETE RESTRICT,
                owner_type VARCHAR(8) NOT NULL CHECK (owner_type IN ('user', 'group')),
                owner_user_id VARCHAR(36) REFERENCES users(user_id) ON DELETE RESTRICT,
                owner_group_id VARCHAR(36) REFERENCES groups(group_id) ON DELETE RESTRICT,
                valid_from DATETIME NOT NULL,
                valid_to DATETIME,
                CHECK (
                    (owner_type = 'user' AND owner_user_id IS NOT NULL AND owner_group_id IS NULL)
                    OR
                    (owner_type = 'group' AND owner_group_id IS NOT NULL AND owner_user_id IS NULL)
                ),
                CHECK (valid_to IS NULL OR valid_to >= valid_from)
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO device_ownership
                (assignment_id, node_id, owner_type, owner_user_id, owner_group_id, valid_from, valid_to)
            SELECT assignment_id, node_id, 'user', owner_user_id, NULL, valid_from, valid_to
            FROM device_ownership_pre_groups
            """
        )
        connection.exec_driver_sql("DROP TABLE device_ownership_pre_groups")
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX uq_device_ownership_current "
            "ON device_ownership(node_id) WHERE valid_to IS NULL"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_device_ownership_node_id ON device_ownership(node_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_device_ownership_owner_user_id ON device_ownership(owner_user_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_device_ownership_owner_group_id ON device_ownership(owner_group_id)"
        )


def _migrate_regional_ownership() -> None:
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        node_columns = {column["name"] for column in inspect(connection).get_columns("nodes")}
        for name, kind in (
            ("ownership_regional_hub_id", "VARCHAR(64)"), ("ownership_regional_device_id", "VARCHAR(36)"),
            ("ownership_revision", "INTEGER"), ("ownership_digest", "VARCHAR(64)"),
        ):
            if name not in node_columns:
                connection.exec_driver_sql(f"ALTER TABLE nodes ADD COLUMN {name} {kind}")
        columns = {column["name"] for column in inspect(connection).get_columns("device_ownership")}
        if "regional_assignment_id" not in columns:
            connection.exec_driver_sql("ALTER TABLE device_ownership ADD COLUMN regional_assignment_id VARCHAR(36)")
        if "superseded_by_regional_assignment_id" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE device_ownership ADD COLUMN superseded_by_regional_assignment_id VARCHAR(36)"
            )
        current_index = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'uq_device_ownership_current'"
        ).scalar()
        if current_index and "superseded_by_regional_assignment_id" not in current_index:
            connection.exec_driver_sql("DROP INDEX uq_device_ownership_current")
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_device_ownership_current ON device_ownership(node_id) "
            "WHERE valid_to IS NULL AND superseded_by_regional_assignment_id IS NULL"
        )
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_device_ownership_regional_assignment "
            "ON device_ownership(node_id, regional_assignment_id)"
        )


def _migrate_device_monitor_excluded_state() -> None:
    migrate_excluded_state(engine)


def lock_device_writes(db: Session) -> None:
    # The Local deployment uses SQLite. Acquire its write lock before reading
    # lifecycle state so device-scoped writers cannot race permanent deletion.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
