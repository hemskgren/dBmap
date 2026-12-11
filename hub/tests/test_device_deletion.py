import json

from app import mqtt_listener
from app.config import settings
from app.db import SessionLocal
from app.main import create_app
from app.models import (
    BootstrapToken,
    DesiredState,
    DeviceObservationBucket,
    DeviceObservationStats,
    DeviceOwnership,
    InstallationMetadata,
    NodeCredential,
    RegistrationRequest,
    RetiredNodeIdentity,
)
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_service import valid_observation_payload


def test_only_deactivated_device_can_be_deleted_without_erasing_observations(monkeypatch):
    client = TestClient(create_app())
    admin = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
    monkeypatch.setattr(settings, "regional_token", "test-regional-deletion")
    regional = {"Authorization": "Bearer test-regional-deletion"}

    owner = client.post("/api/v1/users", json={"display_name": "Deletion test owner"}, headers=admin)
    assert owner.status_code == 200, owner.text
    owner_id = owner.json()["user_id"]
    registration = {
        "node_type": "ear",
        "hardware_revision": "EAR-DEV-V1",
        "chip_mac": "02:DE:1E:7E:00:01",
        "owner_type": "user",
        "owner_id": owner_id,
    }
    unrelated = client.post("/api/v1/nodes", headers=admin, json={"node_type": "output"})
    assert unrelated.status_code == 200, unrelated.text
    created = client.post("/api/v1/nodes", headers=admin, json=registration)
    assert created.status_code == 200, created.text
    node_id = created.json()["node_id"]
    path = f"/api/v1/nodes/{node_id}"
    detail_path = f"/api/v1/devices/{node_id}"

    assert client.delete(path, headers=viewer).status_code == 403
    assert client.delete(path, headers=regional).status_code == 403
    active = client.delete(path, headers=admin)
    assert active.status_code == 409
    assert active.json()["detail"] == {
        "code": "device_must_be_deactivated",
        "message": "Deactivate the device before deleting it.",
    }
    assert client.get(detail_path, headers=admin).json()["lifecycle_state"] == "active"

    provisioned = client.post("/api/v1/provision", json={
        "bootstrap_token": created.json()["bootstrap_token"],
        "hardware_revision": "EAR-DEV-V1",
    })
    assert provisioned.status_code == 200, provisioned.text
    device_auth = {"Authorization": f"Bearer {provisioned.json()['device_api']['token']}"}
    desired_path = "/api/v1/device/desired-firmware"
    assert client.get(desired_path, headers=device_auth).status_code == 200
    installed = client.put(detail_path + "/installation", json={"latitude": 59.3, "longitude": 18.0}, headers=admin)
    assert installed.status_code == 200, installed.text

    payload = json.dumps(valid_observation_payload(node_id)).encode()
    mqtt_listener._ingest_observation(node_id, payload)
    observation_path = f"/api/v1/observations?node_id={node_id}"
    before = client.get(observation_path, headers=admin).json()
    assert before["pagination"]["total_count"] == 1
    details = client.get(detail_path, headers=admin).json()
    assert details["observation_statistics"]["server_measured"]["accepted"] == 1
    assert details["observation_statistics"]["server_measured_source"] == "hub"

    deactivated = client.put(detail_path + "/lifecycle", json={"lifecycle_state": "deactivated"}, headers=admin)
    assert deactivated.status_code == 200, deactivated.text
    assert client.get(desired_path, headers=device_auth).status_code == 403
    assert client.delete(path, headers=viewer).status_code == 403
    assert client.delete(path, headers=admin).status_code == 204
    assert client.delete(path, headers=admin).status_code == 404
    assert client.get(desired_path, headers=device_auth).status_code == 401

    mqtt_listener._ingest_observation(node_id, payload)
    with SessionLocal() as db:
        for model in (
            BootstrapToken, DesiredState, DeviceObservationBucket, DeviceObservationStats,
            DeviceOwnership, InstallationMetadata, NodeCredential, RegistrationRequest,
        ):
            assert db.scalar(select(model).where(model.node_id == node_id)) is None
        assert db.get(RetiredNodeIdentity, node_id) is not None

    replacement = client.post("/api/v1/nodes", headers=admin, json=registration)
    assert replacement.status_code == 200, replacement.text
    assert replacement.json()["node_id"] != node_id
    after = client.get(observation_path, headers=admin).json()
    assert after["reports"] == before["reports"]
    assert after["pagination"]["total_count"] == 1
    assert client.get(f"/api/v1/users/{owner_id}", headers=admin).status_code == 200
    unrelated_id = unrelated.json()["node_id"]
    assert client.get(f"/api/v1/devices/{unrelated_id}", headers=admin).status_code == 200
