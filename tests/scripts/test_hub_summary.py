import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))

import pytest

spec = spec_from_file_location(
    "dbmap_hub_summary",
    Path(__file__).parents[2] / "scripts" / "hub_summary.py",
)
assert spec is not None and spec.loader is not None
hub_summary = module_from_spec(spec)
spec.loader.exec_module(hub_summary)


def test_summary_counts_nodes_and_simulated_vehicle_observations() -> None:
    result = hub_summary.summarize(
        {
            "nodes": [
                {
                    "device_id": "SIM-EAR-001",
                    "node_type": "ear",
                    "lifecycle_state": "active",
                    "availability": "OPERATIONAL",
                },
                {
                    "device_id": "OUT-001",
                    "node_type": "output",
                    "lifecycle_state": "deactivated",
                    "availability": "SERVICE",
                },
            ],
            "observations": [
                {
                    "node_id": "SIM-EAR-001",
                    "received_time_utc": "2026-10-05T15:00:00Z",
                    "classification": {
                        "hints": {"simulated_source_id": "SIM-VEHICLE-001"}
                    },
                },
                {
                    "node_id": "SIM-EAR-001",
                    "received_time_utc": "2026-10-05T15:00:15Z",
                    "classification": {
                        "hints": {"simulated_source_id": "SIM-VEHICLE-001"}
                    },
                },
                {
                    "node_id": "SIM-EAR-001",
                    "received_time_utc": "2026-10-05T15:00:30Z",
                    "classification": None,
                },
            ],
        }
    )

    assert result["node_count"] == 2
    assert result["nodes_by_type"] == {"ear": 1, "output": 1}
    assert result["nodes_by_lifecycle_state"] == {"active": 1, "deactivated": 1}
    assert result["observation_count"] == 3
    assert result["observations_by_node"] == {"SIM-EAR-001": 3}
    assert result["observations_by_simulated_source"] == {
        "SIM-VEHICLE-001": 2,
        "unlabelled": 1,
    }
    assert result["latest_received_time_utc"] == "2026-10-05T15:00:30Z"


def test_snapshot_diff_reports_node_state_and_new_observations() -> None:
    previous = {
        "nodes": [
            {
                "device_id": "SIM-EAR-001",
                "node_type": "ear",
                "lifecycle_state": "active",
                "availability": "SERVICE",
                "reported": {},
            }
        ],
        "observations": [{"observation_id": "observation-1", "node_id": "SIM-EAR-001"}],
    }
    current = {
        "nodes": [
            {
                "device_id": "SIM-EAR-001",
                "node_type": "ear",
                "lifecycle_state": "active",
                "availability": "OPERATIONAL",
                "reported": {},
            },
            {
                "device_id": "SIM-EAR-002",
                "node_type": "ear",
                "lifecycle_state": "active",
                "availability": "SERVICE",
                "reported": {},
            },
        ],
        "observations": [
            {"observation_id": "observation-1", "node_id": "SIM-EAR-001"},
            {
                "observation_id": "observation-2",
                "node_id": "SIM-EAR-001",
                "classification": {"hints": {"simulated_source_id": "SIM-VEHICLE-001"}},
            },
            {
                "observation_id": "observation-3",
                "node_id": "SIM-EAR-001",
                "classification": None,
            },
        ],
    }

    changes = hub_summary.snapshot_diff(previous, current)

    assert "Node state changed: SIM-EAR-001" in changes
    assert "New node: SIM-EAR-002 (ear)" in changes
    assert "New observations: 2 (SIM-EAR-001: +2)" in changes
    assert any(
        "observation-2" in change and "SIM-VEHICLE-001" in change for change in changes
    )
    assert any(
        "observation-3" in change and "source=" not in change for change in changes
    )


def test_unchanged_snapshot_has_no_diff() -> None:
    snapshot = {
        "nodes": [{"device_id": "SIM-EAR-001", "node_type": "ear", "reported": {}}],
        "observations": [{"observation_id": "observation-1", "node_id": "SIM-EAR-001"}],
    }

    assert hub_summary.snapshot_diff(snapshot, snapshot) == []


def test_target_after_the_command_explains_the_argument_order() -> None:
    completed = subprocess.run(
        [sys.executable, str(Path(__file__).parents[2] / "scripts" / "hub_summary.py"), "list", "--target", "local-01"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 2
    assert "Place --target before the command" in completed.stderr
    assert "--target local-01 list" in completed.stderr


@pytest.mark.parametrize("interval", [0, -1])
def test_watch_interval_must_be_positive(interval: float) -> None:
    with pytest.raises(ValueError):
        hub_summary.parse_watch_interval(interval)
