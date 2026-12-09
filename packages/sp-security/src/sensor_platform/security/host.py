"""Bind shared security capabilities to a host's storage and authorization."""

import hashlib
import hmac
import logging
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from secrets import token_bytes
from uuid import UUID

from sqlalchemy import text

from .api import security_router
from .audit import AuditStore
from .binding import BindingStore
from .config import CONTRACT_VERSION, load_security_config
from .contracts import Credential
from .domain import DomainCollector
from .instrumentation import TrackUsage, authorize_current
from .revision import build_fields
from .source import canonical_address
from .usage import PolicyGap, UsageCollector, UsageStore, Use, source_summary

logger = logging.getLogger(__name__)


class SecurityHost:
    def __init__(self, engine, application_revision: str | None = None):
        self.engine = engine
        self.application_revision = application_revision
        self.audit = AuditStore(engine)
        store = UsageStore(engine)
        if engine.url.get_backend_name() == "sqlite" and engine.url.database not in (None, ":memory:", ""):
            self.collector = DomainCollector(store, audit=self.audit)
        else:
            self.collector = UsageCollector(store, audit=self.audit)
        self.bindings = BindingStore(engine)
        self.loaded = load_security_config()
        self.binding_states: dict[str, str] = {}
        self.binding_established: dict[str, datetime] = {}
        self.configuration_warnings: list[str] = []
        self._key = None

    @contextmanager
    def run(self):
        self.refresh()
        self.collector.store.migrate()
        self.audit.migrate()
        self.bindings.migrate()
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
        if self.loaded.status == "ready" and self.loaded.config is not None and self._key is not None:
            self.binding_states = self.bindings.states_for(
                self._key, self.loaded.config.domain, self.loaded.config,
            )
            self.binding_established = {
                credential_id: moment for credential_id, moment in self.bindings.established_at.items()
            }
            self.configuration_warnings = list(self.bindings.warnings)
            for warning in self.configuration_warnings:
                logger.warning("SP Security %s", warning)
        else:
            self.binding_states = {}
            self.binding_established = {}
            self.configuration_warnings = []
        if isinstance(self.collector, DomainCollector):
            self.collector.relay_key = hmac.digest(self._key, b"sp-security/relay", "sha256")
        self.collector.start()
        try:
            yield
        finally:
            self.collector.stop()

    def refresh(self) -> None:
        self.loaded = load_security_config()

    def configured_credentials(self):
        if self.loaded.status != "ready" or self.loaded.config is None:
            return None
        return self.loaded.config.credentials

    def _secret(self, row) -> str:
        return os.environ.get(row.secret_env, "")

    def optional_disabled(self, row) -> bool:
        """An optional credential is disabled when its secret matches another credential."""
        secret = self._secret(row)
        if not row.optional or not secret or self.loaded.config is None:
            return False
        for other in self.loaded.config.credentials:
            if other.id == row.id:
                continue
            other_secret = self._secret(other)
            if other_secret and hmac.compare_digest(other_secret.encode(), secret.encode()):
                return True
        return False

    def configured_view(self, row, *, connected: bool = True) -> Credential:
        """Present one configured credential without its secret."""
        secret = self._secret(row)
        if row.optional and not secret:
            return Credential(
                id=row.id, principal_id=row.principal_id, purpose=row.purpose,
                method=row.method, direction=row.direction, status="absent",
                generation=row.generation, epoch=row.epoch, tracking="unavailable",
                correlation="unverified",
            )
        if self.optional_disabled(row):
            return Credential(
                id=row.id, principal_id=row.principal_id, purpose=row.purpose,
                method=row.method, direction=row.direction, status="disabled",
                generation=row.generation, epoch=row.epoch, binding_state="unavailable",
                tracking="unavailable", correlation="unverified",
            )
        state = self.binding_states.get(row.id, "unavailable")
        attributable = state in {"established", "initialized"}
        return Credential(
            id=row.id, principal_id=row.principal_id, purpose=row.purpose,
            method=row.method, direction=row.direction,
            status="active" if not row.optional else "configured",
            generation=row.generation, epoch=row.epoch, binding_state=state,
            established_at=self.binding_established.get(row.id) if attributable else None,
            correlation="unverified",
            tracking="available" if connected and attributable else "unavailable",
        )

    def resolve(self, principal_id: str, secret: str):
        """Return (credential or None, handled). Handled withholds the legacy MAC id."""
        if self.loaded.status != "ready" or self.loaded.config is None or not secret:
            return None, False
        matched = []
        for row in self.loaded.config.credentials:
            if row.principal_id != principal_id:
                continue
            value = os.environ.get(row.secret_env, "")
            if value and hmac.compare_digest(value.encode(), secret.encode()):
                matched.append(row)
        if not matched:
            return None, False
        if len(matched) != 1:
            return None, True
        return matched[0], True

    def attribute_reference(self, principal_id: str, secret: str) -> bool:
        """Attach request usage only when this service's binding matches."""
        credential, handled = self.resolve(principal_id, secret)
        if not handled or credential is None:
            return handled
        if self.binding_states.get(credential.id) in {"established", "initialized"}:
            authorize_current(credential.id, credential.generation, credential.epoch)
        return True

    def submit_use(self, principal_id: str, secret: str, address: str | None = None) -> bool:
        """Record use outside a request when configuration names this secret."""
        credential, handled = self.resolve(principal_id, secret)
        if not handled or credential is None:
            return handled
        if self.binding_states.get(credential.id) in {"established", "initialized"}:
            self.collector.submit(Use(
                credential.id, address, credential.generation, credential.epoch, datetime.now(UTC),
            ))
        return True

    def note_policy_unavailable(self) -> None:
        from .instrumentation import _active
        attribution = _active.get()
        principal = attribution.principal_id if attribution is not None else None
        credential = attribution.credential_id if attribution is not None else None
        self.collector.submit(PolicyGap(datetime.now(UTC), principal, credential))

    def bootstrap_principal_ids(self) -> dict[str, str]:
        self.refresh()
        if self.loaded.status != "ready" or self.loaded.config is None:
            return {}
        mapped = {}
        for row in self.loaded.config.bootstrap_principals:
            username = os.environ.get(row.username_env, "")
            if username:
                mapped[username] = row.id
        return mapped

    def public_identity(self) -> dict:
        config = self.loaded.config if self.loaded.status == "ready" else None
        service_id = os.getenv("SP_SECURITY_SERVICE_ID", "") if config is not None else ""
        participant = config.participant(service_id) if config is not None else None
        detail = self.loaded.detail or None
        if self.configuration_warnings:
            warning = " ".join(self.configuration_warnings)
            detail = f"{detail} {warning}".strip() if detail else warning
        return {
            "contract_version": CONTRACT_VERSION,
            "configuration_status": "legacy" if self.loaded.status == "absent" else self.loaded.status,
            "configuration_detail": detail,
            "domain": config.domain if config is not None else None,
            "service_id": participant.service if participant is not None else None,
            "participants": [
                {"service": row.service, "base_path": row.base_path}
                for row in (config.participants if config is not None else ())
            ],
            "correlation": "unverified",
            **build_fields(self.application_revision),
        }

    def telemetry_rows(self):
        identity = self.public_identity()
        service_id = identity["service_id"]
        for row in self.collector.store.iter_recorded():
            state = "unavailable"
            if row["identity"] == "configured" and row["generation"] is not None and row["epoch"] is not None:
                state = self.binding_states.get(row["credential_id"], "unavailable")
                usage = self.collector.store.get_generation(
                    row["credential_id"], row["generation"], row["epoch"],
                )
            else:
                usage = self.collector.store.get(row["credential_id"])
            yield {
                "service_id": service_id,
                "credential_id": row["credential_id"],
                "generation": row["generation"],
                "epoch": row["epoch"],
                "last_success": row["last_success"],
                "binding_state": state,
                "correlation": "unverified",
                "identity": row["identity"],
                **source_summary(usage),
            }

    def api_prefix(self) -> str:
        if self.loaded.status != "ready" or self.loaded.config is None:
            return "/api/v1/security"
        participant = self.loaded.config.participant(os.getenv("SP_SECURITY_SERVICE_ID", ""))
        if participant is None:
            return "/api/v1/security"
        return participant.base_path

    def handle(self, source: str, reference: str) -> str | None:
        if self._key is None:
            return None
        # Only the opaque inventory UUID leaves this boundary. Verifiers do
        # not compare submitted credentials with inventory identifiers.
        generation = hashlib.sha256(reference.encode()).digest()
        message = b"sp-security/inventory\0" + source.encode() + b"\0" + generation
        return str(UUID(bytes=hmac.digest(self._key, message, "sha256")[:16], version=4))

    def mount(self, app, inventory, authorize, broker=None):
        self.refresh()
        self.collector.service_id = self.public_identity().get("service_id")
        peers = frozenset(
            canonical_address(value.strip())
            for value in os.getenv("SP_SECURITY_TRUSTED_PROXY_IPS", "").split(",")
            if canonical_address(value.strip()) is not None
        )
        app.add_middleware(TrackUsage, collector=self.collector, trusted_peers=peers)
        app.include_router(security_router(
            inventory, authorize, self.collector, self.audit,
            identity=self.public_identity, telemetry=self.telemetry_rows, prefix=self.api_prefix(),
            broker=broker,
        ))
