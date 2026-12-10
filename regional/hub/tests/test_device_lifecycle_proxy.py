from uuid import uuid4

from app.local_hub_client import LocalHubClient, LocalHubConnectionError
from conftest import _auth, _create_hub, _login


def _sync_device(client, admin_token, member, hub, credential, local_id):
    registration = client.post(
        "/api/v1/devices/",
        headers=_auth(admin_token),
        json={
            "node_type": "ear",
            "hub_id": hub["hub_id"],
            "owner_type": "user",
            "owner_id": member["user_id"],
        },
    )
    assert registration.status_code == 201, registration.text
    device_id = registration.json()["device_id"]
    body = {
        "protocol_version": 1,
        "batch_id": str(uuid4()),
        "acknowledgments": [{
            "request_id": registration.json()["request_id"],
            "outcome": "accepted",
            "local_device_id": local_id,
        }],
        "devices": [{
            "local_device_id": local_id,
            "source_revision": 1,
            "source_updated_at": "2026-06-01T00:00:00Z",
            "node_type": "ear",
            "local_status": "online",
            "health": "healthy",
            "availability": "available",
            "lifecycle_state": "active",
            "provisioning_state": "active",
            "last_seen_at": "2026-06-01T00:00:00Z",
            "installation": {"latitude": 59.3, "longitude": 18.0},
        }],
    }
    synced = client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(credential),
        json=body,
    )
    assert synced.status_code == 200, synced.text
    return device_id


def _local_node(lifecycle, *, installation=None, availability="excluded"):
    return {
        "lifecycle_state": lifecycle,
        "status": "offline",
        "last_seen_at": "2026-06-01T00:00:00+00:00",
        "provisioning_state": "active",
        "installation": installation,
        "reported": {"firmware_version": "1.2.3"},
        "monitoring": {
            "health": {"state": "unknown"},
            "availability": {
                "current_state": availability,
                "windows": {
                    "24h": {
                        "percent": None,
                        "state_summary": "unknown",
                        "score_ready": False,
                        "excluded_seconds": 86400,
                    },
                },
            },
        },
    }


def test_regional_lifecycle_and_installation_follow_the_owning_hub(client, monkeypatch):
    admin_token, _admin = _login(client, "test-admin", "secure-test-admin-password")
    member_token, member = _login(client, "member-one", "secure-test-member-one-password")
    other_token, _other = _login(client, "member-two", "secure-test-member-two-password")
    hub, credential = _create_hub(client, admin_token)
    other = client.post(
        "/api/v1/local-hubs",
        headers=_auth(admin_token),
        json={"hub_id": "hub-west", "name": "West Hub"},
    )
    assert other.status_code == 201, other.text
    west, west_credential = other.json(), other.json()["api_credential"]
    monkeypatch.setenv("HUB_TEST_API_URL", "https://hub-test.example")
    monkeypatch.setenv("HUB_TEST_API_TOKEN", "hub-test-token")
    monkeypatch.setenv("HUB_WEST_API_URL", "https://hub-west.example")
    monkeypatch.setenv("HUB_WEST_API_TOKEN", "hub-west-token")
    first = _sync_device(client, admin_token, member, hub, credential, "EAR-100")
    second = _sync_device(client, admin_token, member, west, west_credential, "EAR-100")
    calls = []

    def request(self, path, method="GET", body=None, idempotency_key=None, extra_headers=None):
        calls.append((self.hub_id, path, body, extra_headers))
        if body and "lifecycle_state" in body:
            return _local_node(body["lifecycle_state"])
        return _local_node("active", installation=body, availability="available")

    monkeypatch.setattr(LocalHubClient, "request", request)

    denied = client.put(
        f"/api/v1/devices/{first}/lifecycle",
        headers=_auth(other_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert denied.status_code == 403
    assert calls == []
    unchanged = client.get(f"/api/v1/devices/{first}", headers=_auth(member_token)).json()
    assert unchanged["lifecycle_state"] == "active"

    updated = client.put(
        f"/api/v1/devices/{first}/lifecycle",
        headers=_auth(member_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["lifecycle_state"] == "deactivated"
    assert body["availability"] == "unobserved"
    assert body["availability_windows"]["24h"]["excluded_seconds"] == 86400
    assert "Administratively disabled" not in body["lifecycle_state"]
    assert calls == [(
        "hub-test",
        "/api/v1/devices/EAR-100/lifecycle",
        {"lifecycle_state": "deactivated"},
        {"X-Dbmap-Actor": member["user_id"]},
    )]
    other_device = client.get(f"/api/v1/devices/{second}", headers=_auth(admin_token)).json()
    assert other_device["lifecycle_state"] == "active"
    assert other_device["local_device_id"] == "EAR-100"

    installed = client.put(
        f"/api/v1/devices/{first}/installation",
        headers=_auth(member_token),
        json={"latitude": 59.4, "longitude": 18.1, "mount_type": "wall"},
    )
    assert installed.status_code == 200, installed.text
    assert installed.json()["installation"]["latitude"] == 59.4
    assert calls[-1][0] == "hub-test"
    assert calls[-1][1] == "/api/v1/devices/EAR-100/installation"

    sent = len(calls)
    for extra in ({"unexpected": True}, {"height_m": "inf"}, {"height_accuracy_m": "-inf"}):
        rejected = client.put(
            f"/api/v1/devices/{first}/installation",
            headers=_auth(member_token),
            json={"latitude": 59.4, "longitude": 18.1, **extra},
        )
        assert rejected.status_code == 422
    assert len(calls) == sent


def test_regional_lifecycle_does_not_confirm_a_failed_local_call(client, monkeypatch):
    admin_token, _admin = _login(client, "test-admin", "secure-test-admin-password")
    member_token, member = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin_token)
    monkeypatch.setenv("HUB_TEST_API_URL", "https://hub-test.example")
    monkeypatch.setenv("HUB_TEST_API_TOKEN", "hub-test-token")
    device_id = _sync_device(client, admin_token, member, hub, credential, "EAR-200")

    def unavailable(self, path, method="GET", body=None, idempotency_key=None, extra_headers=None):
        raise LocalHubConnectionError("local-hub down")

    monkeypatch.setattr(LocalHubClient, "request", unavailable)
    failed = client.put(
        f"/api/v1/devices/{device_id}/lifecycle",
        headers=_auth(member_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert failed.status_code == 504
    assert client.get(f"/api/v1/devices/{device_id}", headers=_auth(member_token)).json()["lifecycle_state"] == "active"

    def conflict(self, path, method="GET", body=None, idempotency_key=None, extra_headers=None):
        raise LocalHubConnectionError("conflict", 409)

    monkeypatch.setattr(LocalHubClient, "request", conflict)
    rejected = client.put(
        f"/api/v1/devices/{device_id}/lifecycle",
        headers=_auth(member_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert rejected.status_code == 409
    assert client.get(f"/api/v1/devices/{device_id}", headers=_auth(member_token)).json()["lifecycle_state"] == "active"

    def unconfirmed(self, path, method="GET", body=None, idempotency_key=None, extra_headers=None):
        return _local_node("active")

    monkeypatch.setattr(LocalHubClient, "request", unconfirmed)
    mismatched = client.put(
        f"/api/v1/devices/{device_id}/lifecycle",
        headers=_auth(member_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert mismatched.status_code == 502
    assert client.get(f"/api/v1/devices/{device_id}", headers=_auth(member_token)).json()["lifecycle_state"] == "active"


def test_unlinked_device_is_not_sent_to_a_local_hub(client, monkeypatch):
    admin_token, admin = _login(client, "test-admin", "secure-test-admin-password")
    hub = client.post(
        "/api/v1/local-hubs",
        headers=_auth(admin_token),
        json={"hub_id": "hub-test", "name": "Test Local Hub"},
    )
    assert hub.status_code == 201
    registration = client.post(
        "/api/v1/devices/",
        headers=_auth(admin_token),
        json={
            "node_type": "ear",
            "hub_id": "hub-test",
            "owner_type": "user",
            "owner_id": admin["user_id"],
        },
    )
    assert registration.status_code == 201, registration.text

    def explode(*_args, **_kwargs):
        raise AssertionError("unlinked device must not call a Local Hub")

    monkeypatch.setattr(LocalHubClient, "request", explode)
    result = client.put(
        f"/api/v1/devices/{registration.json()['device_id']}/lifecycle",
        headers=_auth(admin_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert result.status_code == 409


def test_sync_reconciles_a_lifecycle_change_the_proxy_did_not_confirm(client, monkeypatch):
    admin_token, _admin = _login(client, "test-admin", "secure-test-admin-password")
    member_token, member = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin_token)
    monkeypatch.setenv("HUB_TEST_API_URL", "https://hub-test.example")
    monkeypatch.setenv("HUB_TEST_API_TOKEN", "hub-test-token")
    device_id = _sync_device(client, admin_token, member, hub, credential, "EAR-400")

    def timed_out(self, path, method="GET", body=None, idempotency_key=None, extra_headers=None):
        raise LocalHubConnectionError("timed out")

    monkeypatch.setattr(LocalHubClient, "request", timed_out)
    failed = client.put(
        f"/api/v1/devices/{device_id}/lifecycle",
        headers=_auth(member_token),
        json={"lifecycle_state": "deactivated"},
    )
    assert failed.status_code == 504
    assert client.get(
        f"/api/v1/devices/{device_id}", headers=_auth(member_token)
    ).json()["lifecycle_state"] == "active"
    reconciled = client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(credential),
        json={
            "protocol_version": 1,
            "batch_id": str(uuid4()),
            "devices": [{
                "local_device_id": "EAR-400",
                "source_revision": 2,
                "source_updated_at": "2026-06-01T01:00:00Z",
                "node_type": "ear",
                "local_status": "offline",
                "health": "unknown",
                "availability": "unobserved",
                "lifecycle_state": "deactivated",
                "provisioning_state": "active",
                "last_seen_at": "2026-06-01T00:00:00Z",
                "availability_windows": {
                    "24h": {
                        "percent": None,
                        "state_summary": "unknown",
                        "score_ready": False,
                        "excluded_seconds": 3600,
                    },
                },
            }],
        },
    )
    assert reconciled.status_code == 200, reconciled.text
    device = client.get(f"/api/v1/devices/{device_id}", headers=_auth(member_token)).json()
    assert device["lifecycle_state"] == "deactivated"
    assert device["availability"] == "unobserved"
    assert device["availability_windows"]["24h"]["excluded_seconds"] == 3600
    assert device["source_revision"] == 2


def test_local_permission_failure_stays_on_the_regional_device(client, monkeypatch):
    admin_token, _admin = _login(client, "test-admin", "secure-test-admin-password")
    member_token, member = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin_token)
    monkeypatch.setenv("HUB_TEST_API_URL", "https://hub-test.example")
    monkeypatch.setenv("HUB_TEST_API_TOKEN", "hub-test-token")
    device_id = _sync_device(client, admin_token, member, hub, credential, "EAR-300")

    def denied(self, path, method="GET", body=None, idempotency_key=None, extra_headers=None):
        raise LocalHubConnectionError("denied", 403)

    monkeypatch.setattr(LocalHubClient, "request", denied)
    result = client.put(
        f"/api/v1/devices/{device_id}/installation",
        headers=_auth(member_token),
        json={"latitude": 10, "longitude": 20},
    )
    assert result.status_code == 403
    device = client.get(f"/api/v1/devices/{device_id}", headers=_auth(member_token)).json()
    assert device["installation"] == {"latitude": 59.3, "longitude": 18.0}
    assert device["lifecycle_state"] == "active"
