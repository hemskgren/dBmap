import io
import json
from urllib.error import URLError

import pytest
from app import local_hub_client


def test_connections_have_separate_credentials_and_failure_scope(monkeypatch):
    requests = []
    for hub, url in (("LOCAL_01", "https://first.example"), ("LOCAL_02", "https://second.example")):
        monkeypatch.setenv(f"{hub}_API_URL", url)
        monkeypatch.setenv(f"{hub}_API_TOKEN", f"secret-for-{hub}")
    context = object()
    monkeypatch.setattr(local_hub_client.ssl, "create_default_context", lambda **kwargs: context)
    monkeypatch.setattr(local_hub_client, "HTTPSHandler", lambda *, context: context)
    first_available = False

    class Opener:
        def open(self, request, *, timeout):
            requests.append((request.full_url, request.get_header("Authorization"), timeout))
            if "first" in request.full_url and not first_available:
                raise URLError("raw network details")
            hub = "local-01" if "first" in request.full_url else "local-02"
            return io.BytesIO(json.dumps({"hub_id": hub, "principal": "regional-service"}).encode())

    def opener(proxy, https, redirects):
        assert https is context
        assert redirects.redirect_request(None, None, 302, "", {}, "https://other.example") is None
        return Opener()

    monkeypatch.setattr(local_hub_client, "build_opener", opener)
    with pytest.raises(local_hub_client.LocalHubConnectionError, match="local-01: unreachable"):
        local_hub_client.LocalHubClient("local-01").verify()
    assert local_hub_client.LocalHubClient("local-02").verify() == {"hub_id": "local-02", "verified": True}
    first_available = True
    assert local_hub_client.LocalHubClient("local-01").verify()["verified"]
    with pytest.raises(local_hub_client.LocalHubConnectionError, match="not configured"):
        local_hub_client.LocalHubClient("local-03")
    with pytest.raises(local_hub_client.LocalHubConnectionError, match="cannot be mapped"):
        local_hub_client.LocalHubClient("local_01")
    assert len(requests) == 3
    for url, authorization, timeout in requests:
        key = "LOCAL_01" if "first" in url else "LOCAL_02"
        assert authorization == f"Bearer secret-for-{key}"
        assert timeout == local_hub_client.settings.local_api_timeout_s
