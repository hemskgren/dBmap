from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _normalize_hostname(value: str) -> str:
    return value.strip().rstrip(".").lower()


def _in_local_namespace(value: str) -> bool:
    name = _normalize_hostname(value)
    return name == "local" or name.endswith(".local")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DBMAP_", extra="ignore")

    database_url: str = "sqlite:////data/operations.db"
    admin_token: str = ""
    viewer_token: str = ""
    docker_socket: str = "/var/run/docker.sock"
    compose_project: str = ""
    mosquitto_log_path: str = "/mosquitto/log/mosquitto.log"

    hub_id: str = ""
    opa_decision_url: str = "https://opa:8181/v1/data/dbmap/authz/allow"
    opa_ca_file: str = "/certs/ca.crt"
    opa_timeout_s: float = 2.0

    hub_api_host: str = "hub"
    hub_api_port: int = 8443
    public_base_path: str = ""
    nginx_probe_host: str = "nginx"
    nginx_probe_port: int = 8443
    web_probe_host: str = "web"
    web_probe_port: int = 443
    observations_probe_enabled: bool = False
    observations_probe_host: str = "observations"
    observations_probe_port: int = 8443
    observations_probe_name: str = "observations"
    opa_host: str = "opa"
    opa_port: int = 8181
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 8883
    mqtt_ca_file: str = "/certs/ca.crt"
    mqtt_username: str = "hub-bootstrap"
    mqtt_password: str = ""

    public_api_url: str = ""
    public_mqtt_host: str = ""
    public_mqtt_port: int = 8883
    public_mqtt_use_tls: bool = True

    core_monitor_enabled: bool = True
    core_monitor_interval_s: float = Field(default=60.0, ge=5.0, le=3600.0)
    gap_threshold_s: float = Field(default=120.0, ge=5.0)
    retention_days: int = Field(default=30, ge=30, le=90)
    public_api_monitor_enabled: bool = False
    public_mqtt_monitor_enabled: bool = False
    public_monitor_interval_s: float = Field(default=60.0, ge=5.0, le=3600.0)
    probe_timeout_s: float = Field(default=2.0, ge=0.5, le=30.0)

    @field_validator("public_mqtt_host")
    @classmethod
    def validate_public_mqtt_host(cls, value: str) -> str:
        value = value.strip().rstrip(".")
        if value and _in_local_namespace(value):
            raise ValueError("public_mqtt_host must not use the .local namespace")
        return value

    @field_validator("public_api_url")
    @classmethod
    def validate_public_api_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value:
            return value
        parsed = urlsplit(value)
        hostname = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or not hostname
            or parsed.query
            or parsed.fragment
            or _in_local_namespace(hostname)
        ):
            raise ValueError("public_api_url must be an HTTPS base URL")
        return value


settings = Settings()
