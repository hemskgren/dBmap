"""Observations-owned database diagnostic.

Operations calls this over the service API. It does not receive a database
mount or a connection string for observations.db.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def database_status(db: Session) -> dict:
    bind = db.get_bind()
    details: dict = {
        "service": "Observations database",
        "status": "unavailable",
        "engine": bind.dialect.name,
        "driver": bind.dialect.driver,
        "path_owned": "observations.db",
        "tables": [],
    }
    try:
        db.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        db.rollback()
        return details

    details["status"] = "online"
    if bind.dialect.name == "sqlite":
        details["version"] = db.execute(text("SELECT sqlite_version()")).scalar_one()
        page_count = db.execute(text("PRAGMA page_count")).scalar_one()
        page_size = db.execute(text("PRAGMA page_size")).scalar_one()
        free_pages = db.execute(text("PRAGMA freelist_count")).scalar_one()
        details["allocated_size_bytes"] = page_count * page_size
        details["free_size_bytes"] = free_pages * page_size
        database_path = bind.url.database
        if database_path and database_path != ":memory:":
            try:
                details["file_size_bytes"] = Path(database_path).stat().st_size
            except OSError:
                details["file_size_bytes"] = None

    inspector = inspect(bind)
    for table_name in sorted(inspector.get_table_names()):
        quoted_name = bind.dialect.identifier_preparer.quote(table_name)
        row_count = db.execute(text(f"SELECT COUNT(*) FROM {quoted_name}")).scalar_one()
        details["tables"].append({"name": table_name, "rows": row_count})
    return details
