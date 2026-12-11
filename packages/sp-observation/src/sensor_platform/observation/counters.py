"""Lifetime and bounded UTC interval counts for report admission."""

from datetime import UTC, datetime

from sqlalchemy import DateTime, Integer, String, case, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

WINDOWS = {3_600: 48, 86_400: 30}
OUTCOMES = ("accepted", "rejected", "duplicates")
FIELDS = ("received", *OUTCOMES)
MAX_TOTAL = 2**63 - 1


class AdmissionCounts:
    received: Mapped[int] = mapped_column(Integer, default=0)
    accepted: Mapped[int] = mapped_column(Integer, default=0)
    rejected: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)


class AdmissionTotals(AdmissionCounts):
    __tablename__ = "observation_admission_totals"

    node_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AdmissionBucket(AdmissionCounts):
    __tablename__ = "observation_admission_buckets"

    node_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    resolution_s: Mapped[int] = mapped_column(Integer, primary_key=True)
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[int] = mapped_column(Integer)


def _increment(column, delta):
    return case((column > MAX_TOTAL - delta, MAX_TOTAL), else_=column + delta)


def _timestamp(value: datetime) -> str:
    return value.replace(tzinfo=UTC).isoformat() if value.tzinfo is None else value.isoformat()


class AdmissionStore:
    def __init__(self, totals: type[AdmissionTotals], buckets: type[AdmissionBucket]):
        self.totals = totals
        self.buckets = buckets

    def record(self, db: Session, node_id: str, outcome: str, now: datetime) -> None:
        if outcome not in OUTCOMES:
            raise ValueError("invalid report outcome")
        deltas = {"received": 1, outcome: 1}
        totals = self.totals.__table__
        db.execute(insert(totals).values(
            node_id=node_id, started_at=now, updated_at=now, **deltas,
        ).on_conflict_do_update(
            index_elements=["node_id"],
            set_={
                "updated_at": case((totals.c.updated_at < now, now), else_=totals.c.updated_at),
                **{name: _increment(totals.c[name], count) for name, count in deltas.items()},
            },
        ))
        table = self.buckets.__table__
        rows = []
        for resolution, slots in WINDOWS.items():
            bucket = int(now.timestamp()) // resolution
            rows.append(dict(node_id=node_id, resolution_s=resolution, slot=bucket % slots,
                             bucket=bucket, **deltas))
        statement = insert(table).values(rows)
        bucket = statement.excluded.bucket
        same_slot = table.c.bucket == bucket
        db.execute(statement.on_conflict_do_update(
            index_elements=["node_id", "resolution_s", "slot"],
            set_={
                "bucket": bucket,
                **{name: case((same_slot, _increment(table.c[name], deltas.get(name, 0))),
                              else_=deltas.get(name, 0)) for name in FIELDS},
            },
            where=table.c.bucket <= bucket,
        ))

    def view(self, db: Session, node_id: str, now: datetime) -> dict:
        row = db.get(self.totals, node_id)
        aggregations = []
        bucket = self.buckets
        for seconds, slots in WINDOWS.items():
            latest = int(now.timestamp()) // seconds
            rows = db.scalars(select(bucket).where(
                bucket.node_id == node_id, bucket.resolution_s == seconds,
                bucket.bucket.between(latest - slots + 1, latest),
            ).order_by(bucket.bucket)) if row else []
            aggregations.append({
                "resolution_seconds": seconds,
                "retention_seconds": seconds * slots,
                "buckets": [{
                    "start": datetime.fromtimestamp(item.bucket * seconds, UTC).isoformat(),
                    "server_measured": {name: getattr(item, name) for name in FIELDS},
                } for item in rows],
            })
        return {
            "started_at": _timestamp(row.started_at) if row else None,
            "updated_at": _timestamp(row.updated_at) if row else None,
            "server_measured": {name: getattr(row, name) for name in FIELDS} if row else None,
            "aggregations": aggregations,
        }
