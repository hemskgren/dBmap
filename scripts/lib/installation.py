"""Select one dBmap installation from the deployment catalog.

Enablement flags live in the repository root ``.env``, alongside shared tool
settings such as Home Assistant. The resolver reads only the enablement flags.
A missing flag leaves ``local-01`` enabled and every other catalog entry
disabled for automatic selection. An explicit canonical name still selects a disabled installation.
The legacy name ``local`` means ``local-01`` only when that installation is
the only enabled Local installation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class InstallationError(Exception):
    """The requested installation cannot be selected."""


@dataclass(frozen=True)
class Installation:
    name: str
    role: str
    env_file: Path
    compose_file: Path
    hub_id_variable: str
    enabled: bool


def parse_env_file(path: Path) -> dict[str, str]:
    """Read an env file. The process environment is not consulted."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key] = value
    return values


def flag_name(installation_name: str) -> str:
    return installation_name.replace("-", "_").upper() + "_ENABLED"


def explicit_cli_target(argv: list[str], option: str = "--target") -> str | None:
    """Return an explicit ``--target`` value, ignoring ``--publish-target``."""
    prefix = option + "="
    for index, argument in enumerate(argv):
        if argument == option and index + 1 < len(argv):
            return argv[index + 1]
        if argument.startswith(prefix):
            return argument[len(prefix) :]
    return None


def _enabled(name: str, flags: dict[str, str]) -> bool:
    raw = flags.get(flag_name(name))
    if raw is None or not raw.strip():
        return name == "local-01"
    lowered = raw.strip().lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise InstallationError(f"{flag_name(name)} must be true or false.")


def load_catalog(root: Path) -> dict[str, Installation]:
    catalog_path = root / "deploy" / "compose-targets.json"
    if not catalog_path.is_file():
        raise InstallationError(f"Deployment target catalog is missing: {catalog_path}")
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InstallationError(f"Deployment target catalog is invalid: {exc}") from exc
    if not isinstance(catalog, dict):
        raise InstallationError("Deployment target catalog must be an object.")
    flags: dict[str, str] = {}
    env_file = root / ".env"
    if env_file.is_file():
        flags = parse_env_file(env_file)
    entries: dict[str, Installation] = {}
    for name, spec in catalog.items():
        if not isinstance(name, str) or not isinstance(spec, dict):
            raise InstallationError(f"Target {name!r} is invalid.")
        role = spec.get("role")
        if role not in {"local", "regional"}:
            raise InstallationError(f"Target '{name}' has no local or regional role.")
        hub_variable = str(spec.get("hub_id_variable", ""))
        if not hub_variable:
            raise InstallationError(f"Target '{name}' does not name a Hub ID variable.")
        entries[name] = Installation(
            name=name,
            role=str(role),
            env_file=(root / str(spec.get("env_file", ""))).resolve(),
            compose_file=(root / str(spec.get("compose_file", ""))).resolve(),
            hub_id_variable=hub_variable,
            enabled=_enabled(name, flags),
        )
    return entries


def _known_targets(entries: dict[str, Installation]) -> str:
    return ", ".join(sorted(entries)) or "(none)"


def _resolve_explicit(entries: dict[str, Installation], name: str) -> Installation:
    if name == "local":
        enabled_locals = [
            entry for entry in entries.values() if entry.role == "local" and entry.enabled
        ]
        if len(enabled_locals) == 1 and enabled_locals[0].name == "local-01":
            return enabled_locals[0]
        raise InstallationError(
            "Target 'local' resolves to local-01 only when local-01 is the only "
            "enabled Local installation."
        )
    selected = entries.get(name)
    if selected is None:
        raise InstallationError(
            f"Unknown deployment target '{name}'. Known targets: {_known_targets(entries)}"
        )
    return selected


def _prompt(
    enabled: list[Installation],
    input_func: Callable[[str], str],
    error_stream,
) -> Installation:
    print("Multiple installations are enabled.", file=error_stream)
    for index, entry in enumerate(enabled, start=1):
        print(f"  {index}. {entry.name}", file=error_stream)
    try:
        answer = input_func("Select an installation: ").strip()
    except EOFError as exc:
        raise InstallationError("Installation selection was not provided.") from exc
    if answer.isdigit():
        number = int(answer)
        if 1 <= number <= len(enabled):
            return enabled[number - 1]
    for entry in enabled:
        if entry.name == answer:
            return entry
    raise InstallationError("The selection does not match an enabled installation.")


def _claim(claimed: dict[str, str], key: str, owner: str, label: str) -> None:
    if not key:
        return
    previous = claimed.get(key)
    if previous is None:
        claimed[key] = owner
        return
    if previous == owner:
        raise InstallationError(f"{owner} publishes {key} more than once.")
    raise InstallationError(f"{label} {key} is used by {previous} and {owner}.")


def _reject_duplicate_deployment_identities(entries: dict[str, Installation]) -> None:
    """Refuse shared deployment identity or a published LAN port.

    Disabled installations are included. An empty project, Hub ID, hostname,
    or bind address is not a claim; starting that installation still requires
    the project name and Hub ID.
    """
    projects: dict[str, str] = {}
    hubs: dict[str, str] = {}
    hostnames: dict[str, str] = {}
    ports: dict[str, str] = {}
    for entry in entries.values():
        if not entry.env_file.is_file():
            continue
        values = parse_env_file(entry.env_file)
        _claim(
            projects,
            values.get("COMPOSE_PROJECT_NAME", "").strip().lower(),
            entry.name,
            "COMPOSE_PROJECT_NAME",
        )
        _claim(
            hubs,
            values.get(entry.hub_id_variable, "").strip(),
            entry.name,
            entry.hub_id_variable,
        )
        _claim(
            hostnames,
            values.get("DBMAP_INSTALLATION_HOSTNAME", "").strip().rstrip(".").lower(),
            entry.name,
            "DBMAP_INSTALLATION_HOSTNAME",
        )
        address = values.get("DBMAP_LAN_IP", "").strip()
        if entry.role == "local":
            https = values.get("DBMAP_HTTPS_PORT", "").strip() or "8443"
            second = values.get("DBMAP_MQTT_PUBLISH_PORT", "").strip() or "8883"
        else:
            https = values.get("DBMAP_HTTPS_PORT", "").strip() or "8444"
            second = values.get("DBMAP_HTTP_PORT", "").strip() or "8080"
        if not address:
            continue
        _claim(ports, f"{address}:{https}", entry.name, "published port")
        _claim(ports, f"{address}:{second}", entry.name, "published port")


def resolve_installation(
    root: Path,
    explicit: str | None = None,
    *,
    interactive: bool | None = None,
    input_func: Callable[[str], str] | None = None,
    error_stream=None,
) -> Installation:
    """Select an installation.

    ``explicit`` selects that catalog entry and does not prompt, including when
    the installation is disabled. Omit it to apply the enablement rules.
    """
    entries = load_catalog(root)
    _reject_duplicate_deployment_identities(entries)
    if explicit is not None and explicit != "":
        return _resolve_explicit(entries, explicit)
    enabled = [entry for entry in entries.values() if entry.enabled]
    if not enabled:
        raise InstallationError(
            "No installation is enabled. Set an enablement flag in the root .env "
            "or pass an explicit target."
        )
    if len(enabled) == 1:
        return enabled[0]
    if interactive is None:
        interactive = sys.stdin.isatty()
    names = ", ".join(entry.name for entry in enabled)
    if not interactive:
        raise InstallationError(
            f"Multiple installations are enabled ({names}). Pass an explicit target."
        )
    return _prompt(enabled, input_func or input, error_stream or sys.stderr)


# Values a shell tool may print. Credentials stay in the installation file.
PUBLIC_SETTINGS = (
    "COMPOSE_PROJECT_NAME",
    "DBMAP_HTTP_PORT",
    "DBMAP_HTTPS_PORT",
    "DBMAP_HUB_ID",
    "DBMAP_INSTALL_DIR",
    "DBMAP_INSTALLATION_HOSTNAME",
    "DBMAP_LAN_IP",
    "DBMAP_LOCAL_MQTT_HOST",
    "DBMAP_LOCAL_MQTT_PORT",
    "DBMAP_MDNS_ENABLED",
    "DBMAP_MQTT_PUBLISH_PORT",
    "DBMAP_PUBLIC_API_HOST",
    "DBMAP_PUBLIC_API_URL",
    "DBMAP_PUBLIC_MQTT_HOST",
    "DBMAP_PUBLIC_MQTT_PORT",
    "SP_SECURITY_DOMAIN",
)


def default_root() -> Path:
    override = os.environ.get("DBMAP_COMPOSE_ROOT")
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[2]


def install_directory(root: Path, env_file: Path) -> Path:
    """Directory that owns this installation's runtime files.

    An unset ``DBMAP_INSTALL_DIR`` stays at the repository root, which is the
    current Local-01 layout.
    """
    raw = "."
    if env_file.is_file():
        raw = parse_env_file(env_file).get("DBMAP_INSTALL_DIR", ".").strip() or "."
    path = Path(raw)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def installation_context(root: Path, selected: Installation) -> dict[str, object]:
    values = parse_env_file(selected.env_file) if selected.env_file.is_file() else {}
    install_dir = install_directory(root, selected.env_file)
    settings = {
        key: values[key]
        for key in PUBLIC_SETTINGS
        if values.get(key, "").strip()
    }
    return {
        "name": selected.name,
        "role": selected.role,
        "enabled": selected.enabled,
        "env_file": str(selected.env_file),
        "env_exists": selected.env_file.is_file(),
        "env_is_root": selected.env_file.resolve() == (root / ".env").resolve(),
        "install_dir": str(install_dir),
        "runtime_shared": str(install_dir / "shared"),
        "ca_trust": str((root / "shared" / "trust").resolve()),
        "ca_key_dir": str((root / "shared" / "ca").resolve()),
        "settings": settings,
    }


def _shell_assignment(key: str, value: str) -> str:
    quoted = value.replace("'", "'\"'\"'")
    return f"{key}='{quoted}'"


def format_shell(context: dict[str, object]) -> str:
    lines = [
        _shell_assignment("INSTALLATION_NAME", str(context["name"])),
        _shell_assignment("INSTALLATION_ROLE", str(context["role"])),
        _shell_assignment("INSTALLATION_ENABLED", "true" if context["enabled"] else "false"),
        _shell_assignment("INSTALLATION_ENV_FILE", str(context["env_file"])),
        _shell_assignment("INSTALLATION_ENV_EXISTS", "true" if context["env_exists"] else "false"),
        _shell_assignment("INSTALLATION_ENV_IS_ROOT", "true" if context["env_is_root"] else "false"),
        _shell_assignment("INSTALLATION_DIR", str(context["install_dir"])),
        _shell_assignment("INSTALLATION_RUNTIME_SHARED", str(context["runtime_shared"])),
        _shell_assignment("INSTALLATION_CA_TRUST", str(context["ca_trust"])),
        _shell_assignment("INSTALLATION_CA_KEY_DIR", str(context["ca_key_dir"])),
    ]
    settings = context["settings"] if isinstance(context["settings"], dict) else {}
    for key in PUBLIC_SETTINGS:
        lines.append(_shell_assignment(f"INSTALLATION_SETTING_{key}", str(settings.get(key, ""))))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve one dBmap installation.")
    parser.add_argument("--root", type=Path)
    subcommands = parser.add_subparsers(dest="command", required=True)
    resolve = subcommands.add_parser("resolve")
    resolve.add_argument("--target")
    resolve.add_argument("--format", choices=("shell", "json"), default="shell")
    args = parser.parse_args(argv)
    root = (args.root or default_root()).resolve()
    try:
        selected = resolve_installation(root, explicit=args.target)
        context = installation_context(root, selected)
    except InstallationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(context, sort_keys=True))
    else:
        sys.stdout.write(format_shell(context))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
