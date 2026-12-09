"""Secret-safe security event types and bounded audit persistence.

Limits below are Sensor Platform defaults. Products do not replace them with
their own constants. A denial flood cannot evict credential or policy rows,
and a flush writes at most FLUSH_KEY_LIMIT aggregate keys. Events past that
limit stay queued for a later flush.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Engine, text

WINDOW_SECONDS = 600
FLUSH_KEY_LIMIT = 256
SOURCE_LIMIT = 32
DENIAL_CAP = 45_000
PROTECTED_CAP = 5_000
RETENTION = timedelta(days=30)

REASONS = frozenset({
    "credential_missing",
    "credential_unrecognized",
    "credential_rejected",
    "not_authorized",
    "policy_unavailable",
    "credential_created",
    "credential_rotated",
    "credential_revoked",
})
OPERATIONS = frozenset({
    "hub.api",
    "device.desired_firmware.read",
    "device.ota_image.read",
    "session.login",
    "session.access",
    "peer.access",
    "regional.api",
    "credential.create",
    "credential.rotate",
    "policy.evaluate",
    "operation.other",
})
MECHANISMS = frozenset({"bearer", "bootstrap", "session", "password", "mqtt-password"})
PROTOCOLS = frozenset({"https", "mqtt"})
DENIAL_KINDS = frozenset({"authentication", "authorization"})
LEGACY_KINDS = frozenset({"credential_created", "credential_rotated", "inventory"})
KINDS = DENIAL_KINDS | frozenset({"credential", "policy"}) | LEGACY_KINDS
_IDENTITY = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")
_ADDED = (
    ("first_seen", "TEXT"),
    ("service_id", "TEXT"),
    ("protocol", "TEXT"),
    ("mechanism", "TEXT"),
    ("operation", "TEXT"),
    ("reason", "TEXT"),
    ("source", "TEXT"),
    ("source_state", "TEXT"),
    ("context", "TEXT"),
    ("window_start", "TEXT"),
    ("aggregate_key", "TEXT"),
)


def event_stamp(value: datetime) -> str:
    moment = value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_stamp(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(value).astimezone(UTC)


def window_start(moment: datetime) -> datetime:
    """Fixed 10-minute boundary. The same instant always selects the same window."""
    stamp = int(parse_stamp(moment).timestamp())
    return datetime.fromtimestamp(stamp - (stamp % WINDOW_SECONDS), UTC)


def _blank(value: str | None) -> str:
    return value or ""


class AuditEvent(BaseModel):
    occurred_at: datetime
    kind: str
    outcome: Literal["success", "denied", "unavailable"]
    credential_id: str | None = None
    principal_id: str | None = None
    count: int = 1
    first_seen: datetime | None = None
    service_id: str | None = None
    protocol: str | None = None
    mechanism: str | None = None
    operation: str | None = None
    reason: str | None = None
    source: str | None = None
    source_state: Literal["recorded", "unavailable", "suppressed"] | None = None
    context: Literal["legacy", "recorded"] = "recorded"
    window_start: datetime | None = None

    def normalized(self) -> "AuditEvent":
        """Return the event that may be stored. Authentication failures carry no identity."""
        occurred = parse_stamp(self.occurred_at)
        first = parse_stamp(self.first_seen or occurred)
        kind = self.kind if self.kind in KINDS else "authentication"
        protocol = self.protocol if self.protocol in PROTOCOLS else None
        mechanism = self.mechanism if self.mechanism in MECHANISMS else None
        operation = self.operation if self.operation in OPERATIONS else (
            "operation.other" if self.context != "legacy" else None
        )
        reason = self.reason if self.reason in REASONS else None
        principal = self.principal_id if self.principal_id and _IDENTITY.fullmatch(self.principal_id) else None
        credential = self.credential_id if self.credential_id and _IDENTITY.fullmatch(self.credential_id) else None
        if kind == "authentication" and self.outcome == "denied":
            principal = None
            credential = None
        source_state = self.source_state
        source = self.source
        if self.context == "legacy":
            source_state = source_state or "unavailable"
            source = None
        elif source_state == "suppressed":
            source = None
        elif source_state != "recorded":
            source_state = "unavailable"
            source = None
        return self.model_copy(update={
            "occurred_at": occurred,
            "first_seen": first,
            "kind": kind,
            "protocol": protocol,
            "mechanism": mechanism,
            "operation": operation,
            "reason": reason,
            "principal_id": principal,
            "credential_id": credential,
            "source": source,
            "source_state": source_state,
            "window_start": window_start(first),
            "count": max(1, self.count),
        })


def _replaced_aggregate_key(key: str | None, previous: str, current: str) -> str | None:
    if key is None:
        return None
    head, separator, tail = key.partition("\x1f")
    if head != previous:
        raise ValueError("stored service identity does not match its aggregate key")
    return current + separator + tail if separator else current


def aggregate_key(event: AuditEvent) -> str | None:
    if event.context != "recorded":
        return None
    opened = event.window_start or window_start(event.first_seen or event.occurred_at)
    parts = (
        _blank(event.service_id), _blank(event.protocol), event.kind, event.outcome,
        _blank(event.mechanism), _blank(event.operation), _blank(event.reason),
        event_stamp(opened), event.source_state or "unavailable", _blank(event.source),
        _blank(event.principal_id), _blank(event.credential_id),
    )
    return "\x1f".join(parts)


def context_without_source(event: AuditEvent) -> tuple:
    opened = event.window_start or window_start(event.first_seen or event.occurred_at)
    return (
        _blank(event.service_id), _blank(event.protocol), event.kind, event.outcome,
        _blank(event.mechanism), _blank(event.operation), _blank(event.reason),
        event_stamp(opened), _blank(event.principal_id), _blank(event.credential_id),
    )


def merge_events(events: tuple[AuditEvent, ...] | list[AuditEvent]) -> list[AuditEvent]:
    """Combine counts for one aggregate key. Protected kinds sort ahead of denials."""
    merged: dict[str, AuditEvent] = {}
    for event in events:
        item = event.normalized()
        key = aggregate_key(item) or f"legacy:{id(item)}"
        current = merged.get(key)
        if current is None:
            merged[key] = item
            continue
        first = min(parse_stamp(current.first_seen or current.occurred_at), parse_stamp(item.first_seen or item.occurred_at))
        last = max(parse_stamp(current.occurred_at), parse_stamp(item.occurred_at))
        merged[key] = current.model_copy(update={
            "count": current.count + item.count,
            "first_seen": first,
            "occurred_at": last,
        })

    def order(item: AuditEvent) -> tuple:
        denial = item.kind in DENIAL_KINDS and item.outcome == "denied"
        return (
            1 if denial else 0,
            event_stamp(item.window_start or item.occurred_at),
            item.kind, _blank(item.operation), _blank(item.reason), _blank(item.source),
            event_stamp(item.occurred_at),
        )

    return sorted(merged.values(), key=order)


class AuditStore:
    def __init__(
        self, engine: Engine, retention: timedelta = RETENTION,
        denial_cap: int = DENIAL_CAP, protected_cap: int = PROTECTED_CAP,
        cap: int | None = None,
    ):
        if cap is not None:
            protected_cap = max(1, cap // 10)
            denial_cap = max(0, cap - protected_cap)
        if retention <= timedelta(0) or denial_cap < 0 or protected_cap < 1:
            raise ValueError("audit retention and capacity must be positive")
        self.engine = engine
        self.retention = retention
        self.denial_cap = denial_cap
        self.protected_cap = protected_cap
        self.cap = denial_cap + protected_cap

    def migrate(self) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at TEXT NOT NULL, kind TEXT NOT NULL,
                    outcome TEXT NOT NULL, credential_id TEXT,
                    principal_id TEXT, count INTEGER NOT NULL
                )
            """))
            present = {row[1] for row in db.execute(text("PRAGMA table_info(sp_security_audit)"))}
            for name, column_type in _ADDED:
                if name not in present:
                    db.execute(text(f"ALTER TABLE sp_security_audit ADD COLUMN {name} {column_type}"))
            db.execute(text("""
                UPDATE sp_security_audit
                SET first_seen = COALESCE(first_seen, occurred_at),
                    source_state = COALESCE(source_state, 'unavailable'),
                    context = COALESCE(context, 'legacy')
                WHERE context IS NULL OR first_seen IS NULL OR source_state IS NULL
            """))
            db.execute(text("""
                CREATE INDEX IF NOT EXISTS sp_security_audit_occurred
                ON sp_security_audit (occurred_at, id)
            """))
            db.execute(text("""
                CREATE UNIQUE INDEX IF NOT EXISTS sp_security_audit_aggregate
                ON sp_security_audit (aggregate_key)
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_audit_batches (
                    id TEXT PRIMARY KEY, recorded_at TEXT NOT NULL
                )
            """))

    def rename_service_id(self, previous: str, current: str) -> int:
        """Rewrite one stored service identity. Credential and usage rows stay."""
        if previous == current or not _IDENTITY.fullmatch(previous) or not _IDENTITY.fullmatch(current):
            raise ValueError("service identity")
        changed = 0
        with self.engine.begin() as db:
            rows = db.execute(text("""
                SELECT id, aggregate_key, count, first_seen, occurred_at
                FROM sp_security_audit
                WHERE service_id = :previous
                ORDER BY id
            """), {"previous": previous}).fetchall()
            planned = [(row, _replaced_aggregate_key(row.aggregate_key, previous, current)) for row in rows]
            for row, key in planned:
                conflict = None
                if key is not None:
                    conflict = db.execute(text("""
                        SELECT id, count, first_seen, occurred_at
                        FROM sp_security_audit WHERE aggregate_key = :key
                    """), {"key": key}).one_or_none()
                if conflict is not None and conflict.id != row.id:
                    db.execute(text("""
                        UPDATE sp_security_audit
                        SET count = count + :count,
                            first_seen = min(first_seen, :first_seen),
                            occurred_at = max(occurred_at, :occurred_at)
                        WHERE id = :id
                    """), {
                        "id": conflict.id, "count": row.count,
                        "first_seen": row.first_seen, "occurred_at": row.occurred_at,
                    })
                    db.execute(text("DELETE FROM sp_security_audit WHERE id = :id"), {"id": row.id})
                else:
                    db.execute(text("""
                        UPDATE sp_security_audit
                        SET service_id = :current, aggregate_key = :key
                        WHERE id = :id AND service_id = :previous
                    """), {
                        "id": row.id, "current": current, "key": key, "previous": previous,
                    })
                changed += 1
        return changed

    def append(
        self, events: tuple[AuditEvent, ...] | list[AuditEvent], now: datetime,
        batch_id: str | None = None,
    ) -> None:
        prepared = [event.normalized() for event in events]
        with self.engine.begin() as db:
            if prepared and batch_id is not None:
                marker = db.execute(text("""
                    INSERT INTO sp_security_audit_batches VALUES (:id, :now)
                    ON CONFLICT(id) DO NOTHING
                """), {"id": batch_id, "now": event_stamp(now)})
                if not marker.rowcount:
                    return
            db.execute(text("DELETE FROM sp_security_audit_batches WHERE recorded_at < :cutoff"), {
                "cutoff": event_stamp(now - timedelta(days=1)),
            })
            accepted: dict[tuple, set[str]] = {}
            for event in prepared:
                stored = self._limited(db, event, accepted)
                self._upsert(db, stored)
            self._expire(db, now)

    def _limited(self, db, event: AuditEvent, accepted: dict[tuple, set[str]]) -> AuditEvent:
        if event.context != "recorded" or event.source_state != "recorded" or not event.source:
            return event
        group = context_without_source(event)
        known = accepted.get(group)
        if known is None:
            rows = db.execute(text("""
                SELECT source FROM sp_security_audit
                WHERE context = 'recorded' AND source_state = 'recorded'
                  AND coalesce(service_id, '') = :service_id
                  AND coalesce(protocol, '') = :protocol
                  AND kind = :kind AND outcome = :outcome
                  AND coalesce(mechanism, '') = :mechanism
                  AND coalesce(operation, '') = :operation
                  AND coalesce(reason, '') = :reason
                  AND window_start = :window_start
                  AND coalesce(principal_id, '') = :principal_id
                  AND coalesce(credential_id, '') = :credential_id
            """), {
                "service_id": group[0], "protocol": group[1], "kind": group[2],
                "outcome": group[3], "mechanism": group[4], "operation": group[5],
                "reason": group[6], "window_start": group[7], "principal_id": group[8],
                "credential_id": group[9],
            }).scalars()
            known = {row for row in rows if row}
            accepted[group] = known
        if event.source in known:
            return event
        if len(known) < SOURCE_LIMIT:
            known.add(event.source)
            return event
        return event.model_copy(update={"source": None, "source_state": "suppressed"})

    def _upsert(self, db, event: AuditEvent) -> None:
        key = aggregate_key(event)
        last = event_stamp(event.occurred_at)
        first = event_stamp(event.first_seen or event.occurred_at)
        opened = event_stamp(event.window_start or window_start(event.occurred_at))
        payload = {
            "occurred_at": last, "first_seen": first, "kind": event.kind,
            "outcome": event.outcome, "credential_id": event.credential_id,
            "principal_id": event.principal_id, "count": event.count,
            "service_id": event.service_id, "protocol": event.protocol,
            "mechanism": event.mechanism, "operation": event.operation,
            "reason": event.reason, "source": event.source,
            "source_state": event.source_state, "context": event.context,
            "window_start": opened, "aggregate_key": key,
        }
        if key is None:
            db.execute(text("""
                INSERT INTO sp_security_audit (
                    occurred_at, first_seen, kind, outcome, credential_id, principal_id,
                    count, service_id, protocol, mechanism, operation, reason, source,
                    source_state, context, window_start, aggregate_key
                ) VALUES (
                    :occurred_at, :first_seen, :kind, :outcome, :credential_id, :principal_id,
                    :count, :service_id, :protocol, :mechanism, :operation, :reason, :source,
                    :source_state, :context, :window_start, :aggregate_key
                )
            """), payload)
            return
        db.execute(text("""
            INSERT INTO sp_security_audit (
                occurred_at, first_seen, kind, outcome, credential_id, principal_id,
                count, service_id, protocol, mechanism, operation, reason, source,
                source_state, context, window_start, aggregate_key
            ) VALUES (
                :occurred_at, :first_seen, :kind, :outcome, :credential_id, :principal_id,
                :count, :service_id, :protocol, :mechanism, :operation, :reason, :source,
                :source_state, :context, :window_start, :aggregate_key
            )
            ON CONFLICT(aggregate_key) DO UPDATE SET
                count = count + excluded.count,
                first_seen = min(first_seen, excluded.first_seen),
                occurred_at = max(occurred_at, excluded.occurred_at)
        """), payload)

    def _expire(self, db, now: datetime) -> None:
        db.execute(text("DELETE FROM sp_security_audit WHERE occurred_at < :cutoff"), {
            "cutoff": event_stamp(now - self.retention),
        })
        denial = "kind IN ('authentication', 'authorization') AND outcome = 'denied'"
        db.execute(text(f"""
            DELETE FROM sp_security_audit WHERE id IN (
                SELECT id FROM sp_security_audit WHERE {denial}
                ORDER BY occurred_at DESC, id DESC LIMIT -1 OFFSET :cap
            )
        """), {"cap": self.denial_cap})
        db.execute(text(f"""
            DELETE FROM sp_security_audit WHERE id IN (
                SELECT id FROM sp_security_audit WHERE NOT ({denial})
                ORDER BY occurred_at DESC, id DESC LIMIT -1 OFFSET :cap
            )
        """), {"cap": self.protected_cap})

    def generations(self) -> dict[str, AuditEvent]:
        with self.engine.connect() as db:
            events = db.execute(text("""
                SELECT * FROM sp_security_audit
                WHERE (
                    kind IN ('credential_created', 'credential_rotated')
                    OR reason IN ('credential_created', 'credential_rotated')
                ) AND credential_id IS NOT NULL
                ORDER BY occurred_at, id
            """))
            found = {}
            for row in events.mappings():
                event = self._event(row)
                found[event.credential_id] = event
            return found

    def credential_lifecycle(self) -> dict[str, tuple[AuditEvent | None, AuditEvent | None]]:
        """Return the persisted creation and the latest rotation for each credential.

        A rotation event is not used as the creation time. A credential with only
        a rotation event has an unknown creation time.
        """
        with self.engine.connect() as db:
            events = db.execute(text("""
                SELECT * FROM sp_security_audit
                WHERE (
                    kind IN ('credential_created', 'credential_rotated')
                    OR reason IN ('credential_created', 'credential_rotated')
                ) AND credential_id IS NOT NULL
                ORDER BY occurred_at, id
            """))
            grouped: dict[str, tuple[AuditEvent | None, AuditEvent | None]] = {}
            for row in events.mappings():
                event = self._event(row)
                if event.credential_id is None:
                    continue
                created, rotated = grouped.get(event.credential_id, (None, None))
                if event.kind == "credential_rotated" or event.reason == "credential_rotated":
                    rotated = event
                elif event.kind == "credential_created" or event.reason == "credential_created":
                    created = created or event
                grouped[event.credential_id] = (created, rotated)
            return grouped

    def recent(self, limit: int) -> list[AuditEvent]:
        return list(self.iter_recent(max(0, min(limit, 500))))

    def iter_recent(self, limit: int | None = None):
        with self.engine.connect() as db:
            events = db.execute(text("""
                SELECT * FROM sp_security_audit
                ORDER BY occurred_at DESC, id DESC LIMIT :limit
            """), {"limit": limit if limit is not None else self.cap})
            yield from (self._event(row) for row in events.mappings())

    def matching_ids(self, filters: dict[str, str], order: str) -> list[int]:
        clauses, params = [], {}
        allowed = {
            "kind": KINDS, "outcome": {"success", "denied", "unavailable"},
            "protocol": PROTOCOLS, "operation": OPERATIONS, "reason": REASONS,
            "source_state": {"recorded", "unavailable", "suppressed"},
            "context": {"legacy", "recorded"},
        }
        for name, choices in allowed.items():
            value = filters.get(name)
            if not value:
                continue
            if value not in choices:
                raise ValueError(name)
            if name == "context" and value == "legacy":
                clauses.append("(context = 'legacy' OR context IS NULL)")
            else:
                clauses.append(f"{name} = :{name}")
                params[name] = value
        service = filters.get("service_id")
        if service:
            if not _IDENTITY.fullmatch(service):
                raise ValueError("service_id")
            clauses.append("service_id = :service_id")
            params["service_id"] = service
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        direction = "ASC" if order == "oldest" else "DESC"
        with self.engine.connect() as db:
            rows = db.execute(text(f"""
                SELECT id FROM sp_security_audit {where}
                ORDER BY occurred_at {direction}, id {direction}
            """), params)
            return [row[0] for row in rows]

    def fetch(self, ids: list[int]) -> list[dict]:
        if not ids:
            return []
        params = {f"id{index}": value for index, value in enumerate(ids)}
        holders = ", ".join(f":id{index}" for index in range(len(ids)))
        with self.engine.connect() as db:
            rows = db.execute(text(f"SELECT * FROM sp_security_audit WHERE id IN ({holders})"), params)
            by_id = {row["id"]: self.record(row) for row in rows.mappings()}
        return [by_id[value] for value in ids if value in by_id]

    def record(self, row) -> dict:
        event = self._event(row)
        last = parse_stamp(event.occurred_at)
        first = parse_stamp(event.first_seen or last)
        source = event.source if event.source_state == "recorded" else None
        return {
            "occurred_at": last, "first_seen": first, "last_seen": last,
            "kind": event.kind, "outcome": event.outcome, "count": event.count,
            "service_id": event.service_id, "protocol": event.protocol,
            "mechanism": event.mechanism, "operation": event.operation,
            "reason": event.reason, "source": source,
            "source_state": event.source_state or "unavailable",
            "context": event.context, "principal_id": event.principal_id,
            "credential_id": event.credential_id,
            "window_start": event.window_start,
        }

    def _event(self, row) -> AuditEvent:
        data = dict(row)
        data.pop("id", None)
        data.pop("aggregate_key", None)
        if data.get("context") is None:
            data["context"] = "legacy"
        if data.get("source_state") is None:
            data["source_state"] = "unavailable"
        if data.get("first_seen") is None:
            data["first_seen"] = data.get("occurred_at")
        return AuditEvent.model_validate(data)

    def database_bytes(self) -> dict[str, int]:
        """File sizes for the store and its rollback journal, when SQLite exposes them."""
        path = self.engine.url.database
        sizes = {"database": 0, "journal": 0, "wal": 0}
        if not path:
            return sizes
        from pathlib import Path
        database = Path(path)
        for name, candidate in (
            ("database", database), ("journal", Path(str(database) + "-journal")),
            ("wal", Path(str(database) + "-wal")),
        ):
            if candidate.is_file():
                sizes[name] = candidate.stat().st_size
        return sizes
