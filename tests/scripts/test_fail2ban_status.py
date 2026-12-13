"""Read-only fail2ban status snapshot."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from lib.fail2ban_status import (
    collect_snapshot,
    format_json,
    install_files,
    interpret_snapshot,
    parse_jail_status,
    write_snapshot,
)

FAIL2BAN = REPO / "scripts" / "fail2ban.sh"
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
JAIL_TEXT = """
Status for the jail: sshd
|- Filter
|  |- Currently failed:\t1
|  |- Total failed:\t2
|  `- Journal matches:\t_SYSTEMD_UNIT=ssh.service
`- Actions
   |- Currently banned:\t0
   |- Total banned:\t4
   `- Banned IP list:\t203.0.113.10
"""


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "dBmap"
    (root / "deploy").mkdir(parents=True)
    (root / "deploy" / "compose-targets.json").write_text(
        json.dumps(
            {
                "local-01": {
                    "role": "local",
                    "env_file": "deployments/local-01/.env",
                    "compose_file": "compose.yaml",
                    "hub_id_variable": "DBMAP_HUB_ID",
                }
            }
        ),
        encoding="utf-8",
    )
    (root / ".env").write_text("LOCAL_01_ENABLED=true\n", encoding="utf-8")
    env = root / "deployments" / "local-01"
    env.mkdir(parents=True)
    (env / ".env").write_text(
        "DBMAP_HTTPS_PORT=8443\nDBMAP_MQTT_PUBLISH_PORT=8883\n"
        "DBMAP_INSTALL_DIR=deployments/local-01\n",
        encoding="utf-8",
    )
    etc = tmp_path / "fail2ban"
    (etc / "jail.d").mkdir(parents=True)
    (etc / "jail.d" / "defaults-debian.conf").write_text(
        "[sshd]\nenabled = true\nbackend = systemd\n"
        "journalmatch = _SYSTEMD_UNIT=ssh.service + _COMM=sshd\n",
        encoding="utf-8",
    )
    (tmp_path / "sshd_config").write_text("Port 22\n", encoding="utf-8")
    return root


def _command(system: str, ping: tuple[int, str, str], jail: tuple[int, str, str] | None = None):
    def run(args):
        if args[0] == "/usr/bin/systemctl":
            return 0, system + "\n", ""
        if list(args[:2]) == ["fail2ban-client", "ping"]:
            return ping
        if list(args[:2]) == ["fail2ban-client", "status"]:
            assert jail is not None
            return jail
        raise AssertionError(args)

    return run


def _payload(**overrides) -> dict:
    body = {
        "provider": "fail2ban",
        "collected_at": "2026-12-13T10:00:00Z",
        "interval_seconds": 60,
        "freshness_seconds": 120,
        "available": True,
        "error": None,
        "service": {"active": True, "state": "active"},
        "socket": {"available": True, "error": None},
        "ssh": {"protected": True, "port": "22", "backend": "systemd", "journalmatch": "x"},
        "watches": [],
        "jails": [
            {
                "name": "sshd",
                "currently_failed": 1,
                "total_failed": 2,
                "currently_banned": 0,
                "total_banned": 4,
                "banned_ips": ["203.0.113.10"],
            }
        ],
        "plan_error": None,
    }
    body.update(overrides)
    return body


def test_jail_status_parser_reads_counts_and_addresses() -> None:
    parsed = parse_jail_status(JAIL_TEXT)
    assert parsed["currently_failed"] == 1
    assert parsed["currently_banned"] == 0
    assert parsed["banned_ips"] == ["203.0.113.10"]


def test_snapshot_separates_service_state_from_socket(tmp_path: Path) -> None:
    root = _root(tmp_path)
    down = collect_snapshot(
        root,
        etc=tmp_path / "fail2ban",
        ssh_config=tmp_path / "sshd_config",
        command=_command("active", (1, "", "Connection refused")),
        moment=NOW,
    )
    assert down["service"]["active"] is True
    assert down["service"]["state"] == "active"
    assert down["socket"]["available"] is False
    assert down["available"] is False
    assert down["jails"] == []

    up = collect_snapshot(
        root,
        etc=tmp_path / "fail2ban",
        ssh_config=tmp_path / "sshd_config",
        command=_command("inactive", (0, "Server replied: pong\n", ""), (0, JAIL_TEXT, "")),
        moment=NOW,
    )
    assert up["service"]["active"] is False
    assert up["socket"]["available"] is True
    assert up["available"] is True
    assert [jail["name"] for jail in up["jails"]] == ["sshd", "dbmap-nginx", "dbmap-mqtt"]


def test_write_snapshot_is_atomic_and_world_readable(tmp_path: Path) -> None:
    path = tmp_path / "run" / "dbmap" / "fail2ban-status.json"
    write_snapshot(path, _payload())
    assert not path.with_name(path.name + ".tmp").exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755
    view = interpret_snapshot(path, moment=NOW + timedelta(seconds=12))
    assert view.state == "ok"
    assert view.stale is False
    assert view.exit_code == 0


def test_snapshot_states(tmp_path: Path) -> None:
    missing = interpret_snapshot(tmp_path / "absent.json", moment=NOW)
    assert missing.state == "missing"
    assert missing.exit_code == 1

    invalid = tmp_path / "bad.json"
    invalid.write_text("{", encoding="utf-8")
    assert interpret_snapshot(invalid, moment=NOW).state == "invalid"

    fresh = tmp_path / "unavailable.json"
    write_snapshot(fresh, _payload(available=False, socket={"available": False, "error": "down"}, jails=[]))
    unavailable = interpret_snapshot(fresh, moment=NOW + timedelta(seconds=30))
    assert unavailable.state == "unavailable"
    assert unavailable.exit_code == 0
    assert unavailable.snapshot["service"]["active"] is True

    stale_path = tmp_path / "stale.json"
    write_snapshot(stale_path, _payload())
    stale = interpret_snapshot(stale_path, moment=NOW + timedelta(seconds=121))
    assert stale.state == "stale"
    assert stale.exit_code == 0
    assert stale.snapshot["jails"][0]["name"] == "sshd"
    boundary = interpret_snapshot(stale_path, moment=NOW + timedelta(seconds=120))
    assert boundary.state == "ok"


def test_install_files_are_root_path_and_repeatable(tmp_path: Path, monkeypatch) -> None:
    owners: list[tuple[Path, int, int]] = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: owners.append((Path(path), uid, gid)))
    prefix = tmp_path / "prefix"
    source = REPO / "scripts" / "lib"
    install_files(source, prefix, Path("/srv/dbmap"))
    install_files(source, prefix, Path("/srv/dbmap"))
    service = (prefix / "etc/systemd/system/dbmap-fail2ban-status.service").read_text(encoding="utf-8")
    timer = (prefix / "etc/systemd/system/dbmap-fail2ban-status.timer").read_text(encoding="utf-8")
    assert service.startswith("[Unit]\n")
    assert "ExecStart=/usr/bin/python3 /usr/local/lib/dbmap/fail2ban_status.py collect" in service
    assert "scripts/lib" not in service
    assert "--root /srv/dbmap" in service
    assert "OnUnitActiveSec=60" in timer
    assert (prefix / "etc/tmpfiles.d/dbmap-fail2ban-status.conf").read_text(encoding="utf-8") == (
        "d /run/dbmap 0755 root root -\n"
    )
    collector = prefix / "usr/local/lib/dbmap/fail2ban_status.py"
    assert collector.is_file()
    assert stat.S_IMODE(collector.stat().st_mode) == 0o644
    assert (prefix / "usr/local/lib/dbmap/fail2ban_host.py").is_file()
    assert (prefix / "usr/local/lib/dbmap/installation.py").is_file()
    assert owners
    assert {uid for _path, uid, _gid in owners} == {0}
    copied = collector.read_text(encoding="utf-8")
    assert "fail2ban.sock" not in copied


def test_status_commands_read_the_snapshot_without_root(tmp_path: Path) -> None:
    snapshot = tmp_path / "fail2ban-status.json"
    fresh = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_snapshot(snapshot, _payload(collected_at=fresh))
    env = os.environ.copy()
    env["DBMAP_FAIL2BAN_STATUS_FILE"] = str(snapshot)

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(FAIL2BAN), *args],
            cwd=REPO,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

    status = run("status")
    assert status.returncode == 0, status.stderr
    assert "State:     ok" in status.stdout
    assert "sshd" in status.stdout
    assert "Run as root" not in status.stderr

    encoded = run("status", "--json")
    assert encoded.returncode == 0, encoded.stderr
    body = json.loads(encoded.stdout)
    assert body["state"] == "ok"
    assert body["stale"] is False
    assert body["snapshot"]["socket"]["available"] is True
    assert body["snapshot"]["service"]["active"] is True

    os.remove(snapshot)
    missing = run("status", "--json")
    assert missing.returncode == 1
    assert json.loads(missing.stdout)["state"] == "missing"
    assert "Run as root" not in missing.stderr

    dry = run("dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "local-01 https 8443" in dry.stdout

    for command in ("install", "enable", "disable", "start", "stop"):
        completed = run(command)
        assert completed.returncode == 1
        assert "Run as root" in completed.stderr


def test_json_formatter_includes_reader_state() -> None:
    view = interpret_snapshot(Path("/no/such/fail2ban-status.json"), moment=NOW)
    body = json.loads(format_json(view))
    assert body["state"] == "missing"
    assert body["snapshot"] is None
