from collections.abc import Generator

from sqlalchemy import MetaData, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

from app.config import settings
from app.local_hub_endpoint import split_stored_mqtt_endpoint
from app.models import Base, Device, DeviceOwnership, LocalHub, User

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            for table in ("users", "groups"):
                columns = {
                    row[1]
                    for row in connection.exec_driver_sql(
                        f"PRAGMA table_info({table})"
                    )
                }
                if "updated_at" not in columns:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN updated_at DATETIME"
                    )
                    connection.exec_driver_sql(
                        f"UPDATE {table} SET updated_at = created_at "
                        "WHERE updated_at IS NULL"
                    )
            device_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(devices)")
            }
            for column, definition in (
                ("display_name", "VARCHAR(128)"),
                ("chip_mac", "VARCHAR(12)"),
                ("availability_windows_json", "TEXT"),
            ):
                if column not in device_columns:
                    connection.exec_driver_sql(f"ALTER TABLE devices ADD COLUMN {column} {definition}")
            for table, source in (
                ("users", "identity_source"), ("groups", "identity_source"),
                ("devices", "management_source"),
            ):
                columns = {row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")}
                if source not in columns:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {source} VARCHAR(16) NOT NULL DEFAULT 'regional'"
                    )
                if "regional_hub_id" not in columns:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN regional_hub_id VARCHAR(64)")
                connection.exec_driver_sql(
                    f"UPDATE {table} SET regional_hub_id=? WHERE {source}='regional' AND regional_hub_id IS NULL",
                    (settings.hub_id,),
                )
            hub_columns = {
                row[1] for row in connection.exec_driver_sql("PRAGMA table_info(local_hubs)")
            }
            for column, definition in (
                ("security_credential_id", "VARCHAR(80)"),
                ("security_generation", "INTEGER"),
                ("security_epoch", "VARCHAR(64)"),
            ):
                if hub_columns and column not in hub_columns:
                    connection.exec_driver_sql(
                        f"ALTER TABLE local_hubs ADD COLUMN {column} {definition}"
                    )
            if hub_columns:
                _migrate_local_hub_mqtt_endpoints(connection)
            for model in (Device, DeviceOwnership):
                for index in model.__table__.indexes:
                    index.create(connection, checkfirst=True)
        _migrate_local_hub_route_cache(engine)
        _migrate_user_login_credentials(engine)


def _migrate_local_hub_mqtt_endpoints(connection) -> None:
    """Separate a port that was stored in the MQTT hostname.

    Device registrations are not modified. Rows whose hostname port and stored
    port disagree, other than the enrollment form's starting port, stay as they
    are so an administrator can correct them.
    """
    rows = connection.exec_driver_sql(
        "SELECT hub_id, mqtt_host, mqtt_port FROM local_hubs"
    ).fetchall()
    for hub_id, host, port in rows:
        corrected = split_stored_mqtt_endpoint(host, port)
        if corrected is None or corrected == (host, port):
            continue
        connection.exec_driver_sql(
            "UPDATE local_hubs SET mqtt_host = ?, mqtt_port = ? WHERE hub_id = ?",
            (*corrected, hub_id),
        )


def _migrate_local_hub_route_cache(database_engine) -> None:
    """Keep stored endpoints and mark them unverified until a live check succeeds.

    Existing NOT NULL connectivity columns are rebuilt as nullable. New columns
    start empty, so a migrated manual route is unverified and a new Hub can
    have no route at all.
    """
    if database_engine.dialect.name != "sqlite":
        return
    connection = database_engine.raw_connection()
    cursor = connection.cursor()
    foreign_keys_enabled = bool(cursor.execute("PRAGMA foreign_keys").fetchone()[0])
    try:
        if foreign_keys_enabled:
            cursor.execute("PRAGMA foreign_keys=OFF")
            connection.commit()
        columns = {
            row[1]: bool(row[3])
            for row in cursor.execute("PRAGMA table_info(local_hubs)").fetchall()
        }
        if not columns:
            return
        cache_columns = ("https_url", "mqtt_host", "mqtt_port", "mqtt_use_tls")
        metadata_columns = ("route_verified_at", "route_last_checked_at", "route_last_error")
        current = all(name in columns and not columns[name] for name in cache_columns)
        current = current and all(name in columns for name in metadata_columns)
        if current:
            return
        replacement = LocalHub.__table__.to_metadata(MetaData(), name="local_hubs_replacement")
        cursor.execute(str(CreateTable(replacement).compile(dialect=database_engine.dialect)))
        shared = [column.name for column in LocalHub.__table__.columns if column.name in columns]
        quoted = ", ".join(f'"{name}"' for name in shared)
        cursor.execute(
            f"INSERT INTO local_hubs_replacement ({quoted}) SELECT {quoted} FROM local_hubs"
        )
        cursor.execute("DROP TABLE local_hubs")
        cursor.execute("ALTER TABLE local_hubs_replacement RENAME TO local_hubs")
        for index in LocalHub.__table__.indexes:
            cursor.execute(str(CreateIndex(index).compile(dialect=database_engine.dialect)))
        violations = cursor.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError("Local Hub route migration found invalid foreign keys")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.rollback()
        cursor.execute("PRAGMA foreign_keys=ON" if foreign_keys_enabled else "PRAGMA foreign_keys=OFF")
        connection.commit()
        cursor.close()
        connection.close()


def _migrate_user_login_credentials(database_engine) -> None:
    if database_engine.dialect.name != "sqlite":
        return

    connection = database_engine.raw_connection()
    cursor = connection.cursor()
    foreign_keys_enabled = bool(cursor.execute("PRAGMA foreign_keys").fetchone()[0])
    try:
        if foreign_keys_enabled:
            cursor.execute("PRAGMA foreign_keys=OFF")
            connection.commit()

        columns = {
            row[1]: bool(row[3])
            for row in cursor.execute("PRAGMA table_info(users)").fetchall()
        }
        if not columns:
            return
        if "username" not in columns or "password_hash" not in columns:
            raise RuntimeError("Regional users table is missing login columns")
        if columns["username"] or columns["password_hash"]:
            replacement = User.__table__.to_metadata(
                MetaData(), name="users_replacement"
            )
            cursor.execute(
                str(CreateTable(replacement).compile(dialect=database_engine.dialect))
            )
            names = [column.name for column in User.__table__.columns]
            quoted_names = ", ".join(f'"{name}"' for name in names)
            cursor.execute(
                f"INSERT INTO users_replacement ({quoted_names}) "
                f"SELECT {quoted_names} FROM users"
            )
            cursor.execute("DROP TABLE users")
            cursor.execute("ALTER TABLE users_replacement RENAME TO users")
            for index in User.__table__.indexes:
                cursor.execute(
                    str(CreateIndex(index).compile(dialect=database_engine.dialect))
                )
            violations = cursor.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(
                    "Regional user credential migration found invalid foreign keys"
                )
            connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.rollback()
        cursor.execute(
            "PRAGMA foreign_keys=ON" if foreign_keys_enabled else "PRAGMA foreign_keys=OFF"
        )
        connection.commit()
        cursor.close()
        connection.close()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
