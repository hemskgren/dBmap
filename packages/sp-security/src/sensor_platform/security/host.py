"""Bind shared security capabilities to a host's storage and authorization."""

import hashlib
import hmac
import os
from contextlib import contextmanager
from secrets import token_bytes
from uuid import UUID

from sqlalchemy import text

from .api import security_router
from .audit import AuditStore
from .domain import DomainCollector
from .instrumentation import TrackUsage
from .source import canonical_address
from .usage import UsageCollector, UsageStore


class SecurityHost:
    def __init__(self, engine):
        self.engine = engine
        self.audit = AuditStore(engine)
        store = UsageStore(engine)
        if engine.url.get_backend_name() == "sqlite" and engine.url.database not in (None, ":memory:", ""):
            self.collector = DomainCollector(store, audit=self.audit)
        else:
            self.collector = UsageCollector(store, audit=self.audit)
        self._key = None

    @contextmanager
    def run(self):
        self.collector.store.migrate()
        self.audit.migrate()
        with self.engine.begin() as db:
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_key (
                    id INTEGER PRIMARY KEY CHECK (id = 1), value BLOB NOT NULL
                )
            """))
            db.execute(text("""
                INSERT INTO sp_security_key VALUES (1, :value) ON CONFLICT(id) DO NOTHING
            """), {"value": token_bytes(32)})
            self._key = db.scalar(text("SELECT value FROM sp_security_key WHERE id = 1"))
        if isinstance(self.collector, DomainCollector):
            self.collector.relay_key = hmac.digest(self._key, b"sp-security/relay", "sha256")
        self.collector.start()
        try:
            yield
        finally:
            self.collector.stop()

    def handle(self, source: str, reference: str) -> str | None:
        if self._key is None:
            return None
        # Only the opaque inventory UUID leaves this boundary. Verifiers do
        # not compare submitted credentials with inventory identifiers.
        generation = hashlib.sha256(reference.encode()).digest()
        message = b"sp-security/inventory\0" + source.encode() + b"\0" + generation
        return str(UUID(bytes=hmac.digest(self._key, message, "sha256")[:16], version=4))

    def mount(self, app, inventory, authorize):
        peers = frozenset(
            canonical_address(value.strip())
            for value in os.getenv("SP_SECURITY_TRUSTED_PROXY_IPS", "").split(",")
            if canonical_address(value.strip()) is not None
        )
        app.add_middleware(TrackUsage, collector=self.collector, trusted_peers=peers)
        app.include_router(security_router(inventory, authorize, self.collector, self.audit))
