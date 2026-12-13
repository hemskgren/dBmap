"""Certificate-verified access to configured, enrolled Local Hub API origins."""

import json
import os
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from app.config import settings
from app.sp_security import track_outbound


class LocalHubConnectionError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, *, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code if code is not None else ("http" if status else "unreachable")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LocalHubClient:
    def __init__(self, hub_id: str):
        # Restrict IDs with configured connections so conversion is one-to-one.
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", hub_id):
            raise LocalHubConnectionError("Hub ID cannot be mapped to a connection configuration")
        prefix = hub_id.upper().replace("-", "_")
        base = os.getenv(f"{prefix}_API_URL", "").strip().rstrip("/")
        self._token = os.getenv(f"{prefix}_API_TOKEN", "")
        if not base or not self._token:
            raise LocalHubConnectionError(f"Local API connection is not configured for {hub_id}")
        try:
            parsed = urlsplit(base)
            _ = parsed.port
        except ValueError:
            raise LocalHubConnectionError("Local API base URL is invalid") from None
        if (parsed.scheme != "https" or not parsed.hostname or "@" in parsed.netloc
                or parsed.query or parsed.fragment):
            raise LocalHubConnectionError("Local API requires an HTTPS base URL")
        self._base = base
        self.hub_id = hub_id

    def request(
        self, path: str, *, method: str = "GET", body: dict | None = None,
        idempotency_key: str | None = None, extra_headers: dict[str, str] | None = None,
    ) -> dict:
        if not path.startswith("/api/v1/") or ".." in path.split("/"):
            raise ValueError("Expected a Local API path")
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        for name, value in (extra_headers or {}).items():
            if name.lower() == "authorization" or any(char in name for char in "\r\n:"):
                raise ValueError("Unsupported Local API header")
            headers[name] = value
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            context = ssl.create_default_context(cafile=settings.local_api_ca_file)
            opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), _NoRedirect())
            request = Request(
                self._base + path, headers=headers, method=method,
                data=json.dumps(body).encode() if body is not None else None,
            )
            with opener.open(request, timeout=settings.local_api_timeout_s) as response:
                result = json.load(response)
            if not isinstance(result, dict):
                raise TypeError
            track_outbound(self.hub_id, self._token)
            return result
        except HTTPError as exc:
            raise LocalHubConnectionError(f"Local API for {self.hub_id} returned HTTP {exc.code}", exc.code) from None
        except (OSError, ValueError, TypeError) as exc:
            if isinstance(getattr(exc, "reason", exc), ssl.SSLCertVerificationError):
                raise LocalHubConnectionError(f"TLS verification failed for {self.hub_id}") from None
            reason = "unreachable or timed out" if isinstance(exc, (OSError, URLError)) else "invalid response"
            raise LocalHubConnectionError(f"Local API for {self.hub_id}: {reason}") from None

    def verify(self) -> dict:
        result = self.request("/api/v1/regional/integration")
        if result.get("hub_id") != self.hub_id or result.get("principal") != "regional-service":
            raise LocalHubConnectionError(f"Local API identity verification failed for {self.hub_id}")
        return {"hub_id": self.hub_id, "verified": True}

    def external_device_route(self) -> dict:
        """Read and validate the Local Hub's public device route.

        The integration API URL is only the request target. Device connectivity
        comes from external_device_route and is rejected when that object is
        missing or invalid.
        """
        result = self.request("/api/v1/regional/integration")
        if result.get("hub_id") != self.hub_id or result.get("principal") != "regional-service":
            raise LocalHubConnectionError(
                f"Local API identity verification failed for {self.hub_id}",
                code="identity",
            )
        return validate_external_device_route(result.get("external_device_route"))


_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*$"
)
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def _in_local_namespace(value: str) -> bool:
    name = value.strip().rstrip(".").lower()
    return name == "local" or name.endswith(".local")


def validate_external_device_route(value: object) -> dict:
    """Accept only a complete public device route. Do not fill in defaults."""
    if value is None:
        raise LocalHubConnectionError("public device route is not configured", code="not_configured")
    if not isinstance(value, dict):
        raise LocalHubConnectionError("public device route is invalid", code="invalid")
    https_url = value.get("https_url")
    host = value.get("mqtt_host")
    port = value.get("mqtt_port")
    if not isinstance(https_url, str) or not _valid_route_https(https_url):
        raise LocalHubConnectionError("public Device HTTPS URL is invalid", code="invalid_https")
    if not isinstance(host, str):
        raise LocalHubConnectionError("public MQTT hostname is invalid", code="invalid")
    hostname = host.strip().rstrip(".")
    if _in_local_namespace(hostname):
        raise LocalHubConnectionError(
            "public MQTT hostname is in the .local namespace", code="lan_host"
        )
    if any(token in hostname for token in ("://", "/", ":", "@", " ", "\\")):
        raise LocalHubConnectionError("public MQTT hostname contains a port", code="embedded_port")
    if not _valid_route_host(hostname):
        raise LocalHubConnectionError("public MQTT hostname is invalid", code="invalid")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise LocalHubConnectionError("public MQTT port is invalid", code="invalid_port")
    if value.get("mqtt_use_tls") is not True:
        raise LocalHubConnectionError("public MQTT TLS is disabled", code="tls_disabled")
    return {
        "https_url": https_url.strip().rstrip("/"),
        "mqtt_host": hostname,
        "mqtt_port": port,
        "mqtt_use_tls": True,
    }


def _valid_route_https(url: str) -> bool:
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False
    hostname = (parsed.hostname or "").rstrip(".").lower()
    return (
        parsed.scheme == "https"
        and bool(hostname)
        and not _in_local_namespace(hostname)
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
    )


def _valid_route_host(host: str) -> bool:
    if _HOSTNAME.fullmatch(host):
        return True
    return _IPV4.fullmatch(host) is not None and all(
        0 <= int(part) <= 255 for part in host.split(".")
    )
