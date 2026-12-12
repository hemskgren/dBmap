import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))


def _load(name: str, filename: str):
    spec = spec_from_file_location(name, Path(__file__).parents[2] / "scripts" / filename)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


observations_admin = _load("dbmap_observations_admin", "observations_admin.py")
hub_device_admin = _load("dbmap_hub_device_admin", "hub_device_admin.py")


def test_observation_prune_defaults_to_four_hours() -> None:
    parser = observations_admin.build_parser()
    args = parser.parse_args(["observations", "prune"])
    assert args.older_than_hours == 4.0


def test_clear_requires_both_selectors() -> None:
    with pytest.raises(ValueError, match="both"):
        observations_admin.observation_query("sim-ear", None, None)
    with pytest.raises(ValueError, match="both"):
        observations_admin.observation_query(None, "fixture", None)
    path = observations_admin.observation_query("sim-ear", "fixture", None)
    assert "node_id=sim-ear" in path
    assert "observation_id=fixture" in path


def test_prune_rejects_negative_hours() -> None:
    with pytest.raises(ValueError, match="at least zero"):
        observations_admin.observation_query(None, None, -1)


def test_event_delete_requires_an_id() -> None:
    parser = observations_admin.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["events", "delete"])


def test_wipe_requires_yes() -> None:
    parser = hub_device_admin.build_parser()
    args = parser.parse_args(["wipe-device-data"])
    assert args.yes is False


def test_compose_project_comes_from_this_checkout(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(hub_device_admin, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other-deployment")
    (tmp_path / ".env").write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_ADMIN_TOKEN=secret\n",
        encoding="utf-8",
    )
    assert hub_device_admin._compose_project_name() == "dbmap-local-02"
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command

        class Result:
            stdout = ""
            returncode = 0

        return Result()

    monkeypatch.setattr(hub_device_admin.subprocess, "run", fake_run)
    hub_device_admin._compose("ps", "-q", "hub", check=False)
    assert captured["command"][:5] == [
        "docker", "compose", "--project-name", "dbmap-local-02", "--project-directory",
    ]
    assert "secret" not in captured["command"]
