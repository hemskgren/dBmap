"""Bounded asynchronous usage collection and version-one SQLite persistence."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from .audit import AuditEvent, AuditStore

FUTURE_SKEW = timedelta(minutes=2)


def _aware(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def event_stamp(event: "Use", received: datetime) -> str | None:
    """Return the stored timestamp for one successful use.

    ``occurred_at`` is the authentication time. A missing time stays the flush
    time. A time more than two minutes ahead of the collector is rejected.
    """
    received = _aware(received)
    if event.occurred_at is None:
        return received.isoformat()
    moment = _aware(event.occurred_at)
    if moment - received > FUTURE_SKEW:
        return None
    return moment.isoformat()


@dataclass(frozen=True, slots=True)
class Use:
    credential_id: str
    address: str | None
    generation: int | None = None
    epoch: str | None = None
    occurred_at: datetime | None = None

    @property
    def scoped(self) -> bool:
        return self.generation is not None and self.epoch is not None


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
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_usage_generation (
                    credential_id TEXT NOT NULL, generation INTEGER NOT NULL,
                    epoch TEXT NOT NULL, last_success TEXT NOT NULL,
                    PRIMARY KEY (credential_id, generation, epoch)
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_ip_usage_generation (
                    credential_id TEXT NOT NULL, generation INTEGER NOT NULL,
                    epoch TEXT NOT NULL, address TEXT NOT NULL,
                    first_seen TEXT NOT NULL, last_used TEXT NOT NULL,
                    request_count INTEGER NOT NULL,
                    PRIMARY KEY (credential_id, generation, epoch, address)
                )
            """))
            db.execute(text("""
                CREATE INDEX IF NOT EXISTS sp_security_ip_generation_retention
                ON sp_security_ip_usage_generation (last_used)
            """))

    def apply(self, batch_id: str, received: datetime, events: tuple[Use, ...]) -> int:
        """Store one batch. Return how many events were rejected for future skew."""
        now = _aware(received).isoformat()
        with self.engine.begin() as db:
            if events:
                inserted = db.execute(text("""
                    INSERT INTO sp_security_usage_batches VALUES (:id, :now)
                    ON CONFLICT(id) DO NOTHING
                """), {"id": batch_id, "now": now})
                if not inserted.rowcount:
                    return 0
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
            db.execute(text("""
                DELETE FROM sp_security_ip_usage_generation WHERE last_used < :cutoff
            """), {"cutoff": cutoff})
            db.execute(text("""
                DELETE FROM sp_security_usage_generation WHERE last_success < :cutoff
            """), {"cutoff": cutoff})

            accepted: list[tuple[Use, str]] = []
            rejected = 0
            for event in events:
                stamp = event_stamp(event, received)
                if stamp is None:
                    rejected += 1
                else:
                    accepted.append((event, stamp))
            legacy = tuple(item for item in accepted if not item[0].scoped)
            scoped = tuple(item for item in accepted if item[0].scoped)
            latest: dict[str, str] = {}
            for event, stamp in legacy:
                current = latest.get(event.credential_id)
                if current is None or stamp > current:
                    latest[event.credential_id] = stamp
            if latest:
                db.execute(text("""
                    INSERT INTO sp_security_usage VALUES (:id, :now)
                    ON CONFLICT(credential_id) DO UPDATE
                    SET last_success = max(last_success, excluded.last_success)
                """), [{"id": credential, "now": stamp} for credential, stamp in latest.items()])

            scoped_latest: dict[tuple, str] = {}
            for event, stamp in scoped:
                key = (event.credential_id, event.generation, event.epoch)
                current = scoped_latest.get(key)
                if current is None or stamp > current:
                    scoped_latest[key] = stamp
            if scoped_latest:
                db.execute(text("""
                    INSERT INTO sp_security_usage_generation
                    VALUES (:id, :generation, :epoch, :now)
                    ON CONFLICT(credential_id, generation, epoch) DO UPDATE
                    SET last_success = max(last_success, excluded.last_success)
                """), [
                    {"id": credential, "generation": generation, "epoch": epoch, "now": stamp}
                    for (credential, generation, epoch), stamp in scoped_latest.items()
                ])

            # Preserve occurrence order, including an eviction followed by re-entry.
            # One final replacement per changed credential bounds the database writes.
            addresses: dict[str, dict[str, tuple[str, str, int]]] = {}
            for event, stamp in legacy:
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
                first, last, count = recent.pop(event.address, (stamp, stamp, 0))
                recent[event.address] = (min(first, stamp), max(last, stamp), count + 1)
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
            self._apply_scoped_addresses(db, scoped)
            return rejected

    def _apply_scoped_addresses(self, db, events: tuple[tuple[Use, str], ...]) -> None:
        addresses: dict[tuple, dict[str, tuple[str, str, int]]] = {}
        for event, stamp in events:
            if event.address is None:
                continue
            key = (event.credential_id, event.generation, event.epoch)
            if key not in addresses:
                rows = db.execute(text("""
                    SELECT address, first_seen, last_used, request_count
                    FROM sp_security_ip_usage_generation
                    WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
                    ORDER BY last_used, rowid
                """), {"id": key[0], "generation": key[1], "epoch": key[2]})
                addresses[key] = {
                    address: (first, last, count) for address, first, last, count in rows
                }
            recent = addresses[key]
            first, last, count = recent.pop(event.address, (stamp, stamp, 0))
            recent[event.address] = (min(first, stamp), max(last, stamp), count + 1)
            if len(recent) > 5:
                oldest = min(recent, key=lambda address: recent[address][1])
                del recent[oldest]
        for (credential, generation, epoch), recent in addresses.items():
            db.execute(text("""
                DELETE FROM sp_security_ip_usage_generation
                WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
            """), {"id": credential, "generation": generation, "epoch": epoch})
            db.execute(text("""
                INSERT INTO sp_security_ip_usage_generation
                VALUES (:id, :generation, :epoch, :address, :first, :last, :count)
            """), [
                {
                    "id": credential, "generation": generation, "epoch": epoch,
                    "address": address, "first": first, "last": last, "count": count,
                }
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

    def get_generation(self, credential_id: str, generation: int, epoch: str) -> dict:
        with self.engine.connect() as db:
            key = {"id": credential_id, "generation": generation, "epoch": epoch}
            last = db.scalar(text("""
                SELECT last_success FROM sp_security_usage_generation
                WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
            """), key)
            rows = db.execute(text("""
                SELECT address, first_seen, last_used, request_count
                FROM sp_security_ip_usage_generation
                WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
                ORDER BY last_used DESC, rowid DESC
            """), key).mappings()
            recent = [dict(row) for row in rows]
        return {"last_success": last, "recent_source_ips": recent}

    def iter_recorded(self):
        with self.engine.connect() as db:
            legacy = db.execute(text("""
                SELECT credential_id, last_success FROM sp_security_usage
                ORDER BY credential_id
            """)).mappings()
            for row in legacy:
                yield {
                    "credential_id": row["credential_id"], "generation": None,
                    "epoch": None, "last_success": row["last_success"], "identity": "legacy",
                }
            scoped = db.execute(text("""
                SELECT credential_id, generation, epoch, last_success
                FROM sp_security_usage_generation
                ORDER BY credential_id, generation, epoch
            """)).mappings()
            for row in scoped:
                yield {**dict(row), "identity": "configured"}


def source_summary(usage: dict) -> dict:
    """Separate a missing trusted address from a credential that has no recorded use."""
    recent = usage["recent_source_ips"]
    latest = recent[0] if recent else {}
    if recent:
        attribution = "recorded"
    elif usage["last_success"] is not None:
        attribution = "unavailable"
    else:
        attribution = "not_observed"
    return {
        "source_attribution": attribution,
        "last_observed_source_ip": latest.get("address"),
        "last_observed_source_ip_at": latest.get("last_used"),
    }


@dataclass(frozen=True, slots=True)
class Failure:
    """An authentication or authorization denial. Identity is omitted for status 401.

    ``reason_observed`` is false when the producer cannot see a reason. The
    stored reason then stays empty instead of becoming ``credential_rejected``.
    """

    status: int
    occurred_at: datetime | None = None
    protocol: str = "https"
    mechanism: str | None = None
    operation: str = "operation.other"
    reason: str | None = None
    source: str | None = None
    principal_id: str | None = None
    credential_id: str | None = None
    service_id: str | None = None
    reason_observed: bool = True


@dataclass(frozen=True, slots=True)
class PolicyGap:
    """The policy engine failed or returned no decision. Not a generic HTTP 503."""

    occurred_at: datetime | None = None
    principal_id: str | None = None
    credential_id: str | None = None
    service_id: str | None = None


class UsageCollector:
    def __init__(
        self, store: UsageStore, capacity: int = 4096, interval: float = 10,
        audit: AuditStore | None = None, retry_window: float = 30,
        protected_capacity: int = 1024,
    ):
        self.store = store
        self.audit = audit
        self.interval = interval
        self.retry_window = retry_window
        self.service_id: str | None = None
        self.queue: Queue[Use] = Queue(maxsize=capacity)
        self.denial: Queue[Failure] = Queue(maxsize=capacity)
        self.protected: Queue[AuditEvent | PolicyGap] = Queue(maxsize=protected_capacity)
        self.held: list[AuditEvent] = []
        self.stopped = Event()
        self.thread: Thread | None = None
        self.started_at: datetime | None = None
        self.last_flush: datetime | None = None
        self.loss_observed = False
        self.dropped = 0
        self.denial_dropped = 0
        self.protected_dropped = 0
        self.audit_pending = 0
        self.policy_unavailable = 0
        self.future_rejected = 0
        self.storage_unavailable = False

    def submit(self, event: Use | Failure | AuditEvent | PolicyGap) -> None:
        if isinstance(event, Failure):
            target, loss = self.denial, "denial_dropped"
        elif isinstance(event, (AuditEvent, PolicyGap)):
            target, loss = self.protected, "protected_dropped"
        else:
            target, loss = self.queue, "dropped"
        try:
            target.put_nowait(event)
        except Full:
            self.loss_observed = True
            setattr(self, loss, getattr(self, loss) + 1)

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
            "denial_dropped_since_start": self.denial_dropped,
            "protected_dropped_since_start": self.protected_dropped,
            "audit_pending": self.audit_pending,
            "policy_unavailable_since_start": self.policy_unavailable,
            "future_rejected_since_start": self.future_rejected,
        }

    def flush_ready(self) -> None:
        """Apply the events already queued. The collector thread may also flush them."""
        from .audit import FLUSH_KEY_LIMIT

        received = datetime.now(UTC)
        drained = self._drain()
        events = tuple(event for event in drained if isinstance(event, Use))
        merged = self._audit_from(drained, received)
        writing, rest = merged[:FLUSH_KEY_LIMIT], merged[FLUSH_KEY_LIMIT:]
        batch = str(uuid4())
        self.future_rejected += self.store.apply(batch, received, events)
        if self.audit is not None and writing:
            self.audit.append(writing, received, batch)
        self.held = [*self.held, *rest]
        self.audit_pending = sum(item.count for item in self.held)
        self.last_flush = datetime.now(UTC)

    def _queues_empty(self) -> bool:
        return self.queue.empty() and self.denial.empty() and self.protected.empty()

    def _drain(self) -> tuple[Use | Failure | AuditEvent | PolicyGap, ...]:
        drained = []
        for target in (self.protected, self.queue, self.denial):
            for _ in range(target.maxsize):
                try:
                    drained.append(target.get_nowait())
                except Empty:
                    break
        return tuple(drained)

    def _audit_from(self, drained, received: datetime) -> list[AuditEvent]:
        from .audit import merge_events

        audits: list[AuditEvent] = []
        for event in drained:
            if isinstance(event, AuditEvent):
                audits.append(self._stamp_service(event))
            elif isinstance(event, PolicyGap):
                self.policy_unavailable += 1
                when = event.occurred_at or received
                audits.append(AuditEvent(
                    occurred_at=when, first_seen=when, kind="policy", outcome="unavailable",
                    reason="policy_unavailable", operation="policy.evaluate", protocol="https",
                    principal_id=event.principal_id, credential_id=event.credential_id,
                    service_id=event.service_id or self.service_id, context="recorded",
                    source_state="unavailable",
                ))
            elif isinstance(event, Failure):
                from .source import canonical_address
                when = event.occurred_at or received
                denied = event.status == 403
                source = canonical_address(event.source) if event.source else None
                if event.reason_observed:
                    reason = event.reason or ("not_authorized" if denied else "credential_rejected")
                else:
                    reason = event.reason if event.reason else None
                audits.append(AuditEvent(
                    occurred_at=when, first_seen=when,
                    kind="authorization" if denied else "authentication",
                    outcome="denied", count=1, protocol=event.protocol or "https",
                    mechanism=event.mechanism, operation=event.operation,
                    reason=reason,
                    source=source,
                    source_state="recorded" if source else "unavailable",
                    principal_id=event.principal_id if denied else None,
                    credential_id=event.credential_id if denied else None,
                    service_id=event.service_id or self.service_id, context="recorded",
                ))
        merged = merge_events([*self.held, *audits])
        self.held = []
        return merged

    def _stamp_service(self, event: AuditEvent) -> AuditEvent:
        if event.service_id or not self.service_id:
            return event
        return event.model_copy(update={"service_id": self.service_id})

    def _run(self) -> None:
        from .audit import FLUSH_KEY_LIMIT

        pending = None
        while True:
            if pending is None:
                self.stopped.wait(0 if self.held else self.interval)
                received = datetime.now(UTC)
                drained = self._drain()
                events = tuple(event for event in drained if isinstance(event, Use))
                merged = self._audit_from(drained, received)
                if not events and not merged:
                    if self.stopped.is_set() and self._queues_empty() and not self.held:
                        return
                    if self.stopped.is_set() and not self.held and self._queues_empty():
                        return
                    if not self.stopped.is_set():
                        continue
                    if self._queues_empty() and not self.held:
                        return
                batch = str(uuid4())
                writing, rest = merged[:FLUSH_KEY_LIMIT], merged[FLUSH_KEY_LIMIT:]
                self.audit_pending = sum(item.count for item in rest)
                pending = (
                    batch, received, events, writing, rest,
                    len(drained) + sum(item.count for item in writing),
                    monotonic() + self.retry_window,
                )
            batch, received, events, writing, rest, size, deadline = pending
            try:
                self.future_rejected += self.store.apply(batch, received, events)
                if self.audit is not None and writing:
                    self.audit.append(writing, received, batch)
                self.held = list(rest)
                self.audit_pending = sum(item.count for item in self.held)
                pending = None
                self.last_flush = datetime.now(UTC)
                self.storage_unavailable = False
            except SQLAlchemyError:
                self.storage_unavailable = True
                if monotonic() >= deadline or self.stopped.is_set():
                    lost = size + sum(item.count for item in rest)
                    self.loss_observed |= bool(lost)
                    self.dropped += lost
                    self.held = []
                    self.audit_pending = 0
                    pending = None
            if (
                self.stopped.is_set() and pending is None and not self.held
                and self._queues_empty()
            ):
                return
