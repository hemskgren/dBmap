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


def test_verify_accepts_an_integration_response_that_also_carries_a_device_route(monkeypatch):
    monkeypatch.setenv("LOCAL_01_API_URL", "https://integration.example:8443")
    monkeypatch.setenv("LOCAL_01_API_TOKEN", "secret-for-LOCAL_01")
    monkeypatch.setattr(local_hub_client.ssl, "create_default_context", lambda **kwargs: object())
    monkeypatch.setattr(local_hub_client, "HTTPSHandler", lambda *, context: context)

    class Opener:
        def open(self, request, *, timeout):
            assert request.full_url == "https://integration.example:8443/api/v1/regional/integration"
            return io.BytesIO(json.dumps({
                "hub_id": "local-01",
                "principal": "regional-service",
                "external_device_route": {
                    "https_url": "https://devices.example:8443",
                    "mqtt_host": "devices.example",
                    "mqtt_port": 8884,
                    "mqtt_use_tls": True,
                },
            }).encode())

    monkeypatch.setattr(local_hub_client, "build_opener", lambda *args: Opener())
    client = local_hub_client.LocalHubClient("local-01")
    assert client.verify() == {"hub_id": "local-01", "verified": True}
    assert client.external_device_route() == {
        "https_url": "https://devices.example:8443",
        "mqtt_host": "devices.example",
        "mqtt_port": 8884,
        "mqtt_use_tls": True,
    }


@pytest.mark.parametrize(
    ("route", "code"),
    [
        (None, "not_configured"),
        ({}, "invalid_https"),
        ({"https_url": "http://devices.example", "mqtt_host": "devices.example", "mqtt_port": 8883, "mqtt_use_tls": True}, "invalid_https"),
        ({"https_url": "https://devices.example", "mqtt_host": "devices.example:8883", "mqtt_port": 8883, "mqtt_use_tls": True}, "embedded_port"),
        ({"https_url": "https://devices.example", "mqtt_host": "hub.local", "mqtt_port": 8883, "mqtt_use_tls": True}, "lan_host"),
        ({"https_url": "https://hub.local", "mqtt_host": "devices.example", "mqtt_port": 8883, "mqtt_use_tls": True}, "invalid_https"),
        ({"https_url": "https://devices.example", "mqtt_host": "devices.example", "mqtt_port": None, "mqtt_use_tls": True}, "invalid_port"),
        ({"https_url": "https://devices.example", "mqtt_host": "devices.example", "mqtt_port": 8883, "mqtt_use_tls": False}, "tls_disabled"),
    ],
)
def test_external_device_route_rejects_missing_or_invalid_values(route, code):
    with pytest.raises(local_hub_client.LocalHubConnectionError) as caught:
        local_hub_client.validate_external_device_route(route)
    assert caught.value.code == code
    assert "secret" not in str(caught.value).lower()


def test_missing_external_device_route_does_not_reuse_the_integration_url(monkeypatch):
    monkeypatch.setenv("HUB_A_API_URL", "https://192.0.2.10:8443")
    monkeypatch.setenv("HUB_A_API_TOKEN", "secret-for-hub-a")
    monkeypatch.setattr(local_hub_client.ssl, "create_default_context", lambda **kwargs: object())
    monkeypatch.setattr(local_hub_client, "HTTPSHandler", lambda *, context: context)

    class Opener:
        def open(self, request, *, timeout):
            assert request.full_url == "https://192.0.2.10:8443/api/v1/regional/integration"
            return io.BytesIO(json.dumps({
                "hub_id": "hub-a",
                "principal": "regional-service",
            }).encode())

    monkeypatch.setattr(local_hub_client, "build_opener", lambda *args: Opener())
    with pytest.raises(local_hub_client.LocalHubConnectionError) as caught:
        local_hub_client.LocalHubClient("hub-a").external_device_route()
    assert caught.value.code == "not_configured"
    assert "192.0.2.10" not in str(caught.value)


def test_external_device_route_rejects_the_local_namespace():
    with pytest.raises(local_hub_client.LocalHubConnectionError) as caught:
        local_hub_client.validate_external_device_route({
            "https_url": "https://hub-b.local:8444",
            "mqtt_host": "hub.my-public-name.com",
            "mqtt_port": 8884,
            "mqtt_use_tls": True,
        })
    assert caught.value.code == "invalid_https"
    with pytest.raises(local_hub_client.LocalHubConnectionError) as caught:
        local_hub_client.validate_external_device_route({
            "https_url": "https://hub.my-public-name.com.:8444",
            "mqtt_host": "Hub2.Local.",
            "mqtt_port": 8884,
            "mqtt_use_tls": True,
        })
    assert caught.value.code == "lan_host"
