"""Public device MQTT endpoint formatting for a registered Local Hub.

Hub-to-Hub API URLs stay in environment configuration. This module only
describes the hostname and port a device should use.
"""

import re

_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*$"
)
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_EMBEDDED_PORT = re.compile(r"^(?P<host>.+):(?P<port>\d{1,5})$")
# The enrollment form offers 8883 as a starting value. It is not an endpoint default.
_FORM_PORT_DEFAULT = 8883


def normalize_mqtt_host(value: str) -> str:
    """Return a hostname or IPv4 address with no scheme, path, or port."""
    host = value.strip().rstrip(".")
    if not host or any(token in host for token in ("://", "/", ":", "@", " ", "\\")):
        raise ValueError("mqtt_host must be a hostname or IPv4 address without a port")
    if _HOSTNAME.fullmatch(host):
        return host
    if _IPV4.fullmatch(host) and all(0 <= int(part) <= 255 for part in host.split(".")):
        return host
    raise ValueError("mqtt_host must be a hostname or IPv4 address without a port")


def split_stored_mqtt_endpoint(host: str, port: int) -> tuple[str, int] | None:
    """Split a legacy host that already contains a port.

    A suffix that matches the stored port is a duplicate. A different suffix is
    kept only when the stored port is still the enrollment form's starting
    value, which means the operator typed the port into the hostname field.
    Any other mismatch is left untouched.
    """
    if not isinstance(host, str):
        return None
    try:
        stored_port = int(port)
    except (TypeError, ValueError):
        return None
    match = _EMBEDDED_PORT.fullmatch(host.strip())
    if match is None:
        return None
    embedded = int(match.group("port"))
    if not 1 <= embedded <= 65535:
        return None
    try:
        hostname = normalize_mqtt_host(match.group("host"))
    except ValueError:
        return None
    if embedded == stored_port:
        return hostname, stored_port
    if stored_port == _FORM_PORT_DEFAULT:
        return hostname, embedded
    return None


def resolve_mqtt_endpoint(host: str, port: int) -> tuple[str, int]:
    """Return the hostname and port to provision. Never invent a host or port."""
    try:
        stored_port = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Local Hub MQTT port is invalid") from exc
    if not 1 <= stored_port <= 65535:
        raise ValueError("Local Hub MQTT port is invalid")
    corrected = split_stored_mqtt_endpoint(host, stored_port)
    if corrected is not None:
        return corrected
    try:
        return normalize_mqtt_host(str(host)), stored_port
    except ValueError as exc:
        raise ValueError("Local Hub MQTT hostname must not include a port or scheme") from exc


def mqtt_endpoint_text(host: str | None, port: int | None) -> str | None:
    """Format host:port once. A stored host:port is not given a second port."""
    if not isinstance(host, str) or not host.strip() or port is None:
        return None
    try:
        resolved_host, resolved_port = resolve_mqtt_endpoint(host, port)
    except ValueError:
        stripped = host.strip() if isinstance(host, str) else ""
        if _EMBEDDED_PORT.fullmatch(stripped):
            return stripped
        return f"{stripped}:{port}"
    return f"{resolved_host}:{resolved_port}"
