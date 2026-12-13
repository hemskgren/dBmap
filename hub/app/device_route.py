"""Effective public device route for this Local Hub.

Status, Regional integration, and external provisioning all read this result.
An empty or invalid public configuration is not replaced with the LAN route.
"""

import re
from urllib.parse import urlsplit

from app.public_endpoint import in_local_namespace

_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*$"
)
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def resolve_external_device_route(settings) -> dict | None:
    """Return the public device route, or None when it is not configured or invalid."""
    url = (getattr(settings, "public_api_url", "") or "").strip().rstrip("/")
    if not url or not _valid_https(url):
        return None
    host = (getattr(settings, "public_mqtt_host", "") or "").strip().rstrip(".")
    port = getattr(settings, "public_mqtt_port", None)
    if not _valid_mqtt_host(host) or not _valid_port(port):
        return None
    if getattr(settings, "public_mqtt_use_tls", None) is not True:
        return None
    return {
        "https_url": url,
        "mqtt_host": host,
        "mqtt_port": port,
        "mqtt_use_tls": True,
    }


def _valid_https(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    hostname = (parsed.hostname or "").strip()
    return (
        parsed.scheme == "https"
        and bool(hostname)
        and not in_local_namespace(hostname)
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
    )


def _valid_mqtt_host(host: str) -> bool:
    if not host or in_local_namespace(host):
        return False
    if any(token in host for token in ("://", "/", ":", "@", " ", "\\")):
        return False
    if _HOSTNAME.fullmatch(host):
        return True
    return _IPV4.fullmatch(host) is not None and all(
        0 <= int(part) <= 255 for part in host.split(".")
    )


def _valid_port(port: object) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
