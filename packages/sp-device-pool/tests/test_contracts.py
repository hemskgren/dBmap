import pytest
from pydantic import ValidationError
from sensor_platform.device_pool import (
    DeviceIdPoolCreate,
    PoolRange,
    pool_range_overlaps,
    suffix_from_device_id,
)


def test_pool_defaults_initial_suffix_to_range_start() -> None:
    pool = DeviceIdPoolCreate(hub_id="local-a", start_suffix=1, end_suffix=999)

    assert pool.initial_suffix == 1


def test_pool_initial_suffix_must_be_inside_range() -> None:
    with pytest.raises(ValidationError, match="initial_suffix must be inside"):
        DeviceIdPoolCreate(
            hub_id="local-a", start_suffix=1, end_suffix=999, initial_suffix=1000,
        )


def test_pool_ranges_overlap_inclusively_across_hubs() -> None:
    first = PoolRange(pool_id="one", hub_id="local-a", start_suffix=1, end_suffix=999)
    adjacent = PoolRange(pool_id="two", hub_id="local-b", start_suffix=1000, end_suffix=1999)
    overlapping = PoolRange(pool_id="three", hub_id="local-b", start_suffix=999, end_suffix=1999)

    assert not pool_range_overlaps(first, adjacent)
    assert pool_range_overlaps(first, overlapping)


@pytest.mark.parametrize("device_id", ["EAR-001", "OUT-999", "SIM-EAR-1000", "future-node-type-0007"])
def test_suffix_is_shared_across_device_type_prefixes(device_id: str) -> None:
    assert suffix_from_device_id(device_id) == int(device_id.rsplit("-", 1)[1])


@pytest.mark.parametrize("device_id", ["EAR", "EAR-", "EAR-1a", ""])
def test_non_numeric_suffix_is_not_a_pool_id(device_id: str) -> None:
    assert suffix_from_device_id(device_id) is None
