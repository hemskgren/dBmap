"""Installation field validation without a product database."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sensor_platform.device_management.installation import (
    InstallationMetadataBody,
    assign_installation,
)


def test_position_is_required_and_bounded() -> None:
    with pytest.raises(ValidationError):
        InstallationMetadataBody.model_validate({"latitude": 59.91})
    with pytest.raises(ValidationError):
        InstallationMetadataBody.model_validate({"latitude": 91, "longitude": 10})
    for bad in (
        {"latitude": float("nan"), "longitude": 0.0},
        {"latitude": float("inf"), "longitude": 0.0},
        {"latitude": 0.0, "longitude": float("-inf")},
    ):
        with pytest.raises(ValidationError):
            InstallationMetadataBody.model_validate(bad)
    edge = InstallationMetadataBody.model_validate(
        {"latitude": -90, "longitude": 180, "orientation_deg": 0}
    )
    assert edge.latitude == -90
    assert edge.longitude == 180


def test_assign_installation_writes_fields_and_stamps_the_update() -> None:
    record = SimpleNamespace()
    now = datetime(2026, 6, 1, tzinfo=UTC)
    values = InstallationMetadataBody.model_validate(
        {"latitude": 59.9123456, "longitude": 10.7654321, "height_m": 21}
    ).model_dump()
    assign_installation(record, values, now=now)
    assert record.latitude == 59.9123456
    assert record.longitude == 10.7654321
    assert record.height_m == 21
    assert record.mount_type is None
    assert record.updated_at == now
