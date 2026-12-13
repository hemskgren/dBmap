#!/usr/bin/env python3
"""Wipe Hub device tables in the Compose volume. Does not touch Observations data."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from lib.hub_cli import (
    HubCliError,
    load_project_env,
    print_help_without_arguments,
    require_installation_role,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _selected_installation():
    """The installation named by this command, ignoring the process environment."""
    from lib.installation import (
        InstallationError,
        explicit_cli_target,
        resolve_installation,
    )

    try:
        return resolve_installation(
            REPO_ROOT,
            explicit=explicit_cli_target(sys.argv[1:]),
            interactive=False,
        )
    except InstallationError as exc:
        raise RuntimeError(str(exc)) from exc


def _selected_env_value(key: str) -> str:
    """Read one value from the selected installation file, ignoring the process environment."""
    from lib.installation import parse_env_file

    try:
        values = parse_env_file(_selected_installation().env_file)
    except FileNotFoundError:
        return ""
    return values.get(key, "").strip()


def _normalize_project_name(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_-]", "", value.strip().lower())
    if _PROJECT_NAME.fullmatch(normalized) is None:
        raise RuntimeError(f"Compose project name {value!r} is not usable")
    return normalized


def _compose_project_name() -> str:
    """Project selected for this installation, not by an inherited shell variable."""
    configured = _selected_env_value("COMPOSE_PROJECT_NAME")
    raw = configured or REPO_ROOT.name
    return _normalize_project_name(raw)


DEVICE_WIPE_TABLES = (
    "observations",
    "deployment_attempt_events",
    "deployment_attempts",
    "device_ownership",
    "device_observation_buckets",
    "device_observation_stats",
    "registration_requests",
    "device_monitor_samples",
    "device_monitor_events",
    "device_diag_events",
    "device_diag_state",
    "installation_metadata",
    "bootstrap_tokens",
    "node_credentials",
    "desired_state",
    "reported_state",
    "nodes",
)


def _compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    selected = _selected_installation()
    return subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            _compose_project_name(),
            "--project-directory",
            str(selected.compose_file.parent),
            "--env-file",
            str(selected.env_file),
            "--file",
            str(selected.compose_file),
            *args,
        ],
        cwd=REPO_ROOT,
        check=check,
        text=True,
        capture_output=True,
    )


def _hub_bootstrap_running() -> bool:
    result = _compose("ps", "-q", "hub", check=False)
    return bool(result.stdout.strip())


def _run_python_in_service(service: str, code: str, *, require_stopped: bool = False) -> str:
    running = _hub_bootstrap_running() if service == "hub" else bool(
        _compose("ps", "-q", service, check=False).stdout.strip()
    )
    if require_stopped and running:
        raise RuntimeError(
            "hub is still running; stop it before wipe-device-data"
        )
    selected = _selected_installation()
    project = [
        "docker",
        "compose",
        "--project-name",
        _compose_project_name(),
        "--project-directory",
        str(selected.compose_file.parent),
        "--env-file",
        str(selected.env_file),
        "--file",
        str(selected.compose_file),
    ]
    if running:
        command = [*project, "exec", "-T", service, "python", "-c", code]
    else:
        command = [
            *project,
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "python",
            service,
            "-c",
            code,
        ]
    result = subprocess.run(
        command,
        cwd=REPO_ROOT,
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(detail or f"docker compose failed ({result.returncode})")
    return (result.stdout or "").strip()


def _run_python_in_hub(code: str, *, require_stopped: bool = False) -> str:
    return _run_python_in_service("hub", code, require_stopped=require_stopped)

def wipe_device_data() -> dict[str, int]:
    tables_literal = ", ".join(f'"{name}"' for name in DEVICE_WIPE_TABLES)
    code = f"""
import json, os, sqlite3
p = "/data/bootstrap.db"
assert os.path.isfile(p), "Hub database not found"
tables = [{tables_literal}]
db = sqlite3.connect(p)
db.execute("PRAGMA foreign_keys=ON")
existing = {{row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}}
optional = {{"device_observation_buckets", "device_observation_stats"}}
tables = [table for table in tables if table not in optional or table in existing]
db.execute("BEGIN IMMEDIATE")
for table in tables:
    db.execute(f"DELETE FROM {{table}}")
db.commit()
counts = {{table: db.execute(f"SELECT COUNT(*) FROM {{table}}").fetchone()[0] for table in tables}}
db.close()
print(json.dumps(counts))
"""
    _compose("stop", "hub")
    try:
        counts = json.loads(_run_python_in_hub(code, require_stopped=True))
    finally:
        _compose("up", "-d", "hub")
    return counts



def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Delete Hub device rows in bootstrap.db. Observations reports are not affected.",
    )
    parser.add_argument(
        "--target",
        help="Installation name. Omit it when one installation is enabled.",
    )
    wipe = parser.add_subparsers(dest="command", required=True).add_parser(
        "wipe-device-data",
        help="Destructive: delete Hub device tables. Requires --yes. Does not delete Observations reports.",
    )
    wipe.add_argument("--yes", action="store_true", help="Required confirmation")
    return parser


def main() -> int:
    try:
        load_project_env()
    except HubCliError as exc:
        print(f"Hub configuration failed: {exc}", file=sys.stderr)
        return 1
    parser = build_parser()
    if print_help_without_arguments(parser):
        return 0
    args = parser.parse_args()
    require_installation_role(parser, "local", feature="Device data wipe")
    try:
        print(f"Compose project: {_compose_project_name()}")
        if not args.yes:
            parser.error("wipe-device-data requires --yes")
        counts = wipe_device_data()
        print("Device data wiped (row counts after delete):")
        for table, count in counts.items():
            print(f"  {table}: {count}")
        print("Observations reports were not deleted.")
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Hub device administration failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
