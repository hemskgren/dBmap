import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_device_statistics_adapter_loads_admission_independently() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the browser adapter test")
    subprocess.run(
        [
            node,
            str(ROOT / "tests/web/device_observation_statistics.mjs"),
            str(ROOT / "packages/sp-device-monitor/web/counter-stats.js"),
            str(ROOT / "packages/sp-observation-web/src/admission.js"),
            str(ROOT / "web/device-observation-statistics.js"),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
