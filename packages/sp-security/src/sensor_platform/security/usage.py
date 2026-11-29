"""Bounded asynchronous usage collection and version-one SQLite persistence."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from .audit import AuditEvent, AuditStore


@dataclass(frozen=True, slots=True)
class Use:
    credential_id: str
    address: str | None


class UsageStore:
    def __init__(self, engine: Engine, retention: timedelta = timedelta(days=30)):
        self.engine = engine
        self.retention = retention

    def migrate(self) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_usage (
                    credential_id TEXT PRIMARY KEY, last_success TEXT NOT NULL
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_ip_usage (
                    credential_id TEXT NOT NULL, address TEXT NOT NULL,
                    first_seen TEXT NOT NULL, last_used TEXT NOT NULL,
                    request_count INTEGER NOT NULL,
                    PRIMARY KEY (credential_id, address)
                )
            """))
            db.execute(text("""
                CREATE INDEX IF NOT EXISTS sp_security_ip_retention
                ON sp_security_ip_usage (last_used)
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_usage_batches (
                    id TEXT PRIMARY KEY, received TEXT NOT NULL
                )
            """))
            db.execute(text("""
                CREATE INDEX IF NOT EXISTS sp_security_batch_retention
                ON sp_security_usage_batches (received)
            """))

    def apply(self, batch_id: str, received: datetime, events: tuple[Use, ...]) -> None:
        now = received.isoformat()
        with self.engine.begin() as db:
            if events:
                inserted = db.execute(text("""
                    INSERT INTO sp_security_usage_batches VALUES (:id, :now)
                    ON CONFLICT(id) DO NOTHING
                """), {"id": batch_id, "now": now})
                if not inserted.rowcount:
                    return
            cutoff = (received - self.retention).isoformat()
            db.execute(text("DELETE FROM sp_security_ip_usage WHERE last_used < :cutoff"), {
                "cutoff": cutoff,
            })
            db.execute(text("DELETE FROM sp_security_usage WHERE last_success < :cutoff"), {
                "cutoff": cutoff,
            })
            db.execute(text("DELETE FROM sp_security_usage_batches WHERE received < :cutoff"), {
                "cutoff": (received - timedelta(days=1)).isoformat(),
            })

            counts = Counter(event.credential_id for event in events)
            if counts:
                db.execute(text("""
                    INSERT INTO sp_security_usage VALUES (:id, :now)
                    ON CONFLICT(credential_id) DO UPDATE
                    SET last_success = max(last_success, excluded.last_success)
                """), [{"id": credential, "now": now} for credential in counts])

            # Preserve occurrence order, including an eviction followed by re-entry.
            # One final replacement per changed credential bounds the database writes.
            addresses: dict[str, dict[str, tuple[str, str, int]]] = {}
            for event in events:
                if event.address is None:
                    continue
                credential = event.credential_id
                if credential not in addresses:
                    rows = db.execute(text("""
                        SELECT address, first_seen, last_used, request_count
                        FROM sp_security_ip_usage WHERE credential_id = :id
                        ORDER BY last_used, rowid
                    """), {"id": credential})
                    addresses[credential] = {
                        address: (first, last, count) for address, first, last, count in rows
                    }
                recent = addresses[credential]
                first, last, count = recent.pop(event.address, (now, now, 0))
                recent[event.address] = (min(first, now), max(last, now), count + 1)
                if len(recent) > 5:
                    oldest = min(recent, key=lambda address: recent[address][1])
                    del recent[oldest]
            for credential, recent in addresses.items():
                db.execute(text("DELETE FROM sp_security_ip_usage WHERE credential_id = :id"), {
                    "id": credential,
                })
                db.execute(text("""
                    INSERT INTO sp_security_ip_usage
                    VALUES (:id, :address, :first, :last, :count)
                """), [
                    {"id": credential, "address": address, "first": first, "last": last, "count": count}
                    for address, (first, last, count) in recent.items()
                ])

    def get(self, credential_id: str) -> dict:
        with self.engine.connect() as db:
            key = {"id": credential_id}
            last = db.scalar(text("""
                SELECT last_success FROM sp_security_usage WHERE credential_id = :id
            """), key)
            rows = db.execute(text("""
                SELECT address, first_seen, last_used, request_count
                FROM sp_security_ip_usage WHERE credential_id = :id
                ORDER BY last_used DESC, rowid DESC
            """), key).mappings()
            recent = [dict(row) for row in rows]
        return {"last_success": last, "recent_source_ips": recent}


@dataclass(frozen=True, slots=True)
class Failure:
    status: int


class UsageCollector:
    def __init__(
        self, store: UsageStore, capacity: int = 4096, interval: float = 10,
        audit: AuditStore | None = None, retry_window: float = 30,
    ):
        self.store = store
        self.audit = audit
        self.interval = interval
        self.retry_window = retry_window
        self.queue: Queue[Use | Failure | AuditEvent] = Queue(maxsize=capacity)
        self.stopped = Event()
        self.thread: Thread | None = None
        self.started_at: datetime | None = None
        self.last_flush: datetime | None = None
        self.loss_observed = False
        self.dropped = 0
        self.storage_unavailable = False

    def submit(self, event: Use | Failure | AuditEvent) -> None:
        try:
            self.queue.put_nowait(event)
        except Full:
            self.loss_observed = True
            self.dropped += 1

    def start(self) -> None:
        self.stopped.clear()
        self.started_at = datetime.now(UTC)
        self.last_flush = None
        self.thread = Thread(target=self._run, name="sp-security-usage", daemon=True)
        self.thread.start()

    def stop(self, *, wait: bool = False) -> None:
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(timeout=None if wait else 5)

    def coverage(self) -> dict:
        status = "tracking unavailable"
        if self.last_flush:
            status = "partial coverage" if self.loss_observed else "collecting"
        if self.storage_unavailable:
            status = "storage unavailable"
        return {
            "collection_status": status, "last_flush": self.last_flush,
            "collection_started_at": self.started_at, "dropped_since_start": self.dropped,
        }

    def _drain(self) -> tuple[Use | Failure | AuditEvent, ...]:
        drained = []
        for _ in range(self.queue.maxsize):
            try:
                drained.append(self.queue.get_nowait())
            except Empty:
                break
        return tuple(drained)

    def _run(self) -> None:
        pending = None
        while True:
            stopping = self.stopped.wait(self.interval)
            if pending is None:
                batch, received = str(uuid4()), datetime.now(UTC)
                drained = self._drain()
                events = tuple(event for event in drained if isinstance(event, Use))
                failures = Counter(event.status for event in drained if isinstance(event, Failure))
                audits = tuple(event for event in drained if isinstance(event, AuditEvent)) + tuple(
                    AuditEvent(
                        occurred_at=received, kind="authorization" if status == 403 else "authentication",
                        outcome="denied", count=count,
                    )
                    for status, count in failures.items()
                )
                pending = batch, received, events, audits, len(drained), monotonic() + self.retry_window

            batch, received, events, audits, size, deadline = pending
            try:
                self.store.apply(batch, received, events)
                if self.audit is not None:
                    self.audit.append(audits, received, batch)
                pending = None
                self.last_flush = datetime.now(UTC)
                self.storage_unavailable = False
            except SQLAlchemyError:
                self.storage_unavailable = True
                if monotonic() >= deadline or stopping:
                    self.loss_observed |= bool(size)
                    self.dropped += size
                    pending = None
            if stopping and self.queue.empty():
                return
