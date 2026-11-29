"""Shared Hub list pagination: params, totals, and integer snapshot freeze."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

from sqlalchemy import ColumnElement, column, func, or_, select
from sqlalchemy.orm import Session

ListOrder = Literal["newest", "oldest"]

DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 500
SQLITE_ROWID = column("rowid")

T = TypeVar("T")


@dataclass(frozen=True)
class PageResult(Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int
    order: ListOrder
    snapshot_id: int | None

    @property
    def pagination(self) -> dict:
        return {
            "total_count": self.total,
            "page": self.page,
            "page_size": self.page_size,
            "total_pages": self.total_pages,
            "order": self.order,
            "snapshot_id": self.snapshot_id,
        }


def validate_page_params(page: int, page_size: int, order: str) -> ListOrder:
    if page < 1:
        raise ValueError("page must be >= 1")
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
    if order not in ("newest", "oldest"):
        raise ValueError("order must be 'newest' or 'oldest'")
    return order  # type: ignore[return-value]


def compute_total_pages(total: int, page_size: int) -> int:
    return math.ceil(total / page_size) if total else 0


def resolve_snapshot_id(
    requested: int | None, current_max: int | None
) -> int | None:
    if requested is None:
        return current_max
    if current_max is None:
        return None
    return min(requested, current_max)


def page_offset(page: int, page_size: int) -> int:
    return (page - 1) * page_size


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


def list_rows_page(
    db: Session,
    model: type[T],
    filters: list[ColumnElement[bool]],
    sort_columns: tuple,
    *,
    page: int,
    page_size: int,
    order: ListOrder,
    snapshot_id: int | None,
) -> PageResult[T]:
    """Page a filtered SQLite collection using the Local Hub rowid snapshot contract."""
    order = validate_page_params(page, page_size, order)
    snapshot = resolve_snapshot_id(snapshot_id, max_sqlite_rowid(db, model, filters))
    page_filters = [*filters, SQLITE_ROWID <= snapshot] if snapshot is not None else filters
    total = count_rows(db, model, page_filters)
    total_pages = compute_total_pages(total, page_size)
    rows = []
    if page <= total_pages:
        ordering = [
            column.desc() if order == "newest" else column.asc()
            for column in sort_columns
        ]
        statement = (
            select(model)
            .where(*page_filters)
            .order_by(*ordering)
            .offset(page_offset(page, page_size))
            .limit(page_size)
        )
        rows = list(db.scalars(statement))
    return PageResult(
        items=rows,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        order=order,
        snapshot_id=snapshot,
    )


def search_filter(term: str | None, *columns: ColumnElement[str]) -> ColumnElement[bool] | None:
    if not term:
        return None
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return or_(*(value.ilike(pattern, escape="\\") for value in columns))
