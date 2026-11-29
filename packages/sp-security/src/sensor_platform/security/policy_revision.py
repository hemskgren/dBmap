"""Read-only fingerprint of the policy modules loaded by a configured OPA."""

import hashlib
import json
import ssl
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, build_opener

_MAX_RESPONSE = 4 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_policy_revision(
    decision_url: str, ca_file: str, timeout: float, package: str, expected_digest: str,
) -> dict:
    result = {
        "policy_description_status": "active revision unavailable",
        "active_policy_revision": None,
        "described_policy_revision": expected_digest,
    }
    try:
        url = urlsplit(decision_url)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            return result
        opener = build_opener(
            ProxyHandler({}), _NoRedirect(),
            HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)),
        )
        with opener.open(urlunsplit((url.scheme, url.netloc, "/v1/policies", "", "")), timeout=timeout) as response:
            raw = response.read(_MAX_RESPONSE + 1)
        if len(raw) > _MAX_RESPONSE:
            return result
        body = json.loads(raw)
        path = ["data", *package.split(".")]
        modules = [
            hashlib.sha256(module["raw"].encode()).hexdigest()
            for module in body["result"]
            if [part["value"] for part in module["ast"]["package"]["path"]] == path
        ]
    except (URLError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return result
    if not modules:
        return result
    matches = modules == [expected_digest]
    revision = modules[0] if len(modules) == 1 else hashlib.sha256("".join(sorted(modules)).encode()).hexdigest()
    return {
        "policy_description_status": "active source matches description" if matches else "active source differs",
        "active_policy_revision": revision,
        "described_policy_revision": expected_digest,
    }
