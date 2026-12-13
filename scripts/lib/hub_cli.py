"""Shared local configuration and connection defaults for Hub command-line tools."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_DISPLAY_TIMEZONE = "Europe/Stockholm"


class HubCliError(ValueError):
    pass


def resolve_display_timezone(name: str | None = None) -> ZoneInfo:
    """Return the display timezone; invalid/missing names fall back to Stockholm."""
    raw = (
        name
        if name is not None
        else os.environ.get("DBMAP_DISPLAY_TIMEZONE", DEFAULT_DISPLAY_TIMEZONE)
    )
    if not isinstance(raw, str) or not raw.strip():
        raw = DEFAULT_DISPLAY_TIMEZONE
    candidate = raw.strip()
    try:
        return ZoneInfo(candidate)
    except ZoneInfoNotFoundError:
        if candidate == DEFAULT_DISPLAY_TIMEZONE:
            raise
        return ZoneInfo(DEFAULT_DISPLAY_TIMEZONE)


def _coerce_display_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def format_display_datetime(
    value: datetime | str | None,
    *,
    empty: str = "unknown",
    invalid: str | None = None,
    timezone_name: str | None = None,
) -> str:
    """Format a timestamp for human CLI/web-aligned display.

    Always ``YYYY-MM-DD HH:MM:SS <tzname>`` in ``Europe/Stockholm`` by default
    (CET/CEST chosen automatically for the displayed instant). Machine-readable
    API/MQTT/DB values are not modified by this helper.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return empty
    parsed = _coerce_display_datetime(value)
    if parsed is None:
        if invalid is not None:
            return invalid
        return str(value)
    zone = resolve_display_timezone(timezone_name)
    local = parsed.astimezone(zone)
    return local.strftime("%Y-%m-%d %H:%M:%S %Z")


def format_display_now(*, timezone_name: str | None = None) -> str:
    return format_display_datetime(
        datetime.now(tz=UTC),
        timezone_name=timezone_name,
    )


def summarize_hub_http_error_body(body: bytes | str, *, max_chars: int = 160) -> str:
    """Turn an HTTP error body into a single short CLI-safe phrase.

    Nginx HTML maintenance pages stay friendly in the browser; CLI tools should
    not dump that markup. Prefer JSON ``detail`` when the Hub API answered.
    """
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="replace").strip()
    else:
        text = str(body).strip()
    if not text:
        return ""

    lowered = text.lstrip().lower()
    if lowered.startswith(("<!doctype html", "<html")):
        return "Hub temporarily unavailable"

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str) and detail.strip():
            text = detail.strip()
        elif isinstance(detail, list):
            parts: list[str] = []
            for item in detail:
                if isinstance(item, dict):
                    msg = item.get("msg")
                    if isinstance(msg, str) and msg.strip():
                        parts.append(msg.strip())
                elif isinstance(item, str) and item.strip():
                    parts.append(item.strip())
            text = "; ".join(parts) if parts else json.dumps(detail, separators=(",", ":"))
        elif detail is not None:
            text = str(detail)

    one_line = " ".join(text.split())
    if len(one_line) > max_chars:
        return one_line[: max_chars - 1] + "…"
    return one_line


def format_hub_http_error(
    code: int,
    body: bytes | str = b"",
    *,
    path: str | None = None,
) -> str:
    """Single-line Hub API HTTP failure message for CLI stderr."""
    where = f"hub API {path}" if path else "hub API"
    summary = summarize_hub_http_error_body(body)
    if summary:
        return f"{where} returned HTTP {code}: {summary}"
    return f"{where} returned HTTP {code}"


def print_help_without_arguments(parser: argparse.ArgumentParser) -> bool:
    if len(sys.argv) == 1:
        parser.print_help()
        return True
    return False


_ACTIVE_INSTALLATION = None


def active_installation():
    """Installation selected by the most recent ``load_project_env`` call."""
    return _ACTIVE_INSTALLATION


def _installation_module():
    scripts = Path(__file__).resolve().parents[1]
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    from lib import installation

    return installation


def _apply_env_file(path: Path, *, required: bool) -> None:
    installation = _installation_module()
    try:
        values = installation.parse_env_file(path)
    except FileNotFoundError:
        if required:
            raise HubCliError(f"Environment file is missing: {path}")
        return
    except OSError as exc:
        raise HubCliError(f"could not read project environment file {path}: {exc}") from exc
    for key, value in values.items():
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            os.environ.setdefault(key, value)


def load_project_env(
    project_root: Path | None = None,
    *,
    target: str | None = None,
    argv: list[str] | None = None,
) -> None:
    """Load the selected installation environment.

    ``--target`` in ``argv`` selects that installation, including a disabled
    one. Help requests keep the historical root environment file so usage text
    stays available. A missing selected file leaves the process environment
    unchanged, matching the previous root ``.env`` behavior.
    """
    global _ACTIVE_INSTALLATION
    root = project_root or Path(__file__).resolve().parents[2]
    arguments = list(sys.argv[1:] if argv is None else argv)
    installation = _installation_module()
    if not arguments or any(argument in {"-h", "--help"} for argument in arguments):
        _apply_env_file(root / ".env", required=False)
        return
    explicit = target if target is not None else installation.explicit_cli_target(arguments)
    try:
        selected = installation.resolve_installation(
            root,
            explicit=explicit,
            interactive=False if explicit else None,
        )
    except installation.InstallationError as exc:
        raise HubCliError(str(exc)) from exc
    _ACTIVE_INSTALLATION = selected
    _apply_env_file(selected.env_file, required=explicit is not None)


def add_hub_connection_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--target",
        help=(
            "Installation name. Omit it when one installation is enabled. "
            "local means local-01 only while that is the only enabled Local installation."
        ),
    )
    parser.add_argument(
        "--hub-host",
        default=os.environ.get("DBMAP_LAN_IP"),
        help="Hub LAN IP or certificate-valid hostname (defaults to project .env)",
    )
    parser.add_argument(
        "--hub-port",
        type=int,
        default=int(os.environ.get("DBMAP_HTTPS_PORT", "8443")),
        help="HTTPS listener port (default: 8443 or DBMAP_HTTPS_PORT)",
    )
    parser.add_argument(
        "--base-path",
        default=os.environ.get("DBMAP_PUBLIC_BASE_PATH", ""),
        help="Optional public path prefix (defaults to project .env)",
    )
    parser.add_argument(
        "--ca",
        default=os.environ.get("DBMAP_CA_FILE", "shared/trust/ca.crt"),
        help="Path to the local Hub CA (default: shared/trust/ca.crt)",
    )


def require_installation_role(
    parser: argparse.ArgumentParser, *roles: str, feature: str
) -> None:
    """Reject a command the selected installation does not provide."""
    selected = active_installation()
    if selected is None or selected.role in roles:
        return
    parser.error(f"{feature} is not available on {selected.name}.")


def validate_hub_connection(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    *,
    privilege: str = "admin",
) -> tuple[str, str]:
    if privilege not in {"read", "admin"}:
        parser.error(f"unknown credential privilege {privilege}")
    if not args.hub_host:
        parser.error(
            "Hub address not configured; set DBMAP_LAN_IP in the project .env file"
        )
    base_path = args.base_path.rstrip("/")
    if base_path and (
        not base_path.startswith("/")
        or "//" in base_path
        or any(part in {".", ".."} for part in base_path.split("/"))
    ):
        parser.error("--base-path must be empty or a normalized absolute path")

    credential = "DBMAP_VIEWER_TOKEN" if privilege == "read" else "DBMAP_ADMIN_TOKEN"
    token = os.environ.get(credential, "")
    if len(token) < 32:
        parser.error(f"{credential} must be configured in the installation environment")
    if not Path(args.ca).is_file():
        parser.error(f"CA file does not exist: {args.ca}")
    return f"https://{args.hub_host}:{args.hub_port}{base_path}", token


def fetch_device_items(get, *, node_type=None):
    """Read the entire Local device inventory under one pagination snapshot."""
    query = {"page": 1, "page_size": 500, "order": "oldest"}
    if node_type is not None:
        query["node_type"] = node_type
    devices = {}
    total = None
    while True:
        body = get(f"/api/v1/devices/?{urlencode(query)}")
        pagination = body.get("pagination") if isinstance(body, dict) else None
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(pagination, dict) or not isinstance(items, list):
            raise HubCliError("Hub returned an invalid device list envelope")
        count = pagination.get("total_count")
        pages = pagination.get("total_pages")
        snapshot = pagination.get("snapshot_id")
        if (
            type(count) is not int or count < 0
            or pages != (count + 499) // 500
            or pagination.get("page") != query["page"]
            or pagination.get("order") != query["order"]
            or pagination.get("page_size") != query["page_size"]
            or (pages > 1 and (type(snapshot) is not int or snapshot < 1))
            or len(items) != max(0, min(500, count - (query["page"] - 1) * 500))
            or (total is not None and (count != total or snapshot != query["snapshot_id"]))
        ):
            raise HubCliError("Hub device inventory changed during paging or returned invalid metadata")
        total = count
        for item in items:
            key = item.get("device_id") if isinstance(item, dict) else None
            if not isinstance(key, str) or not key or key in devices:
                raise HubCliError("Hub device inventory returned an invalid or duplicate device ID")
            devices[key] = item
        if query["page"] >= pages:
            return [devices[key] for key in sorted(devices)]
        query["snapshot_id"] = snapshot
        query["page"] += 1
