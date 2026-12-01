"""Hub import path for the Sensor Platform interval helpers.

The implementation lives in ``sensor_platform.device_monitor.math``. This
module remains so existing Hub imports and the integration source bundle keep
a single implementation.
"""

from sensor_platform.device_monitor.math import (
    ObservationGap,
    attribute_hold,
    checkpoint_time,
    ensure_aware,
    plan_gap,
)

__all__ = [
    "ObservationGap",
    "attribute_hold",
    "checkpoint_time",
    "ensure_aware",
    "plan_gap",
]
