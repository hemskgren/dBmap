import os

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REGIONAL_", extra="ignore")

    local_api_ca_file: str = "/certs/ca.crt"
    local_api_timeout_s: float = Field(default=5.0, gt=0, le=30)
    hub_id: str = Field(default="regional", min_length=1, max_length=64)
    database_url: str = "sqlite:////data/regional.db"
    opa_decision_url: str = "https://opa:8181/v1/data/regional/authz/allow"
    opa_ca_file: str = "/certs/ca.crt"
    opa_timeout_s: float = Field(default=2.0, ge=0.1, le=30)
    session_ttl_s: int = Field(default=28800, ge=300, le=86400)
    sync_stale_after_s: int = Field(default=600, ge=30, le=86400)
    firmware_catalog_dir: str = "/data/firmware"

    bootstrap_admin_username: str = ""
    bootstrap_admin_password: str = ""
    bootstrap_admin_display_name: str = "Community Admin"
    bootstrap_member_1_username: str = ""
    bootstrap_member_1_password: str = ""
    bootstrap_member_1_display_name: str = "Community Member 1"
    bootstrap_member_2_username: str = ""
    bootstrap_member_2_password: str = ""
    bootstrap_member_2_display_name: str = "Community Member 2"
    admin_token: str = ""
    viewer_token: str = ""

    @model_validator(mode="after")
    def read_shared_api_tokens(self) -> "Settings":
        """CLI bearer tokens use the Local names and are not bootstrap passwords."""
        if "DBMAP_ADMIN_TOKEN" in os.environ:
            self.admin_token = os.environ["DBMAP_ADMIN_TOKEN"]
        if "DBMAP_VIEWER_TOKEN" in os.environ:
            self.viewer_token = os.environ["DBMAP_VIEWER_TOKEN"]
        return self


settings = Settings()
