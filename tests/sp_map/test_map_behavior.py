"""Run the neutral map harness against the stamped artifact."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).resolve().parent / "map_harness.mjs"


def test_stamped_map_behavior_outside_the_checkout(tmp_path) -> None:
    node = shutil.which("node")
    assert node, "Node is required for the SP Map harness"
    artifact = os.environ.get("SP_MAP_WEB_ARTIFACT")
    vendor = os.environ.get("SP_MAP_VENDOR_DIR")
    if not artifact or not vendor:
        destination = tmp_path / "artifact"
        subprocess.run(
            ["sh", str(ROOT / "packages" / "sp-map-web" / "build.sh"), str(destination)],
            check=True,
        )
        artifact = str(destination / "map.js")
        vendor = str(destination / "leaflet")
    clean = tmp_path / "consumer"
    clean.mkdir()
    shutil.copyfile(HARNESS, clean / "map_harness.mjs")
    completed = subprocess.run(
        [node, "map_harness.mjs", artifact, vendor],
        cwd=clean,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "sp-map harness passed" in completed.stdout
