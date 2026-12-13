"""Public API and MQTT names used by device routes.

Comparisons ignore case and a trailing DNS dot. The ``.local`` namespace is
reserved for installation hostnames and is not a public route.
"""

from urllib.parse import urlsplit


def normalize_hostname(value: str) -> str:
    return value.strip().rstrip(".").lower()


def in_local_namespace(value: str) -> bool:
    name = normalize_hostname(value)
    return name == "local" or name.endswith(".local")


def url_hostname(url: str) -> str:
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return ""
    return parsed.hostname or ""
