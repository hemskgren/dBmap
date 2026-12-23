"""Canonical pool request and response types shared by Hub hosts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_DEVICE_ID_SUFFIX = 999_999


class DeviceIdPoolCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hub_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    start_suffix: int = Field(ge=1, le=MAX_DEVICE_ID_SUFFIX)
    end_suffix: int = Field(ge=1, le=MAX_DEVICE_ID_SUFFIX)
    initial_suffix: int | None = Field(default=None, ge=1, le=MAX_DEVICE_ID_SUFFIX)

    @model_validator(mode="after")
    def validate_pool_range(self) -> DeviceIdPoolCreate:
        if self.start_suffix > self.end_suffix:
            raise ValueError("start_suffix must be less than or equal to end_suffix")
        if self.initial_suffix is None:
            self.initial_suffix = self.start_suffix
        if not self.start_suffix <= self.initial_suffix <= self.end_suffix:
            raise ValueError("initial_suffix must be inside the pool range")
        return self


class DeviceIdPoolUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initial_suffix: int = Field(ge=1, le=MAX_DEVICE_ID_SUFFIX)


class DeviceIdPoolView(BaseModel):
    pool_id: str
    hub_id: str
    start_suffix: int
    end_suffix: int
    initial_suffix: int
    created_at: datetime
    updated_at: datetime


class PoolRange(BaseModel):
    pool_id: str
    hub_id: str
    start_suffix: int
    end_suffix: int


class DeviceIdPoolPagination(BaseModel):
    total_count: int
    page: int
    page_size: int
    total_pages: int
    order: Literal["newest", "oldest"]
    snapshot_id: int | None


class DeviceIdPoolPage(BaseModel):
    items: list[DeviceIdPoolView]
    pagination: DeviceIdPoolPagination


def pool_range_overlaps(left: PoolRange, right: PoolRange) -> bool:
    """Ranges are global across Local Hubs and inclusive at both ends."""
    return left.start_suffix <= right.end_suffix and right.start_suffix <= left.end_suffix


def suffix_from_device_id(device_id: str) -> int | None:
    """Return the numeric suffix across any device type/prefix."""
    _prefix, separator, suffix = device_id.rpartition("-")
    if not separator or not suffix.isascii() or not suffix.isdecimal():
        return None
    return int(suffix)
