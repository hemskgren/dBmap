"""Idempotent Event storage in the caller's transaction."""

from __future__ import annotations

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from sensor_platform.observation.pagination import (
    DEFAULT_PAGE_SIZE,
    ListOrder,
    PageResult,
    compute_total_pages,
    page_offset,
    resolve_snapshot_id,
    validate_page_params,
)
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .model import EventColumns, EventMemberColumns
from .validate import CANDIDATE, PROMOTED, EventRevision, MemberRef, validate_revision

EventModel = TypeVar("EventModel", bound=EventColumns)
MemberModel = TypeVar("MemberModel", bound=EventMemberColumns)


class RevisionRejected(Exception):
    """The revision would demote an Event or remove membership."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class StoredEvent:
    event_id: str
    state: str
    interval_start_utc: datetime | None
    interval_end_utc: datetime | None
    created_at: datetime
    updated_at: datetime
    promoted_at: datetime | None
    analysis_ref: str | None
    analysis: dict[str, Any]
    members: tuple[MemberRef, ...]


@dataclass(frozen=True)
class ApplyResult:
    outcome: str
    previous_state: str
    event: StoredEvent


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _span(current: datetime | None, incoming: datetime | None, *, earliest: bool) -> datetime | None:
    current = _utc(current)
    incoming = _utc(incoming)
    if current is None:
        return incoming
    if incoming is None:
        return current
    return min(current, incoming) if earliest else max(current, incoming)


class EventStore(Generic[EventModel, MemberModel]):
    """Operate in the caller's transaction against its SQLite database."""

    def __init__(self, event_model: type[EventModel], member_model: type[MemberModel]) -> None:
        self.event_model = event_model
        self.member_model = member_model

    def create(self, db: Session, revision: EventRevision, *, now: datetime | None = None) -> StoredEvent:
        checked = validate_revision(
            state=revision.state,
            members=list(revision.members),
            interval_start_utc=revision.interval_start_utc,
            interval_end_utc=revision.interval_end_utc,
            analysis_ref=revision.analysis_ref,
            analysis=revision.analysis,
            promoted_at=revision.promoted_at,
        )
        moment = _utc(now) or datetime.now(UTC)
        promoted_at = checked.promoted_at if checked.state == PROMOTED else None
        if checked.state == PROMOTED and promoted_at is None:
            promoted_at = moment
        row = self.event_model(
            event_id=str(uuid.uuid4()),
            state=checked.state,
            interval_start_utc=checked.interval_start_utc,
            interval_end_utc=checked.interval_end_utc,
            created_at=moment,
            updated_at=moment,
            promoted_at=promoted_at,
            analysis_ref=checked.analysis_ref,
            analysis_json=json.dumps(checked.analysis, sort_keys=True, separators=(",", ":")),
        )
        db.add(row)
        db.flush()
        self._replace_members(db, row.event_id, checked.members)
        return self._stored(row, checked.members)

    def delete(self, db: Session, event_id: str) -> bool:
        """Remove one Event and its membership rows. The caller owns the transaction."""
        row = db.scalar(select(self.event_model).where(self.event_model.event_id == event_id))
        if row is None:
            return False
        member = self.member_model
        db.execute(delete(member).where(member.event_id == event_id))
        db.delete(row)
        db.flush()
        return True

    def get(self, db: Session, event_id: str) -> StoredEvent | None:
        row = db.scalar(select(self.event_model).where(self.event_model.event_id == event_id))
        if row is None:
            return None
        return self._stored(row, self._member_refs(db, [row.event_id])[row.event_id])

    def apply(
        self, db: Session, event_id: str, revision: EventRevision, *, now: datetime | None = None,
    ) -> ApplyResult:
        row = db.scalar(select(self.event_model).where(self.event_model.event_id == event_id))
        if row is None:
            raise KeyError(event_id)
        checked = validate_revision(
            state=revision.state,
            members=list(revision.members),
            interval_start_utc=revision.interval_start_utc,
            interval_end_utc=revision.interval_end_utc,
            analysis_ref=revision.analysis_ref,
            analysis=revision.analysis,
            promoted_at=revision.promoted_at,
        )
        current_members = self._member_refs(db, [event_id])[event_id]
        current_keys = {member.key() for member in current_members}
        incoming_keys = {member.key() for member in checked.members}
        if row.state == PROMOTED and checked.state == CANDIDATE:
            raise RevisionRejected("demotion")
        if not current_keys <= incoming_keys:
            raise RevisionRejected("membership_shrink")
        start = _span(row.interval_start_utc, checked.interval_start_utc, earliest=True)
        end = _span(row.interval_end_utc, checked.interval_end_utc, earliest=False)
        promoted_at = _utc(row.promoted_at)
        if row.state != PROMOTED and checked.state == PROMOTED:
            promoted_at = checked.promoted_at or _utc(now) or datetime.now(UTC)
        encoded = json.dumps(checked.analysis, sort_keys=True, separators=(",", ":"))
        same = (
            row.state == checked.state
            and current_keys == incoming_keys
            and _utc(row.interval_start_utc) == start
            and _utc(row.interval_end_utc) == end
            and row.analysis_ref == checked.analysis_ref
            and row.analysis_json == encoded
            and _utc(row.promoted_at) == promoted_at
        )
        previous = row.state
        if same:
            return ApplyResult("unchanged", previous, self._stored(row, current_members))
        moment = _utc(now) or datetime.now(UTC)
        row.state = checked.state
        row.interval_start_utc = start
        row.interval_end_utc = end
        row.promoted_at = promoted_at
        row.analysis_ref = checked.analysis_ref
        row.analysis_json = encoded
        row.updated_at = moment
        self._replace_members(db, event_id, checked.members)
        db.flush()
        return ApplyResult("updated", previous, self._stored(row, checked.members))

    def page(
        self,
        db: Session,
        *,
        state: str | None = None,
        device_id: str | None = None,
        observation_id: str | None = None,
        analysis_ref: str | None = None,
        interval_from: datetime | None = None,
        interval_until: datetime | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        order: ListOrder = "newest",
        snapshot_id: int | None = None,
    ) -> PageResult[StoredEvent]:
        order = validate_page_params(page, page_size, order)
        if state is not None and state not in {CANDIDATE, PROMOTED}:
            raise ValueError("state must be candidate or promoted")
        start = _utc(interval_from)
        end = _utc(interval_until)
        if start is not None and end is not None and end < start:
            raise ValueError("interval_until must not precede interval_from")
        model = self.event_model
        filters = self._filters(
            state=state, device_id=device_id, observation_id=observation_id,
            analysis_ref=analysis_ref, interval_from=start, interval_until=end,
        )
        maximum = db.scalar(select(func.max(model.id)).where(*filters))
        snapshot = resolve_snapshot_id(snapshot_id, maximum)
        if snapshot is not None:
            filters.append(model.id <= snapshot)
        total = db.scalar(select(func.count()).select_from(model).where(*filters)) or 0
        columns = (model.updated_at, model.id)
        ordering = tuple(column.desc() for column in columns) if order == "newest" else columns
        rows = list(db.scalars(
            select(model).where(*filters).order_by(*ordering).offset(page_offset(page, page_size)).limit(page_size)
        ))
        grouped = self._member_refs(db, [row.event_id for row in rows])
        items = [self._stored(row, grouped[row.event_id]) for row in rows]
        return PageResult(items, total, page, page_size, compute_total_pages(total, page_size), order, snapshot)

    def _filters(
        self, *, state, device_id, observation_id, analysis_ref, interval_from, interval_until,
    ):
        model = self.event_model
        filters = []
        if state is not None:
            filters.append(model.state == state)
        if analysis_ref is not None:
            filters.append(model.analysis_ref == analysis_ref)
        if device_id is not None or observation_id is not None:
            member = self.member_model
            match = select(member.event_id)
            if device_id is not None:
                match = match.where(member.device_id == device_id)
            if observation_id is not None:
                match = match.where(member.observation_id == observation_id)
            filters.append(model.event_id.in_(match))
        if interval_from is not None:
            filters.append(model.interval_end_utc.is_not(None))
            filters.append(model.interval_end_utc >= interval_from)
        if interval_until is not None:
            filters.append(model.interval_start_utc.is_not(None))
            filters.append(model.interval_start_utc <= interval_until)
        return filters

    def _replace_members(self, db: Session, event_id: str, members: tuple[MemberRef, ...]) -> None:
        member = self.member_model
        existing = list(db.scalars(select(member).where(member.event_id == event_id)))
        wanted = {item.key() for item in members}
        for row in existing:
            if (row.device_id, row.observation_id) not in wanted:
                db.delete(row)
        present = {(row.device_id, row.observation_id) for row in existing}
        for item in members:
            if item.key() not in present:
                db.add(member(event_id=event_id, device_id=item.device_id, observation_id=item.observation_id))
        db.flush()

    def _member_refs(self, db: Session, event_ids: list[str]) -> dict[str, tuple[MemberRef, ...]]:
        grouped: dict[str, list[MemberRef]] = defaultdict(list)
        if not event_ids:
            return {}
        member = self.member_model
        rows = db.scalars(select(member).where(member.event_id.in_(event_ids)))
        for row in rows:
            grouped[row.event_id].append(MemberRef(row.device_id, row.observation_id))
        return {
            event_id: tuple(sorted(grouped.get(event_id, []), key=lambda item: item.key()))
            for event_id in event_ids
        }

    def _stored(self, row: EventModel, members: tuple[MemberRef, ...]) -> StoredEvent:
        analysis = json.loads(row.analysis_json)
        if not isinstance(analysis, dict):
            analysis = {}
        return StoredEvent(
            event_id=row.event_id,
            state=row.state,
            interval_start_utc=_utc(row.interval_start_utc),
            interval_end_utc=_utc(row.interval_end_utc),
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
            promoted_at=_utc(row.promoted_at),
            analysis_ref=row.analysis_ref,
            analysis=analysis,
            members=members,
        )
