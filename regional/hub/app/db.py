from collections.abc import Generator

from sqlalchemy import MetaData, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

from app.config import settings
from app.models import Base, Device, DeviceOwnership, User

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
            for model in (Device, DeviceOwnership):
                for index in model.__table__.indexes:
                    index.create(connection, checkfirst=True)
        _migrate_user_login_credentials(engine)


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
