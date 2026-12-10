import sqlite3
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import Base

connect_args = {}
if settings.database_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_engine(settings.database_url, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def assert_no_legacy_analysis_data(database_url: str) -> None:
    """Refuse to start when a sibling analysis.db still holds rows.

    observations.db is a clean database. This does not copy, rename, or delete
    the old file.
    """
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return
    database = url.database
    if not database or database == ":memory:":
        return
    path = Path(database)
    if path.name != "observations.db":
        return
    legacy = path.with_name("analysis.db")
    if not legacy.is_file():
        return
    try:
        connection = sqlite3.connect(f"{legacy.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise RuntimeError(
            f"Refusing to start: {legacy} could not be read. "
            "observations.db does not replace it automatically."
        ) from exc
    try:
        tables = [
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        ]
        occupied = []
        for name in tables:
            if not name.replace("_", "").isalnum():
                raise RuntimeError(
                    f"Refusing to start: {legacy} has an unexpected table name."
                )
            count = connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            if count:
                occupied.append(f"{name} ({count} rows)")
    except sqlite3.Error as exc:
        raise RuntimeError(
            f"Refusing to start: {legacy} could not be inspected. "
            "observations.db does not replace it automatically."
        ) from exc
    finally:
        connection.close()
    if occupied:
        detail = ", ".join(occupied)
        raise RuntimeError(
            f"Refusing to start: {legacy} still contains data: {detail}. "
            "observations.db is a new database and does not import analysis.db."
        )


def init_db() -> None:
    assert_no_legacy_analysis_data(settings.database_url)
    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
