"""Host fail2ban plan for every enabled installation.

The plan names published ports and host log files. It does not contain secrets.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from . import installation
else:
    import installation

_PORT = re.compile(r"^[0-9]{1,5}$")
_NGINX_LOG = Path("nginx") / "logs" / "access.log"
_MQTT_LOG = Path("mosquitto") / "logs" / "mosquitto.log"
_REGIONAL_NGINX_LOG = Path("deployments/regional/shared") / _NGINX_LOG
_SSH_JOURNAL = "_SYSTEMD_UNIT=ssh.service + _COMM=sshd"


@dataclass(frozen=True)
class Watch:
    installation: str
    kind: str
    port: str
    log_path: Path


@dataclass(frozen=True)
class SshState:
    protected: bool
    port: str
    backend: str
    journalmatch: str


def _port(value: str, label: str) -> str:
    if _PORT.fullmatch(value) is None or not 1 <= int(value) <= 65535:
        raise installation.InstallationError(f"{label} is not a valid port.")
    return value


def _setting(values: dict[str, str], name: str, default: str) -> str:
    raw = values.get(name, "").strip()
    return raw or default


def collect_watches(root: Path) -> list[Watch]:
    """Enabled installations only. Regional has HTTPS logs and no Mosquitto log."""
    watches: list[Watch] = []
    for entry in installation.load_catalog(root).values():
        if not entry.enabled:
            continue
        if not entry.env_file.is_file():
            raise installation.InstallationError(f"Environment file is missing: {entry.env_file}")
        values = installation.parse_env_file(entry.env_file)
        if entry.role == "local":
            shared = installation.install_directory(root, entry.env_file) / "shared"
            https = _port(_setting(values, "DBMAP_HTTPS_PORT", "8443"), "DBMAP_HTTPS_PORT")
            mqtt = _port(
                _setting(values, "DBMAP_MQTT_PUBLISH_PORT", "8883"),
                "DBMAP_MQTT_PUBLISH_PORT",
            )
            watches.append(Watch(entry.name, "https", https, shared / _NGINX_LOG))
            watches.append(Watch(entry.name, "mqtt", mqtt, shared / _MQTT_LOG))
        elif entry.role == "regional":
            log = root / _REGIONAL_NGINX_LOG
            https = _port(_setting(values, "DBMAP_HTTPS_PORT", "8444"), "DBMAP_HTTPS_PORT")
            http = _port(_setting(values, "DBMAP_HTTP_PORT", "8080"), "DBMAP_HTTP_PORT")
            watches.append(Watch(entry.name, "https", https, log))
            watches.append(Watch(entry.name, "http", http, log))
    return watches


def _section_enabled(text: str, section: str) -> str | None:
    current = ""
    found: str | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            continue
        if current != section or "=" not in line:
            continue
        key, value = (part.strip().lower() for part in line.split("=", 1))
        if key == "enabled" and value in {"true", "false"}:
            found = value
    return found


def _fail2ban_files(etc: Path) -> list[Path]:
    files: list[Path] = []
    for name in ("jail.conf", "jail.local"):
        path = etc / name
        if path.is_file():
            files.append(path)
    jail_d = etc / "jail.d"
    if jail_d.is_dir():
        files.extend(sorted(path for path in jail_d.iterdir() if path.suffix in {".conf", ".local"}))
    return files


def ssh_state(etc: Path, ssh_config: Path) -> SshState:
    enabled = "false"
    journal = _SSH_JOURNAL
    for path in _fail2ban_files(etc):
        text = path.read_text(encoding="utf-8", errors="replace")
        value = _section_enabled(text, "sshd")
        if value is not None:
            enabled = value
        current = ""
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if line.startswith("[") and line.endswith("]"):
                current = line[1:-1].strip()
                continue
            if current == "sshd" and line.lower().startswith("journalmatch"):
                journal = line.split("=", 1)[1].strip() or journal
    return SshState(
        protected=enabled == "true",
        port=_ssh_port(ssh_config),
        backend="systemd",
        journalmatch=journal,
    )


def _ssh_port(ssh_config: Path) -> str:
    port = "22"
    files = [ssh_config]
    dropin = ssh_config.parent / "sshd_config.d"
    if dropin.is_dir():
        files.extend(sorted(dropin.glob("*.conf")))
    for path in files:
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.split("#", 1)[0].strip()
            if line.lower().startswith("port ") and len(line.split()) >= 2:
                candidate = line.split()[1]
                if _PORT.fullmatch(candidate):
                    port = candidate
    return port


def ban_ports(watches: list[Watch]) -> list[str]:
    return sorted({watch.port for watch in watches}, key=int)


def _existing_enabled(path: Path) -> str:
    if not path.is_file():
        return "true"
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.lower().startswith("enabled") and "=" in line:
            candidate = line.split("=", 1)[1].strip().lower()
            if candidate in {"true", "false"}:
                return candidate
    return "true"


def _logpath_setting(logs: list[Path]) -> str:
    """One logpath option. Further paths are indented continuations."""
    if not logs:
        raise installation.InstallationError("A jail needs at least one log path.")
    lines = [f"logpath = {logs[0]}"]
    lines.extend(f"          {path}" for path in logs[1:])
    return "\n".join(lines)


def _render_jail(template: str, *, enabled: str, logs: list[Path], ports: list[str]) -> str:
    return (
        template.replace("@@ENABLED@@", enabled)
        .replace("@@LOGPATHS@@", _logpath_setting(logs))
        .replace("@@PORTS@@", ",".join(ports))
    )


def _config_reader():
    try:
        from fail2ban.client.configreader import ConfigReader
    except ModuleNotFoundError:
        import sys

        system = "/usr/lib/python3/dist-packages"
        if system not in sys.path:
            sys.path.append(system)
        from fail2ban.client.configreader import ConfigReader
    return ConfigReader


def parsed_logpaths(etc: Path, section: str) -> list[str]:
    """Read one jail with fail2ban's configuration parser."""
    from configparser import Error as ConfigParserError

    reader = _config_reader()(basedir=str(etc))
    try:
        loaded = reader.read("jail")
        if not loaded or not reader.has_section(section):
            raise installation.InstallationError(f"fail2ban did not load jail {section}.")
        raw = reader.get(section, "logpath")
    except ConfigParserError as exc:
        raise installation.InstallationError(
            f"fail2ban rejected the jail configuration: {exc}"
        ) from exc
    return [line.strip() for line in raw.splitlines() if line.strip()]


def _validate_jails(etc: Path, expected: dict[str, list[Path]]) -> None:
    for section, logs in expected.items():
        parsed = parsed_logpaths(etc, section)
        wanted = [str(path) for path in logs]
        if parsed != wanted:
            raise installation.InstallationError(
                f"Jail {section} log paths do not match the enabled installations."
            )


def _logrotate(root: Path, directories: list[Path]) -> str:
    policy = (root / "deploy/logrotate/dbmap-hub").read_text(encoding="utf-8")
    body = "\n".join(
        f"    {line.strip()}"
        for line in policy.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )
    globs = "\n".join(f"{directory}/*.log" for directory in directories)
    return f"{globs} {{\n{body}\n}}\n"


def build_files(root: Path, etc: Path) -> dict[str, object]:
    watches = collect_watches(root)
    if not watches:
        raise installation.InstallationError("No enabled installation publishes a port to protect.")
    ports = ban_ports(watches)
    https_logs = [watch.log_path for watch in watches if watch.kind == "https"]
    mqtt_logs = [watch.log_path for watch in watches if watch.kind == "mqtt"]
    jail_dir = etc / "jail.d"
    nginx_template = (root / "deploy/fail2ban/jail.d/dbmap-nginx.local.in").read_text(encoding="utf-8")
    mqtt_template = (root / "deploy/fail2ban/jail.d/dbmap-mqtt.local.in").read_text(encoding="utf-8")
    jails = {
        "dbmap-nginx.local": _render_jail(
            nginx_template,
            enabled=_existing_enabled(jail_dir / "dbmap-nginx.local"),
            logs=https_logs,
            ports=ports,
        )
    }
    if mqtt_logs:
        jails["dbmap-mqtt.local"] = _render_jail(
            mqtt_template,
            enabled=_existing_enabled(jail_dir / "dbmap-mqtt.local"),
            logs=mqtt_logs,
            ports=ports,
        )
    directories = list(dict.fromkeys(path.parent for path in https_logs + mqtt_logs))
    return {
        "jails": jails,
        "remove_jails": [] if mqtt_logs else ["dbmap-mqtt.local"],
        "logrotate": _logrotate(root, directories),
        "directories": [str(path) for path in directories],
        "logs": [str(path) for path in https_logs + mqtt_logs],
        "jail_names": ["dbmap-nginx", *(["dbmap-mqtt"] if mqtt_logs else [])],
        "expected_logs": {
            "dbmap-nginx": https_logs,
            **({"dbmap-mqtt": mqtt_logs} if mqtt_logs else {}),
        },
    }


def format_plan(root: Path, etc: Path, ssh_config: Path) -> str:
    watches = collect_watches(root)
    lines = [f"{watch.installation} {watch.kind} {watch.port} {watch.log_path}" for watch in watches]
    if watches:
        lines.append("ban ports: " + ",".join(ban_ports(watches)))
    ssh = ssh_state(etc, ssh_config)
    if ssh.protected:
        lines.append(
            "ssh unchanged "
            f"port {ssh.port} backend {ssh.backend} journalmatch {ssh.journalmatch}"
        )
    else:
        lines.append(
            "ssh add "
            f"port {ssh.port} backend {ssh.backend} journalmatch {ssh.journalmatch}"
        )
    return "\n".join(lines) + "\n"


def apply_files(root: Path, etc: Path, logrotate_dir: Path, ssh_config: Path) -> SshState:
    """Write dBmap jail files. An existing sshd jail is not edited."""
    payload = build_files(root, etc)
    filter_dir = root / "deploy/fail2ban/filter.d"
    for name in ("dbmap-nginx-auth.conf", "dbmap-mqtt-auth.conf"):
        source = filter_dir / name
        if not source.is_file():
            raise installation.InstallationError(f"Missing fail2ban filter: {source}")
        destination = etc / "filter.d" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        destination.chmod(0o644)
    for directory in payload["directories"]:
        path = Path(str(directory))
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o755)
    for log in payload["logs"]:
        path = Path(str(log))
        path.touch(exist_ok=True)
        path.chmod(0o644)
    jail_dir = etc / "jail.d"
    jail_dir.mkdir(parents=True, exist_ok=True)
    jails = payload["jails"]
    if isinstance(jails, dict):
        for name, content in jails.items():
            destination = jail_dir / str(name)
            destination.write_text(str(content), encoding="utf-8")
            destination.chmod(0o644)
    for name in payload["remove_jails"]:
        (jail_dir / str(name)).unlink(missing_ok=True)
    expected = payload["expected_logs"]
    if not isinstance(expected, dict):
        raise installation.InstallationError("fail2ban jail log paths were not generated.")
    _validate_jails(etc, expected)
    logrotate_dir.mkdir(parents=True, exist_ok=True)
    (logrotate_dir / "dbmap-nginx").unlink(missing_ok=True)
    rotated = logrotate_dir / "dbmap-hub"
    rotated.write_text(str(payload["logrotate"]), encoding="utf-8")
    rotated.chmod(0o644)
    ssh = ssh_state(etc, ssh_config)
    added = jail_dir / "dbmap-sshd.local"
    if ssh.protected:
        added.unlink(missing_ok=True)
        return ssh
    if added.is_file():
        return ssh
    added.write_text(
        "\n".join(
            [
                "# Added because no sshd jail was enabled. The stock sshd jail is not edited.",
                "[sshd]",
                "enabled = true",
                f"port = {ssh.port}",
                "backend = systemd",
                f"journalmatch = {ssh.journalmatch}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    added.chmod(0o644)
    return ssh


def set_persistent(etc: Path, enabled: bool) -> list[str]:
    """Persist enabled for dBmap jails that already exist. SSH jails are not changed."""
    jail_dir = etc / "jail.d"
    names = [
        name
        for name in ("dbmap-nginx.local", "dbmap-mqtt.local")
        if (jail_dir / name).is_file()
    ]
    if "dbmap-nginx.local" not in names:
        raise installation.InstallationError("dBmap jails are not installed. Run install first.")
    value = "true" if enabled else "false"
    changed: list[str] = []
    for name in names:
        path = jail_dir / name
        lines = []
        replaced = False
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not replaced and raw.split("#", 1)[0].strip().lower().startswith("enabled"):
                lines.append(f"enabled = {value}")
                replaced = True
            else:
                lines.append(raw)
        if not replaced:
            raise installation.InstallationError(f"{path} has no enabled setting.")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        changed.append(name.removesuffix(".local"))
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan host fail2ban coverage.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--etc", type=Path, default=Path("/etc/fail2ban"))
    parser.add_argument("--ssh-config", type=Path, default=Path("/etc/ssh/sshd_config"))
    parser.add_argument("--logrotate-dir", type=Path, default=Path("/etc/logrotate.d"))
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("plan")
    subcommands.add_parser("apply")
    subcommands.add_parser("jail-names")
    enabled = subcommands.add_parser("set-enabled")
    enabled.add_argument("--enabled", choices=("true", "false"), required=True)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "plan":
            sys.stdout.write(format_plan(root, args.etc, args.ssh_config))
        elif args.command == "apply":
            apply_files(root, args.etc, args.logrotate_dir, args.ssh_config)
        elif args.command == "jail-names":
            names = build_files(root, args.etc)["jail_names"]
            sys.stdout.write("\n".join(str(name) for name in names) + "\n")
        elif args.command == "set-enabled":
            names = set_persistent(args.etc, args.enabled == "true")
            sys.stdout.write("\n".join(names) + "\n")
    except installation.InstallationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
