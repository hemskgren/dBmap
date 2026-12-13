"""Read-only Fail2ban status snapshot.

A root timer writes ``/run/dbmap/fail2ban-status.json``. Unprivileged
``status`` reads that file. The Fail2ban control socket stays root-only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import fail2ban_host, installation
else:
    import fail2ban_host
    import installation

INTERVAL_SECONDS = 60
FRESHNESS_SECONDS = 120
SNAPSHOT_PATH = Path("/run/dbmap/fail2ban-status.json")
INSTALL_LIB = Path("/usr/local/lib/dbmap")
COLLECTOR_NAME = "fail2ban_status.py"
PROVIDER = "fail2ban"
_COUNT = re.compile(r"^(Currently failed|Total failed|Currently banned|Total banned):\s*(\d+)\s*$")
_BANNED = re.compile(r"^Banned IP list:\s*(.*)$")
Command = Callable[[Sequence[str]], tuple[int, str, str]]


@dataclass(frozen=True)
class StatusView:
    state: str
    exit_code: int
    stale: bool
    available: bool
    age_seconds: int | None
    error: str | None
    snapshot: dict | None


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def run_command(command: Sequence[str]) -> tuple[int, str, str]:
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    return completed.returncode, completed.stdout, completed.stderr


def parse_jail_status(text: str) -> dict[str, object]:
    counts: dict[str, int] = {}
    banned = ""
    for raw in text.splitlines():
        line = raw.strip().lstrip("|-` ")
        match = _COUNT.match(line)
        if match:
            counts[match.group(1)] = int(match.group(2))
            continue
        addresses = _BANNED.match(line)
        if addresses:
            banned = addresses.group(1).strip()
    required = ("Currently failed", "Total failed", "Currently banned", "Total banned")
    missing = [name for name in required if name not in counts]
    if missing:
        raise ValueError("jail status is missing " + ", ".join(missing))
    return {
        "currently_failed": counts["Currently failed"],
        "total_failed": counts["Total failed"],
        "currently_banned": counts["Currently banned"],
        "total_banned": counts["Total banned"],
        "banned_ips": [item for item in banned.split() if item],
    }


def _service_state(command: Command) -> dict[str, object]:
    try:
        _code, stdout, _stderr = command(["/usr/bin/systemctl", "is-active", "fail2ban"])
    except OSError as exc:
        return {"state": "unknown", "active": False, "error": str(exc)}
    state = stdout.strip() or "unknown"
    return {"state": state, "active": state == "active"}


def _socket_probe(command: Command) -> tuple[bool, str | None]:
    try:
        code, stdout, stderr = command(["fail2ban-client", "ping"])
    except OSError as exc:
        return False, str(exc)
    if code == 0 and "pong" in stdout.lower():
        return True, None
    detail = (stderr or stdout).strip() or f"fail2ban-client ping exited {code}"
    return False, detail


def _jail_names(watches: list[fail2ban_host.Watch]) -> list[str]:
    names = ["sshd"]
    if any(watch.kind == "https" for watch in watches):
        names.append("dbmap-nginx")
    if any(watch.kind == "mqtt" for watch in watches):
        names.append("dbmap-mqtt")
    return names


def _query_jails(names: list[str], command: Command) -> list[dict[str, object]]:
    jails: list[dict[str, object]] = []
    for name in names:
        code, stdout, stderr = command(["fail2ban-client", "status", name])
        if code != 0:
            detail = (stderr or stdout).strip() or f"fail2ban-client status {name} exited {code}"
            jails.append({"name": name, "error": detail})
            continue
        try:
            parsed = parse_jail_status(stdout)
        except ValueError as exc:
            jails.append({"name": name, "error": str(exc)})
            continue
        jails.append({"name": name, **parsed})
    return jails


def build_snapshot(
    *,
    moment: datetime,
    service: dict[str, object],
    socket_available: bool,
    socket_error: str | None,
    jails: list[dict[str, object]],
    ssh: dict[str, object],
    watches: list[dict[str, str]],
    plan_error: str | None,
) -> dict[str, object]:
    return {
        "provider": PROVIDER,
        "collected_at": _stamp(moment),
        "interval_seconds": INTERVAL_SECONDS,
        "freshness_seconds": FRESHNESS_SECONDS,
        "available": socket_available,
        "error": socket_error,
        "plan_error": plan_error,
        "service": service,
        "socket": {"available": socket_available, "error": socket_error},
        "ssh": ssh,
        "watches": watches,
        "jails": jails if socket_available else [],
    }


def collect_snapshot(
    root: Path,
    *,
    etc: Path,
    ssh_config: Path,
    command: Command = run_command,
    moment: datetime | None = None,
) -> dict[str, object]:
    moment = moment or _now()
    watches: list[dict[str, str]] = []
    plan_error = None
    ssh: dict[str, object] = {"protected": False, "port": "", "backend": "", "journalmatch": ""}
    try:
        found = fail2ban_host.collect_watches(root)
        state = fail2ban_host.ssh_state(etc, ssh_config)
        ssh = {
            "protected": state.protected,
            "port": state.port,
            "backend": state.backend,
            "journalmatch": state.journalmatch,
        }
        watches = [
            {
                "installation": watch.installation,
                "kind": watch.kind,
                "port": watch.port,
                "log_path": str(watch.log_path),
            }
            for watch in found
        ]
        names = _jail_names(found)
    except installation.InstallationError as exc:
        plan_error = str(exc)
        names = ["sshd"]
    service = _service_state(command)
    socket_available, socket_error = _socket_probe(command)
    jails = _query_jails(names, command) if socket_available else []
    return build_snapshot(
        moment=moment,
        service=service,
        socket_available=socket_available,
        socket_error=socket_error,
        jails=jails,
        ssh=ssh,
        watches=watches,
        plan_error=plan_error,
    )


def write_snapshot(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o755)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.chmod(0o644)
    os.replace(temporary, path)
    path.chmod(0o644)


def interpret_snapshot(path: Path, *, moment: datetime | None = None) -> StatusView:
    moment = moment or _now()
    if not path.is_file():
        return StatusView(
            state="missing",
            exit_code=1,
            stale=True,
            available=False,
            age_seconds=None,
            error=f"No fail2ban status snapshot at {path}. The collector has not run.",
            snapshot=None,
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return StatusView(
            state="invalid",
            exit_code=1,
            stale=True,
            available=False,
            age_seconds=None,
            error=f"Fail2ban status snapshot is invalid: {exc}",
            snapshot=None,
        )
    error = _snapshot_error(payload)
    if error is not None:
        return StatusView(
            state="invalid",
            exit_code=1,
            stale=True,
            available=False,
            age_seconds=None,
            error=f"Fail2ban status snapshot is invalid: {error}",
            snapshot=None,
        )
    collected = _parse_stamp(payload["collected_at"])
    assert collected is not None
    age = int((moment - collected).total_seconds())
    freshness = int(payload["freshness_seconds"])
    stale = age > freshness
    available = payload["available"] is True and payload["socket"]["available"] is True
    if stale:
        state = "stale"
    elif not available:
        state = "unavailable"
    else:
        state = "ok"
    reported = payload.get("error")
    return StatusView(
        state=state,
        exit_code=0,
        stale=stale,
        available=available,
        age_seconds=age,
        error=reported if isinstance(reported, str) else None,
        snapshot=payload,
    )


def _snapshot_error(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return "the snapshot is not an object"
    required = (
        "provider",
        "collected_at",
        "interval_seconds",
        "freshness_seconds",
        "available",
        "service",
        "socket",
        "jails",
    )
    for name in required:
        if name not in payload:
            return f"missing {name}"
    if payload["provider"] != PROVIDER:
        return "unexpected provider"
    if _parse_stamp(payload["collected_at"]) is None:
        return "collected_at is not a UTC timestamp"
    if not isinstance(payload["freshness_seconds"], int) or payload["freshness_seconds"] < 0:
        return "freshness_seconds is not a duration"
    if not isinstance(payload["service"], dict) or "active" not in payload["service"]:
        return "service state is missing"
    socket = payload["socket"]
    if not isinstance(socket, dict) or not isinstance(socket.get("available"), bool):
        return "socket availability is missing"
    if not isinstance(payload["available"], bool) or not isinstance(payload["jails"], list):
        return "jail status is missing"
    return None


def format_text(view: StatusView) -> str:
    if view.snapshot is None:
        return (view.error or view.state) + "\n"
    snapshot = view.snapshot
    service = snapshot["service"]
    socket = snapshot["socket"]
    ssh = snapshot.get("ssh") if isinstance(snapshot.get("ssh"), dict) else {}
    lines = [
        "Fail2ban status",
        f"  State:     {view.state}",
        f"  Collected: {snapshot['collected_at']}",
        f"  Age:       {view.age_seconds}s (freshness threshold {snapshot['freshness_seconds']}s)",
        f"  Service:   {service.get('state', 'unknown')}",
        f"  Socket:    {'available' if socket.get('available') else 'unavailable'}",
    ]
    if ssh:
        protection = "protected" if ssh.get("protected") else "not protected by an existing sshd jail"
        lines.append(f"  SSH:       {protection} port {ssh.get('port', '')}")
    if view.error:
        lines.append(f"  Error:     {view.error}")
    plan_error = snapshot.get("plan_error")
    if isinstance(plan_error, str) and plan_error:
        lines.append(f"  Plan:      {plan_error}")
    lines.append("")
    lines.append("Jails")
    jails = snapshot["jails"]
    if not jails:
        lines.append("  none")
    for jail in jails:
        if not isinstance(jail, dict):
            continue
        if jail.get("error"):
            lines.append(f"  {jail.get('name')}: {jail['error']}")
            continue
        lines.append(
            f"  {jail.get('name')}: failed {jail.get('currently_failed')}, "
            f"banned {jail.get('currently_banned')}"
        )
    return "\n".join(lines) + "\n"


def format_json(view: StatusView) -> str:
    body = {
        "state": view.state,
        "stale": view.stale,
        "available": view.available,
        "age_seconds": view.age_seconds,
        "error": view.error,
        "snapshot": view.snapshot,
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


def _owned(path: Path, mode: int) -> None:
    path.chmod(mode)
    if os.geteuid() == 0:
        os.chown(path, 0, 0)


def install_files(source_lib: Path, prefix: Path, repo_root: Path) -> None:
    """Copy the collector to a root-owned location and write its units."""
    library = prefix / "usr/local/lib/dbmap"
    library.mkdir(parents=True, exist_ok=True)
    _owned(library, 0o755)
    for name in ("fail2ban_status.py", "fail2ban_host.py", "installation.py"):
        destination = library / name
        shutil.copyfile(source_lib / name, destination)
        _owned(destination, 0o644)
    unit_dir = prefix / "etc/systemd/system"
    unit_dir.mkdir(parents=True, exist_ok=True)
    _owned(unit_dir, 0o755)
    root = shlex.quote(str(repo_root))
    collector = "/usr/local/lib/dbmap/fail2ban_status.py"
    service = "\n".join(
        [
            "[Unit]",
            "Description=Write the dBmap fail2ban status snapshot",
            "",
            "[Service]",
            "Type=oneshot",
            (
                "ExecStart=/usr/bin/python3 "
                f"{collector} collect --root {root} --status-file {SNAPSHOT_PATH}"
            ),
            "",
        ]
    )
    timer = "\n".join(
        [
            "[Unit]",
            "Description=Collect the dBmap fail2ban status snapshot",
            "",
            "[Timer]",
            "OnBootSec=15",
            f"OnUnitActiveSec={INTERVAL_SECONDS}",
            "AccuracySec=5",
            "Persistent=true",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ]
    )
    tmpfiles = "d /run/dbmap 0755 root root -\n"
    files = {
        unit_dir / "dbmap-fail2ban-status.service": service,
        unit_dir / "dbmap-fail2ban-status.timer": timer,
        prefix / "etc/tmpfiles.d/dbmap-fail2ban-status.conf": tmpfiles,
    }
    (prefix / "etc/tmpfiles.d").mkdir(parents=True, exist_ok=True)
    _owned(prefix / "etc/tmpfiles.d", 0o755)
    for path, content in files.items():
        path.write_text(content, encoding="utf-8")
        _owned(path, 0o644)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect or read the fail2ban status snapshot.")
    subcommands = parser.add_subparsers(dest="command", required=True)
    collect = subcommands.add_parser("collect")
    collect.add_argument("--root", type=Path, required=True)
    collect.add_argument("--etc", type=Path, default=Path("/etc/fail2ban"))
    collect.add_argument("--ssh-config", type=Path, default=Path("/etc/ssh/sshd_config"))
    collect.add_argument("--status-file", type=Path, default=SNAPSHOT_PATH)
    show = subcommands.add_parser("show")
    show.add_argument("--json", action="store_true")
    show.add_argument("--status-file", type=Path, default=SNAPSHOT_PATH)
    install = subcommands.add_parser("install-files")
    install.add_argument("--root", type=Path, required=True)
    install.add_argument("--prefix", type=Path, default=Path("/"))
    install.add_argument("--source-lib", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args(argv)
    try:
        if args.command == "collect":
            payload = collect_snapshot(args.root.resolve(), etc=args.etc, ssh_config=args.ssh_config)
            write_snapshot(args.status_file, payload)
        elif args.command == "show":
            view = interpret_snapshot(args.status_file)
            sys.stdout.write(format_json(view) if args.json else format_text(view))
            if args.json and view.exit_code != 0 and view.error:
                print(view.error, file=sys.stderr)
            return view.exit_code
        elif args.command == "install-files":
            install_files(args.source_lib, args.prefix, args.root.resolve())
    except installation.InstallationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
