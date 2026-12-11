"""Generic report identity, storage, and integer snapshot queries."""

from datetime import UTC, datetime
from typing import Generic, TypeVar

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .model import ReportColumns
from .pagination import (
    DEFAULT_PAGE_SIZE,
    ListOrder,
    PageResult,
    compute_total_pages,
    page_offset,
    resolve_snapshot_id,
    validate_page_params,
)

Report = TypeVar("Report", bound=ReportColumns)


class ReportStore(Generic[Report]):
    """Operate in the caller's transaction against its SQLite database."""

    def __init__(self, model: type[Report]):
        self.model = model

    def append(
        self, db: Session, *, node_id: str, sequence_number: int, observation_id: str,
        event_time_utc: datetime, received_time_utc: datetime, payload_json: str,
    ) -> bool:
        model = self.model
        statement = insert(model).values(
            node_id=node_id, sequence_number=sequence_number, observation_id=observation_id,
            event_time_utc=event_time_utc, received_time_utc=received_time_utc, payload_json=payload_json,
        ).on_conflict_do_nothing(index_elements=[model.node_id, model.sequence_number])
        if db.execute(statement).rowcount:
            return True
        previous = db.scalar(select(model.observation_id).where(
            model.node_id == node_id, model.sequence_number == sequence_number,
        ))
        if previous != observation_id:
            raise ValueError("sequence_number already registered with a different observation_id")
        return False

    def _filters(self, node_id: str | None, observation_id: str | None):
        model = self.model
        filters = []
        if node_id is not None:
            filters.append(model.node_id == node_id)
        if observation_id is not None:
            filters.append(model.observation_id == observation_id)
        return filters

    def page(
        self, db: Session, *, node_id: str | None = None, observation_id: str | None = None,
        page: int = 1, page_size: int = DEFAULT_PAGE_SIZE, order: ListOrder = "newest",
        snapshot_id: int | None = None, received_from: datetime | None = None,
        received_before: datetime | None = None,
    ) -> PageResult[Report]:
        order = validate_page_params(page, page_size, order)
        if received_from is not None and received_before is not None and received_from >= received_before:
            raise ValueError("received_from must precede received_before")
        model = self.model
        filters = self._filters(node_id, observation_id)
        if received_from is not None:
            filters.append(model.received_time_utc >= received_from.astimezone(UTC))
        if received_before is not None:
            filters.append(model.received_time_utc < received_before.astimezone(UTC))
        maximum = db.scalar(select(func.max(model.id)).where(*filters))
        snapshot = resolve_snapshot_id(snapshot_id, maximum)
        if snapshot is not None:
            filters.append(model.id <= snapshot)
        total = db.scalar(select(func.count()).select_from(model).where(*filters)) or 0
        columns = (model.received_time_utc, model.id)
        ordering = tuple(column.desc() for column in columns) if order == "newest" else columns
        rows = list(db.scalars(
            select(model).where(*filters).order_by(*ordering).offset(page_offset(page, page_size)).limit(page_size)
        ))
        return PageResult(rows, total, page, page_size, compute_total_pages(total, page_size), order, snapshot)

    def count(
        self, db: Session, *, node_id: str | None = None, observation_id: str | None = None,
    ) -> int:
        return db.scalar(
            select(func.count()).select_from(self.model).where(*self._filters(node_id, observation_id))
        ) or 0

    def count_unique(
        self, db: Session, *, node_id: str | None = None, observation_id: str | None = None,
        per_device: bool = True,
    ) -> int:
        columns = (self.model.observation_id,)
        if per_device:
            columns = (self.model.node_id, *columns)
        identities = select(*columns).where(*self._filters(node_id, observation_id)).distinct().subquery()
        return db.scalar(select(func.count()).select_from(identities)) or 0

    def latest(
        self, db: Session, *, node_id: str | None = None, observation_id: str | None = None,
    ) -> datetime | None:
        return db.scalar(
            select(func.max(self.model.received_time_utc)).where(*self._filters(node_id, observation_id))
        )

    def prune(self, db: Session, *, received_before: datetime) -> int:
        result = db.execute(delete(self.model).where(self.model.received_time_utc < received_before.astimezone(UTC)).execution_options(synchronize_session="fetch"))
        return int(result.rowcount or 0)
