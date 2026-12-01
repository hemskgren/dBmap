"""Product-independent administrative device lifecycle and installation."""

from sensor_platform.device_management.installation import (
    InstallationMetadataBody,
    assign_installation,
)
from sensor_platform.device_management.lifecycle import (
    LifecycleBrokerCompensationError,
    apply_administrative_lifecycle,
    reconcile_administrative_lifecycle,
)

__all__ = [
    "InstallationMetadataBody",
    "LifecycleBrokerCompensationError",
    "apply_administrative_lifecycle",
    "assign_installation",
    "reconcile_administrative_lifecycle",
]
