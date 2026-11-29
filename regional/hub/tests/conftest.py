import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient

TEST_DATA = TemporaryDirectory(prefix="regional-hub-tests-")
os.environ.update(
    {
        "REGIONAL_DATABASE_URL": f"sqlite:///{Path(TEST_DATA.name) / 'regional-test.db'}",
        "REGIONAL_BOOTSTRAP_ADMIN_USERNAME": "test-admin",
        "REGIONAL_BOOTSTRAP_ADMIN_PASSWORD": "secure-test-admin-password",
        "REGIONAL_BOOTSTRAP_MEMBER_1_USERNAME": "member-one",
        "REGIONAL_BOOTSTRAP_MEMBER_1_PASSWORD": "secure-test-member-one-password",
        "REGIONAL_BOOTSTRAP_MEMBER_2_USERNAME": "member-two",
        "REGIONAL_BOOTSTRAP_MEMBER_2_PASSWORD": "secure-test-member-two-password",
        "REGIONAL_SYNC_STALE_AFTER_S": "30",
    }
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import api
from app.db import engine
from app.main import app as regional_app
from app.models import Base


def _policy(input_data: dict) -> bool:
    subject = input_data["subject"]
    action = input_data["action"]
    resource = input_data["resource"]
    context = input_data.get("context", {})
    if not subject["authenticated"]:
        return False
    if subject["role"] == "admin":
        return True
    if action in {
        "session.read",
        "hub.status.read",
        "users.read",
        "groups.read",
        "hubs.read",
        "devices.list",
        "registration_requests.read",
        "firmware.catalog.read",
        "firmware.deploy.flash.read",
    }:
        return True
    if action == "groups.create":
        return subject["role"] == "member"
    owner_type, owner_id = resource.get("owner_type"), resource.get("owner_id")
    owns = owner_type == "user" and owner_id == subject["id"]
    owns = owns or (
        owner_type == "group" and owner_id in subject.get("groups", [])
    )
    can_manage = owner_type == "user" and owner_id == subject["id"]
    can_manage = can_manage or (
        owner_type == "group" and owner_id in subject.get("editable_groups", [])
    )
    if action in {"device.read", "device.member_reference.read"}:
        return owns
    if action == "device.admin_reference.read":
        return False
    if action == "device.metadata.update":
        return can_manage
    if action == "device.registration.request":
        owner_type = resource.get("owner_type")
        owner_id = resource.get("owner_id")
        return (owner_type == "user" and owner_id == subject["id"]) or (
            owner_type == "group"
            and owner_id in subject.get("editable_groups", [])
        )
    if action == "device.ownership.update":
        return can_manage and (
            (context.get("new_owner_type") == "user" and context.get("new_owner_id") == subject["id"])
            or (
                context.get("new_owner_type") == "group"
                and context.get("new_owner_id") in subject.get("editable_groups", [])
            )
        )
    return False


@pytest.fixture
def client(monkeypatch):
    Base.metadata.drop_all(bind=engine)

    def decide(principal, action, resource, context=None):
        return _policy(
            {
                "subject": {
                    "id": principal.user_id,
                    "role": principal.role,
                    "groups": list(principal.group_ids),
                    "editable_groups": list(principal.editable_group_ids),
                    "authenticated": True,
                },
                "action": action,
                "resource": resource,
                "context": context or {},
            }
        )

    monkeypatch.setattr(api, "_policy_decision", decide)
    with TestClient(regional_app) as test_client:
        yield test_client


def _login(client: TestClient, username: str, password: str) -> tuple[str, dict]:
    result = client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert result.status_code == 200
    body = result.json()
    return body["access_token"], body["user"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_hub(client: TestClient, token: str) -> tuple[dict, str]:
    result = client.post(
        "/api/v1/local-hubs",
        headers=_auth(token),
        json={
            "hub_id": "hub-test",
            "name": "Test Local Hub",
            "https_url": "https://hub.example.test",
            "mqtt_host": "mqtt.example.test",
            "mqtt_port": 8883,
            "mqtt_use_tls": True,
        },
    )
    assert result.status_code == 201
    return result.json(), result.json()["api_credential"]
