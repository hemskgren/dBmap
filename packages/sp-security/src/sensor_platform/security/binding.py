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
        now = datetime.now(UTC).isoformat()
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
                SELECT digest FROM sp_security_binding
                WHERE credential_id = :id AND generation = :generation AND epoch = :epoch
            """), {"id": identity[0], "generation": identity[1], "epoch": identity[2]}).scalar()
            if row is None:
                db.execute(text("""
                    INSERT INTO sp_security_binding
                    VALUES (:id, :generation, :epoch, :digest, :now)
                """), {
                    "id": identity[0], "generation": identity[1], "epoch": identity[2],
                    "digest": digest, "now": now,
                })
                self._prune(db, active)
                self.created.add(identity)
                return "initialized"
            if hmac.compare_digest(row, digest):
                return "initialized" if identity in self.created else "established"
            return "mismatch"

    def states_for(self, key: bytes, domain: str, config: SecurityConfig) -> dict[str, str]:
        """Bind every configured credential. Identical secrets are left unavailable."""
        self.created.clear()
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
        for credential in config.credentials:
            secret = os.environ.get(credential.secret_env, "")
            if not secret or len(values.get(secret, [])) != 1:
                states[credential.id] = "unavailable"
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
