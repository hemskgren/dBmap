"""Geographic installation fields shared by Sensor Platform devices.

Product-specific interpretation of a mount or environment stays with the product.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class InstallationMetadataBody(BaseModel):
    latitude: float = Field(
        ge=-90,
        le=90,
        allow_inf_nan=False,
        description="WGS84 latitude in decimal degrees",
    )
    longitude: float = Field(
        ge=-180,
        le=180,
        allow_inf_nan=False,
        description="WGS84 longitude in decimal degrees",
    )
    floor: int | None = None
    height_m: float | None = Field(default=None, ge=0)
    height_accuracy_m: float | None = Field(default=None, ge=0)
    mount_type: str | None = Field(default=None, max_length=64)
    environment: str | None = Field(default=None, max_length=64)
    orientation_deg: float | None = Field(
        default=None,
        ge=0,
        lt=360,
        description="Clockwise from geographic true north to the node reference axis",
    )


def assign_installation(record: Any, values: dict[str, Any], *, now: datetime) -> None:
    """Write a validated installation onto the host record and stamp the update."""
    for field, value in values.items():
        setattr(record, field, value)
    record.updated_at = now
