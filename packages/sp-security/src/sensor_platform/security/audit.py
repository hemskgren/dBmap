"""Secret-safe security event types and bounded audit persistence."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Engine, text


class AuditEvent(BaseModel):
    occurred_at: datetime
    kind: Literal[
        "authentication", "authorization", "credential", "credential_created",
        "credential_rotated", "inventory", "policy",
    ]
    outcome: Literal["success", "denied", "unavailable"]
    credential_id: str | None = None
    principal_id: str | None = None
    count: int = 1


class AuditStore:
    def __init__(
        self, engine: Engine, retention: timedelta = timedelta(days=30), cap: int = 50_000,
    ):
        if retention <= timedelta(0) or cap < 1:
            raise ValueError("audit retention and capacity must be positive")
        self.engine = engine
        self.retention = retention
        self.cap = cap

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
            db.execute(text("""
                CREATE INDEX IF NOT EXISTS sp_security_audit_occurred
                ON sp_security_audit (occurred_at, id)
            """))

            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_audit_batches (
                    id TEXT PRIMARY KEY, recorded_at TEXT NOT NULL
                )
            """))

    def append(
        self, events: tuple[AuditEvent, ...], now: datetime, batch_id: str | None = None,
    ) -> None:
        with self.engine.begin() as db:
            if events and batch_id is not None:
                marker = db.execute(text("""
                    INSERT INTO sp_security_audit_batches VALUES (:id, :now)
                    ON CONFLICT(id) DO NOTHING
                """), {"id": batch_id, "now": now.isoformat()})
                if not marker.rowcount:
                    return
            db.execute(text("DELETE FROM sp_security_audit_batches WHERE recorded_at < :cutoff"), {
                "cutoff": (now - timedelta(days=1)).isoformat(),
            })
            if events:
                db.execute(text("""
                    INSERT INTO sp_security_audit
                    (occurred_at, kind, outcome, credential_id, principal_id, count)
                    VALUES (:occurred_at, :kind, :outcome, :credential_id, :principal_id, :count)
                """), [
                    {**event.model_dump(), "occurred_at": event.occurred_at.astimezone(UTC).isoformat()}
                    for event in events
                ])
            db.execute(text("DELETE FROM sp_security_audit WHERE occurred_at < :cutoff"), {
                "cutoff": (now - self.retention).astimezone(UTC).isoformat(),
            })
            db.execute(text("""
                DELETE FROM sp_security_audit WHERE id IN (
                    SELECT id FROM sp_security_audit
                    ORDER BY occurred_at DESC, id DESC LIMIT -1 OFFSET :cap
                )
            """), {"cap": self.cap})

    def generations(self) -> dict[str, AuditEvent]:
        with self.engine.connect() as db:
            events = db.execute(text("""
                SELECT occurred_at, kind, outcome, credential_id, principal_id, count
                FROM sp_security_audit WHERE kind IN ('credential_created', 'credential_rotated')
                    AND credential_id IS NOT NULL
                ORDER BY occurred_at, id
            """))
            return {row["credential_id"]: AuditEvent.model_validate(row) for row in events.mappings()}

    def recent(self, limit: int) -> list[AuditEvent]:
        return list(self.iter_recent(max(0, min(limit, 500))))

    def iter_recent(self, limit: int | None = None):
        with self.engine.connect() as db:
            events = db.execute(text("""
                SELECT occurred_at, kind, outcome, credential_id, principal_id, count
                FROM sp_security_audit ORDER BY occurred_at DESC, id DESC LIMIT :limit
            """), {"limit": limit if limit is not None else self.cap})
            yield from (AuditEvent.model_validate(row) for row in events.mappings())
