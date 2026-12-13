import re
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.public_endpoint import in_local_namespace, normalize_hostname, url_hostname


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DBMAP_", extra="ignore")

    database_url: str = "sqlite:////data/bootstrap.db"
    firmware_catalog_dir: str = "/firmware-catalog"
    admin_token: str = ""
    viewer_token: str = ""
    regional_token: str = ""
    regional_hub_url: str = ""
    regional_hub_token: str = ""

    def regional_inbound_configured(self) -> bool:
        return bool(self.regional_token and self.regional_token not in (self.admin_token, self.viewer_token))

    def regional_integration_status(self) -> dict:
        try:
            url = urlsplit(self.regional_hub_url)
            safe_url = (
                url.scheme == "https" and url.hostname and "@" not in url.netloc
                and not url.query and not url.fragment
            )
        except ValueError:
            safe_url = False
        return {
            "configured": bool(self.regional_hub_url or self.regional_token or self.regional_hub_id),
            "url": self.regional_hub_url if safe_url else None,
            "outbound_configured": bool(safe_url and self.regional_hub_token and self.regional_hub_id),
            "inbound_configured": self.regional_inbound_configured(),
        }

    opa_decision_url: str = "https://opa:8181/v1/data/dbmap/authz/allow"
    opa_ca_file: str = "/certs/ca.crt"
    opa_timeout_s: float = 2.0
    public_base_path: str = ""
    https_port: int = 8443

    # Device connectivity / Hub-observed availability (D0). Tunable via .env.
    device_online_window_s: float = Field(default=90.0, ge=30.0, le=600.0)
    device_monitor_enabled: bool = True
    device_monitor_interval_s: float = Field(default=30.0, ge=5.0, le=3600.0)
    device_monitor_gap_threshold_s: float = Field(default=120.0, ge=5.0)
    device_monitor_retention_days: int = Field(default=90, ge=30, le=90)
    device_monitor_max_samples_per_device: int = Field(default=500, ge=50, le=5000)
    device_monitor_max_events_per_device: int = Field(default=500, ge=50, le=5000)

    # Device-reported diagnostics ingest (D2). Hard ceiling of 30 events/device.
    device_diag_enabled: bool = True
    device_diag_max_events_per_device: int = Field(default=30, ge=5, le=30)
    device_diag_rssi_degraded_dbm: int = Field(default=-80, ge=-100, le=-30)
    device_diag_aggregate_window_s: float = Field(default=3600.0, ge=60.0, le=86400.0)

    mqtt_host: str = "mosquitto"
    mqtt_port: int = 8883
    mqtt_ca_file: str = "/certs/ca.crt"
    mqtt_username: str = "hub-bootstrap"
    mqtt_password: str = ""
    observations_mqtt_password: str = ""
    mqtt_admin_username: str = "admin"
    mqtt_admin_password: str = ""
    mqtt_enabled: bool = True

    public_mqtt_host: str = ""
    public_mqtt_port: int = 8883
    public_mqtt_use_tls: bool = True
    local_mqtt_host: str = ""
    local_mqtt_port: int = 8883
    public_api_host: str = ""
    public_api_url: str = ""

    def local_hub_url(self) -> str:
        """Configured Local Hub HTTPS base for device call-home (not the browser origin)."""
        base = self.public_base_path.strip().rstrip("/")
        return f"https://{self.local_mqtt_host}:{self.https_port}{base}"

    @field_validator("public_mqtt_host")
    @classmethod
    def validate_public_mqtt_host(cls, value: str) -> str:
        value = value.strip().rstrip(".")
        if value and in_local_namespace(value):
            raise ValueError("public_mqtt_host must not use the .local namespace")
        return value

    @field_validator("public_api_host")
    @classmethod
    def validate_public_api_host(cls, value: str) -> str:
        value = value.strip().rstrip(".")
        if value and in_local_namespace(value):
            raise ValueError("public_api_host must not use the .local namespace")
        return value

    @field_validator("public_api_url")
    @classmethod
    def validate_public_api_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value:
            return value
        parsed = urlsplit(value)
        hostname = url_hostname(value)
        if (
            parsed.scheme != "https"
            or not hostname
            or parsed.query
            or parsed.fragment
            or in_local_namespace(hostname)
        ):
            raise ValueError(
                "public_api_url must be an HTTPS base URL without query or fragment"
            )
        return value

    @model_validator(mode="after")
    def public_api_host_matches_url(self):
        if (
            self.public_api_url
            and self.public_api_host
            and normalize_hostname(url_hostname(self.public_api_url))
            != normalize_hostname(self.public_api_host)
        ):
            raise ValueError("public_api_host must match the public API URL hostname")
        return self

    hub_id: str = ""

    @field_validator("hub_id")
    @classmethod
    def validate_hub_id(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value):
            raise ValueError("hub_id must be an explicit installation identity")
        return value
    regional_hub_id: str = Field(default="", max_length=64)
    group_creation_limit_per_user: int = Field(default=1, ge=0, le=100)


settings = Settings()
