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
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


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
        idempotency_key: str | None = None,
    ) -> dict:
        if not path.startswith("/api/v1/") or ".." in path.split("/"):
            raise ValueError("Expected a Local API path")
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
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
