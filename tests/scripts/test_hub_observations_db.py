import sys
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))

spec = spec_from_file_location(
    "dbmap_hub_observations_db",
    Path(__file__).parents[2] / "scripts" / "hub_observations_db.py",
)
assert spec is not None and spec.loader is not None
hub_observations_db = module_from_spec(spec)
spec.loader.exec_module(hub_observations_db)


def test_prune_defaults_to_four_hours() -> None:
    parser = hub_observations_db.build_parser()
    args = parser.parse_args(["prune"])
    assert args.older_than_hours == 4.0


def test_compose_project_comes_from_this_checkout(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(hub_observations_db, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other-deployment")
    (tmp_path / ".env").write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_ADMIN_TOKEN=secret\n",
        encoding="utf-8",
    )
    assert hub_observations_db._compose_project_name() == "dbmap-local-02"
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        class Result:
            stdout = ""
            returncode = 0
        return Result()

    monkeypatch.setattr(hub_observations_db.subprocess, "run", fake_run)
    hub_observations_db._compose("ps", "-q", "hub", check=False)
    assert captured["command"][:5] == [
        "docker",
        "compose",
        "--project-name",
        "dbmap-local-02",
        "--project-directory",
    ]
    assert "other-deployment" not in captured["command"]
    assert "secret" not in captured["command"]


def test_compose_project_defaults_to_checkout_directory(monkeypatch, tmp_path) -> None:
    checkout = tmp_path / "dBmap"
    checkout.mkdir()
    monkeypatch.setattr(hub_observations_db, "REPO_ROOT", checkout)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "dbmap-local-02")
    assert hub_observations_db._compose_project_name() == "dbmap"


def test_wipe_requires_yes() -> None:
    parser = hub_observations_db.build_parser()
    args = parser.parse_args(["wipe-device-data"])
    assert args.yes is False


def test_prune_rejects_negative_hours(monkeypatch) -> None:
    monkeypatch.setattr(
        hub_observations_db,
        "_run_python_in_hub",
        lambda *args, **kwargs: pytest.fail("must not touch docker"),
    )
    with pytest.raises(ValueError, match="at least zero"):
        hub_observations_db.prune_observations(older_than_hours=-1)


def test_prune_zero_hours_clears_all(monkeypatch) -> None:
    monkeypatch.setattr(
        hub_observations_db,
        "clear_all_observations",
        lambda: {"deleted": 12, "remaining": 0},
    )
    result = hub_observations_db.prune_observations(older_than_hours=0)
    assert result == {
        "deleted": 12,
        "remaining": 0,
        "older_than_hours": 0.0,
        "cutoff_utc": "all",
    }


def test_parse_stored_utc_accepts_sqlalchemy_space_format() -> None:
    parsed = hub_observations_db.parse_stored_utc("2026-11-01 18:30:00.123456")
    assert parsed == datetime(2026, 11, 1, 18, 30, 0, 123456, tzinfo=UTC)


def test_prune_does_not_delete_fresh_rows_with_space_separated_timestamps() -> None:
    now = datetime(2026, 11, 1, 18, 32, tzinfo=UTC)
    cutoff = now - timedelta(hours=1)
    rows = [
        ("fresh", now.strftime("%Y-%m-%d %H:%M:%S.%f")),
        ("old", (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S.%f")),
        ("iso-fresh", now.isoformat()),
    ]
    # Lexicographic SQL would incorrectly mark "fresh" as older than an ISO cutoff.
    assert rows[0][1] < cutoff.isoformat()

    doomed = hub_observations_db.prune_observation_ids(rows, cutoff=cutoff)
    assert doomed == ["old"]


def test_clear_can_target_one_device_observation(monkeypatch) -> None:
    calls = []

    def run(service, code):
        calls.append((service, code))
        return '{"deleted": 2, "remaining": 0}'

    monkeypatch.setattr(hub_observations_db, "_run_python_in_service", run)
    assert hub_observations_db.clear_all_observations(node_id="sim-ear", observation_id="fixture") == {
        "deleted": 2, "remaining": 0,
    }
    assert calls[0][0] == "observations"
    assert "node_id = 'SIM-EAR'" in calls[0][1]
    assert "Observation.observation_id == observation_id" in calls[0][1]
    with pytest.raises(ValueError, match="provide both"):
        hub_observations_db.clear_all_observations(node_id="sim-ear")
    with pytest.raises(ValueError, match="provide both"):
        hub_observations_db.clear_all_observations(observation_id="fixture")
    assert len(calls) == 1
