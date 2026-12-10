"""Optional versioned deployment configuration. Secret values stay in the environment."""

import hmac
import json
import os
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_EPOCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_ENV = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_PREFIX = re.compile(r"^/api/v1/[A-Za-z0-9/_.-]{0,80}$")
_MAX_BYTES = 65_536

CONTRACT_VERSION = 1


def _identifier(value: str) -> str:
    if _ID.fullmatch(value) is None:
        raise ValueError("identifier is not in the supported form")
    return value


class Participant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str
    base_path: str

    @field_validator("service")
    @classmethod
    def service_id(cls, value: str) -> str:
        return _identifier(value)

    @field_validator("base_path")
    @classmethod
    def prefix(cls, value: str) -> str:
        if _PREFIX.fullmatch(value) is None or value.endswith("/") or "//" in value:
            raise ValueError("base_path is not a supported API prefix")
        return value


class ConfiguredCredential(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    principal_id: str
    generation: int = Field(ge=1, le=1_000_000)
    epoch: str
    secret_env: str
    purpose: str = Field(min_length=1, max_length=80)
    method: str = Field(min_length=1, max_length=40)
    direction: str
    optional: bool = False

    @field_validator("id", "principal_id")
    @classmethod
    def identity(cls, value: str) -> str:
        return _identifier(value)

    @field_validator("epoch")
    @classmethod
    def generation_epoch(cls, value: str) -> str:
        if _EPOCH.fullmatch(value) is None:
            raise ValueError("epoch is not in the supported form")
        return value

    @field_validator("secret_env")
    @classmethod
    def environment_name(cls, value: str) -> str:
        if _ENV.fullmatch(value) is None:
            raise ValueError("secret_env must name an environment variable")
        return value

    @field_validator("direction")
    @classmethod
    def direction_name(cls, value: str) -> str:
        if value not in {"inbound", "outbound"}:
            raise ValueError("direction must be inbound or outbound")
        return value


class BootstrapPrincipal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username_env: str
    id: str

    @field_validator("username_env")
    @classmethod
    def environment_name(cls, value: str) -> str:
        if _ENV.fullmatch(value) is None:
            raise ValueError("username_env must name an environment variable")
        return value

    @field_validator("id")
    @classmethod
    def principal_id(cls, value: str) -> str:
        return _identifier(value)


class SecurityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int
    domain: str
    participants: list[Participant] = Field(min_length=1, max_length=16)
    credentials: list[ConfiguredCredential] = Field(default_factory=list, max_length=32)
    bootstrap_principals: list[BootstrapPrincipal] = Field(default_factory=list, max_length=8)

    @field_validator("domain")
    @classmethod
    def domain_id(cls, value: str) -> str:
        return _identifier(value)

    @model_validator(mode="after")
    def unique_names(self) -> "SecurityConfig":
        services = [row.service for row in self.participants]
        credential_ids = [row.id for row in self.credentials]
        secret_envs = [row.secret_env for row in self.credentials]
        username_envs = [row.username_env for row in self.bootstrap_principals]
        principal_ids = [row.id for row in self.bootstrap_principals]
        epochs = [row.epoch for row in self.credentials]
        groups = (services, credential_ids, secret_envs, username_envs, principal_ids, epochs)
        if any(len(set(group)) != len(group) for group in groups):
            raise ValueError("configuration identifiers must be unique")
        return self

    def participant(self, service_id: str) -> Participant | None:
        return next((row for row in self.participants if row.service == service_id), None)

    def match(self, principal_id: str, secret: str) -> ConfiguredCredential | None:
        found = []
        for row in self.credentials:
            if row.principal_id != principal_id:
                continue
            value = os.environ.get(row.secret_env, "")
            if value and hmac.compare_digest(value.encode(), secret.encode()):
                found.append(row)
        if len(found) != 1:
            return None
        return found[0]


@dataclass(frozen=True)
class LoadResult:
    status: str
    config: SecurityConfig | None = None
    detail: str = ""


def _apply_domain_override(config: SecurityConfig) -> SecurityConfig:
    """Use SP_SECURITY_DOMAIN when the process sets it. An empty or invalid value is rejected."""
    if "SP_SECURITY_DOMAIN" not in os.environ:
        return config
    value = os.environ["SP_SECURITY_DOMAIN"]
    if _ID.fullmatch(value) is None:
        raise ValueError("SP_SECURITY_DOMAIN is empty or not a valid domain")
    return config.model_copy(update={"domain": value})


def load_security_config(path: str | None = None) -> LoadResult:
    """Read SP_SECURITY_CONFIG. An empty path leaves the legacy identity path in place."""
    selected = os.getenv("SP_SECURITY_CONFIG", "") if path is None else path
    if not selected:
        return LoadResult("absent")
    try:
        with open(selected, "rb") as handle:
            raw = handle.read(_MAX_BYTES + 1)
    except OSError:
        return LoadResult("invalid", detail="configuration file is unreadable")
    if len(raw) > _MAX_BYTES:
        return LoadResult("invalid", detail="configuration file exceeds 65536 bytes")
    try:
        body = json.loads(raw)
    except ValueError:
        return LoadResult("invalid", detail="configuration file is not JSON")
    if not isinstance(body, dict) or type(body.get("schema_version")) is not int:
        return LoadResult("invalid", detail="schema_version is missing")
    if body["schema_version"] != 1:
        return LoadResult("unsupported", detail="schema_version is not supported")
    try:
        config = SecurityConfig.model_validate(body)
    except ValueError:
        return LoadResult("invalid", detail="configuration does not match schema version 1")
    try:
        config = _apply_domain_override(config)
    except ValueError as exc:
        return LoadResult("invalid", detail=str(exc))
    service_id = os.getenv("SP_SECURITY_SERVICE_ID", "")
    if config.participant(service_id) is None:
        return LoadResult("invalid", detail="SP_SECURITY_SERVICE_ID is not a listed participant")
    return LoadResult("ready", config)
