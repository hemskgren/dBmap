from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DBMAP_", extra="ignore")

    database_url: str = "sqlite:////data/observations.db"
    admin_token: str = ""
    viewer_token: str = ""
    opa_decision_url: str = "https://opa:8181/v1/data/dbmap/authz/allow"
    opa_ca_file: str = "/certs/ca.crt"
    opa_timeout_s: float = 2.0

    mqtt_enabled: bool = False
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 8883
    mqtt_ca_file: str = "/certs/ca.crt"
    mqtt_username: str = "observations"
    mqtt_password: str = ""

    # Lifecycle limits for temporary map objects.
    map_object_default_ttl_s: int = Field(default=3600, ge=1, le=7200)
    map_object_max_ttl_s: int = Field(default=7200, ge=1, le=7200)
    map_object_max_payload_bytes: int = Field(
        default=1_048_576, ge=1024, le=16_777_216
    )
    map_object_max_objects: int = Field(default=1000, ge=1, le=100_000)

    weather_enabled: bool = True
    weather_cell_km: float = Field(default=10.0, ge=5.0, le=100.0)
    weather_region_latitude: float = Field(default=59.337926, ge=-90.0, le=90.0)
    weather_region_longitude: float = Field(default=18.076283, ge=-180.0, le=180.0)
    weather_cache_ttl_s: float = Field(default=900.0, ge=60.0, le=86400.0)
    weather_live_max_age_hours: float = Field(default=6.0, ge=0.5, le=72.0)
    weather_timeout_s: float = Field(default=8.0, ge=1.0, le=60.0)
    weather_forecast_base_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_archive_base_url: str = "https://archive-api.open-meteo.com/v1/archive"

    @model_validator(mode="after")
    def default_ttl_within_max(self) -> "Settings":
        if self.map_object_default_ttl_s > self.map_object_max_ttl_s:
            raise ValueError(
                "map_object_default_ttl_s must be <= map_object_max_ttl_s"
            )
        return self


settings = Settings()
