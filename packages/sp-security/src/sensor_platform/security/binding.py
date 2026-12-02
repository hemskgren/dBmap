"""Private per-service binding of a configured generation to the secret that process loaded."""

import hmac
import logging
import os
from datetime import UTC, datetime

from sqlalchemy import Engine, text

from .config import SecurityConfig

# Historical generations retained per credential, in addition to generations named
# by the current configuration. A pruned generation can only be initialized again.
# That initialization is not verification against the deleted binding.
BINDING_HISTORY = 20
logger = logging.getLogger(__name__)


class BindingStore:
    def __init__(self, engine: Engine):
        self.engine = engine
        self.created: set[tuple[str, int, str]] = set()
        self.established_at: dict[str, datetime] = {}
        self.warnings: list[str] = []

    def migrate(self) -> None:
        with self.engine.begin() as db:
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS sp_security_binding (
                    credential_id TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    epoch TEXT NOT NULL,
                    digest BLOB NOT NULL,
                    established_at TEXT NOT NULL,
                    PRIMARY KEY (credential_id, generation, epoch)
                )
            """))

    def evaluate(self, key: bytes, domain: str, credential, secret: str, active: set[tuple]) -> str:
        digest = hmac.digest(key, self._material(domain, credential, secret), "sha256")
        identity = (credential.id, credential.generation, credential.epoch)
        now = datetime.now(UTC)
        with self.engine.begin() as db:
            collision = db.execute(text("""
                SELECT 1 FROM sp_security_binding
                WHERE credential_id = :id
                  AND ((generation = :generation AND epoch != :epoch)
                    OR (epoch = :epoch AND generation != :generation))
                LIMIT 1
            """), {"id": identity[0], "generation": identity[1], "epoch": identity[2]}).first()
            if collision is not None:
                logger.warning(
                    "SP Security withheld generation %s epoch %s because that identity reuses a stored generation or epoch",
                    identity[1],
                    identity[2],
                )
                return "unavailable"
            row = db.execute(text("""
                SELECT digest, established_at FROM sp_security_binding
                WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
            """), {"id": identity[0], "generation": identity[1], "epoch": identity[2]}).first()
            if row is None:
                db.execute(text("""
                    INSERT INTO sp_security_binding
                    VALUES (:id, :generation, :epoch, :digest, :now)
                """), {
                    "id": identity[0], "generation": identity[1], "epoch": identity[2],
                    "digest": digest, "now": now.isoformat(),
                })
                self._prune(db, active)
                self.created.add(identity)
                self.established_at[credential.id] = now
                return "initialized"
            if hmac.compare_digest(row[0], digest):
                self.established_at[credential.id] = datetime.fromisoformat(row[1])
                return "initialized" if identity in self.created else "established"
            return "mismatch"

    def states_for(self, key: bytes, domain: str, config: SecurityConfig) -> dict[str, str]:
        """Bind configured credentials. Absent optional credentials are not bound."""
        self.created.clear()
        self.established_at = {}
        self.warnings = []
        values: dict[str, list] = {}
        for credential in config.credentials:
            secret = os.environ.get(credential.secret_env, "")
            if secret:
                values.setdefault(secret, []).append(credential)
        active = {
            (credential.id, credential.generation, credential.epoch)
            for credential in config.credentials
        }
        states = {}
        reported: set[frozenset[str]] = set()
        for credential in config.credentials:
            secret = os.environ.get(credential.secret_env, "")
            if not secret:
                if not credential.optional:
                    states[credential.id] = "unavailable"
                continue
            sharers = values.get(secret, [])
            if len(sharers) != 1:
                names = frozenset(item.secret_env for item in sharers)
                required = [item for item in sharers if not item.optional]
                if credential.optional and required:
                    if names not in reported:
                        others = ", ".join(sorted(item.secret_env for item in required))
                        self.warnings.append(
                            f"{credential.secret_env} is disabled because it matches {others}"
                        )
                        reported.add(names)
                    continue
                if required and len(required) == 1 and not credential.optional:
                    states[credential.id] = self.evaluate(key, domain, credential, secret, active)
                    continue
                states[credential.id] = "unavailable"
                if names not in reported:
                    self.warnings.append(
                        f"{', '.join(sorted(names))} resolve to the same secret"
                    )
                    reported.add(names)
                continue
            states[credential.id] = self.evaluate(key, domain, credential, secret, active)
        return states

    def _prune(self, db, active: set[tuple]) -> None:
        rows = list(db.execute(text("""
            SELECT credential_id, generation, epoch, established_at
            FROM sp_security_binding
            ORDER BY established_at DESC, credential_id, generation, epoch
        """)).mappings())
        kept: dict[str, int] = {}
        for row in rows:
            identity = (row["credential_id"], row["generation"], row["epoch"])
            if identity in active:
                continue
            used = kept.get(identity[0], 0)
            if used < BINDING_HISTORY:
                kept[identity[0]] = used + 1
                continue
            db.execute(text("""
                DELETE FROM sp_security_binding
                WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
            """), {"id": identity[0], "generation": identity[1], "epoch": identity[2]})

    @staticmethod
    def _material(domain: str, credential, secret: str) -> bytes:
        parts = (
            "sp-security/binding/v1", domain, credential.id,
            str(credential.generation), credential.epoch, secret,
        )
        return "\0".join(parts).encode()
