"""Shared Hub list pagination: params, totals, and integer snapshot freeze."""

from __future__ import annotations

from sensor_platform.observation.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ListOrder,
    PageResult,
    compute_total_pages,
    page_offset,
    resolve_snapshot_id,
    validate_page_params,
)
from sqlalchemy import ColumnElement, column, func, select
from sqlalchemy.orm import Session

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "SQLITE_ROWID",
    "ListOrder",
    "PageResult",
    "compute_total_pages",
    "count_rows",
    "max_sqlite_rowid",
    "page_offset",
    "resolve_snapshot_id",
    "validate_page_params",
]

# SQLite assigns a monotonic rowid to ordinary tables (including UUID PKs).
# Used as snapshot_id for Users/Groups where the primary key is not monotonic.
SQLITE_ROWID = column("rowid")

def max_sqlite_rowid(
    db: Session,
    model: type,
    filters: list[ColumnElement[bool]] | None = None,
) -> int | None:
    statement = select(func.max(SQLITE_ROWID)).select_from(model)
    for clause in filters or ():
        statement = statement.where(clause)
    value = db.scalar(statement)
    return int(value) if value is not None else None


def count_rows(
    db: Session,
    model: type,
    filters: list[ColumnElement[bool]] | None = None,
) -> int:
    statement = select(func.count()).select_from(model)
    for clause in filters or ():
        statement = statement.where(clause)
    return int(db.scalar(statement) or 0)
