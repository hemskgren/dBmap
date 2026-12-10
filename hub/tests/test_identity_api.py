from pathlib import Path
from uuid import uuid4

from app.config import settings

settings.database_url = "sqlite:///" + str(Path("/tmp/dbmap-bootstrap-test.db"))
settings.admin_token = "test-admin"
settings.viewer_token = "test-viewer"
settings.mqtt_enabled = False

from app.main import create_app
from fastapi.testclient import TestClient


def test_admin_can_manage_users_and_github_identities_only() -> None:
    client = TestClient(create_app())
    admin_headers = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer_headers = {"Authorization": f"Bearer {settings.viewer_token}"}

    created = client.post(
        "/api/v1/users",
        json={"display_name": "  Local User  "},
        headers=admin_headers,
    )
    assert created.status_code == 200, created.text
    user = created.json()
    assert user["display_name"] == "Local User"
    assert user["status"] == "active"
    assert user["external_identities"] == []

    viewer_list = client.get("/api/v1/users", headers=viewer_headers)
    assert viewer_list.status_code == 200
    assert any(
        item["user_id"] == user["user_id"] for item in viewer_list.json()["items"]
    )
    viewer_detail = client.get(
        f"/api/v1/users/{user['user_id']}", headers=viewer_headers
    )
    assert viewer_detail.status_code == 200
    assert viewer_detail.json()["user_id"] == user["user_id"]
    assert client.get("/api/v1/users").status_code == 401
    assert (
        client.post(
            "/api/v1/users", json={"display_name": "Blocked"}, headers=viewer_headers
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/api/v1/users/{user['user_id']}/status",
            json={"status": "disabled"},
            headers=viewer_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/users", json={"display_name": "   "}, headers=admin_headers
        ).status_code
        == 422
    )

    link_path = f"/api/v1/users/{user['user_id']}/identities"
    provider_subject = str(uuid4().int % (10**32))
    link_body = {"provider": "github", "provider_subject": provider_subject}
    linked = client.post(link_path, json=link_body, headers=admin_headers)
    assert linked.status_code == 200, linked.text
    identity = linked.json()["external_identities"][0]
    assert identity["provider"] == "github"
    assert identity["provider_subject"] == provider_subject
    assert "email" not in identity
    assert "access_token" not in identity

    # Retrying the same explicit link is safe and does not create another row.
    retried = client.post(link_path, json=link_body, headers=admin_headers)
    assert retried.status_code == 200
    assert len(retried.json()["external_identities"]) == 1

    other = client.post(
        "/api/v1/users", json={"display_name": "Other"}, headers=admin_headers
    ).json()
    duplicate = client.post(
        f"/api/v1/users/{other['user_id']}/identities",
        json=link_body,
        headers=admin_headers,
    )
    assert duplicate.status_code == 409

    identity_path = (
        f"/api/v1/users/{user['user_id']}/identities/{identity['identity_id']}/status"
    )
    disabled_identity = client.put(
        identity_path, json={"status": "disabled"}, headers=admin_headers
    )
    assert disabled_identity.status_code == 200
    assert disabled_identity.json()["external_identities"][0]["status"] == "disabled"

    disabled_user = client.put(
        f"/api/v1/users/{user['user_id']}/status",
        json={"status": "disabled"},
        headers=admin_headers,
    )
    assert disabled_user.status_code == 200
    assert disabled_user.json()["status"] == "disabled"
    assert (
        disabled_user.json()["external_identities"][0]["identity_id"]
        == identity["identity_id"]
    )


def test_identity_management_returns_not_found_for_unknown_user() -> None:
    client = TestClient(create_app())
    admin_headers = {"Authorization": f"Bearer {settings.admin_token}"}

    response = client.get("/api/v1/users/unknown-user", headers=admin_headers)

    assert response.status_code == 404


def test_admin_can_manage_groups_and_viewer_can_read_group_directory() -> None:
    client = TestClient(create_app())
    admin_headers = {"Authorization": "Bearer test-admin"}
    viewer_headers = {"Authorization": "Bearer test-viewer"}
    owner = client.post(
        "/api/v1/users", json={"display_name": "Group owner"}, headers=admin_headers
    ).json()
    member = client.post(
        "/api/v1/users", json={"display_name": "Group member"}, headers=admin_headers
    ).json()

    created = client.post(
        "/api/v1/groups",
        json={"name": "  Operations  ", "owner_user_id": owner["user_id"]},
        headers=admin_headers,
    )
    assert created.status_code == 200, created.text
    group = created.json()
    assert group["name"] == "Operations"
    assert group["status"] == "active"
    assert [(item["user_id"], item["role"]) for item in group["members"]] == [
        (owner["user_id"], "owner")
    ]
    assert any(
        item["group_id"] == group["group_id"]
        for item in client.get("/api/v1/groups", headers=viewer_headers).json()[
            "items"
        ]
    )
    assert (
        client.post(
            "/api/v1/groups",
            json={"name": "Missing owner"},
            headers=admin_headers,
        ).status_code
        == 422
    )

    added = client.put(
        f"/api/v1/groups/{group['group_id']}/members/{member['user_id']}",
        json={"role": "member"},
        headers=admin_headers,
    )
    assert added.status_code == 200, added.text
    assert len(added.json()["members"]) == 2

    changed = client.put(
        f"/api/v1/groups/{group['group_id']}/members/{member['user_id']}",
        json={"role": "viewer"},
        headers=admin_headers,
    )
    assert (
        next(
            item
            for item in changed.json()["members"]
            if item["user_id"] == member["user_id"]
        )["role"]
        == "viewer"
    )

    removed = client.delete(
        f"/api/v1/groups/{group['group_id']}/members/{member['user_id']}",
        headers=admin_headers,
    )
    assert removed.status_code == 200
    assert [item["user_id"] for item in removed.json()["members"]] == [owner["user_id"]]
    cannot_remove_last_owner = client.delete(
        f"/api/v1/groups/{group['group_id']}/members/{owner['user_id']}",
        headers=admin_headers,
    )
    assert cannot_remove_last_owner.status_code == 409

    disabled = client.put(
        f"/api/v1/groups/{group['group_id']}/status",
        json={"status": "disabled"},
        headers=admin_headers,
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled"


def test_admin_can_assign_reassign_and_clear_device_ownership_without_changing_device_id() -> (
    None
):
    client = TestClient(create_app())
    admin_headers = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer_headers = {"Authorization": f"Bearer {settings.viewer_token}"}
    node = client.post(
        "/api/v1/nodes", json={"node_type": "ear"}, headers=admin_headers
    )
    assert node.status_code == 200, node.text
    node_id = node.json()["node_id"]
    first_user = client.post(
        "/api/v1/users", json={"display_name": "First owner"}, headers=admin_headers
    ).json()
    second_user = client.post(
        "/api/v1/users", json={"display_name": "Second owner"}, headers=admin_headers
    ).json()

    empty = client.get(f"/api/v1/nodes/{node_id}/ownership", headers=admin_headers)
    assert empty.status_code == 200
    assert empty.json() == {
        "node_id": node_id,
        "current_owner_type": None,
        "current_owner_id": None,
        "current_owner_display_name": None,
        "assignments": [],
        "superseded_assignments": [],
    }
    assert (
        client.get(
            f"/api/v1/nodes/{node_id}/ownership", headers=viewer_headers
        ).status_code
        == 403
    )

    assigned = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": "user", "owner_id": first_user["user_id"]},
        headers=admin_headers,
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["current_owner_id"] == first_user["user_id"]

    reassigned = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": "user", "owner_id": second_user["user_id"]},
        headers=admin_headers,
    )
    assert reassigned.status_code == 200, reassigned.text
    history = reassigned.json()
    assert history["current_owner_id"] == second_user["user_id"]
    assert [item["owner_id"] for item in history["assignments"]] == [
        first_user["user_id"],
        second_user["user_id"],
    ]
    assert history["assignments"][0]["valid_to"] is not None
    assert history["assignments"][1]["valid_to"] is None

    unassigned = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": None, "owner_id": None},
        headers=admin_headers,
    )
    assert unassigned.status_code == 200
    assert unassigned.json()["current_owner_id"] is None
    assert len(unassigned.json()["assignments"]) == 2
    assert unassigned.json()["assignments"][1]["valid_to"] is not None
    assert (
        client.get(f"/api/v1/devices/{node_id}", headers=admin_headers).json()["device_id"]
        == node_id
    )

    group = client.post(
        "/api/v1/groups",
        json={"name": "Device group", "owner_user_id": first_user["user_id"]},
        headers=admin_headers,
    )
    assert group.status_code == 200, group.text
    assigned_group = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": "group", "owner_id": group.json()["group_id"]},
        headers=admin_headers,
    )
    assert assigned_group.status_code == 200, assigned_group.text
    assert assigned_group.json()["current_owner_type"] == "group"
    device = client.get("/api/v1/devices/", headers=viewer_headers)
    summary = next(item for item in device.json()["items"] if item["device_id"] == node_id)
    assert summary["owner_type"] == "group"
    assert summary["owner_id"] == group.json()["group_id"]
    assert summary["owner_display_name"] == "Device group"


def test_device_ownership_requires_existing_active_user() -> None:
    client = TestClient(create_app())
    admin_headers = {"Authorization": f"Bearer {settings.admin_token}"}
    node = client.post(
        "/api/v1/nodes", json={"node_type": "ear"}, headers=admin_headers
    )
    node_id = node.json()["node_id"]
    unknown = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": "user", "owner_id": str(uuid4())},
        headers=admin_headers,
    )
    assert unknown.status_code == 404

    user = client.post(
        "/api/v1/users", json={"display_name": "Disabled"}, headers=admin_headers
    ).json()
    client.put(
        f"/api/v1/users/{user['user_id']}/status",
        json={"status": "disabled"},
        headers=admin_headers,
    )
    disabled = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": "user", "owner_id": user["user_id"]},
        headers=admin_headers,
    )
    assert disabled.status_code == 409


def test_node_creation_assigns_owner_atomically_and_is_idempotent() -> None:
    client = TestClient(create_app())
    admin_headers = {"Authorization": "Bearer test-admin"}
    before = client.get("/api/v1/devices/", headers=admin_headers)
    assert before.status_code == 200
    user = client.post(
        "/api/v1/users",
        json={"display_name": "Deployment owner"},
        headers=admin_headers,
    ).json()
    idempotency_key = str(uuid4())
    headers = {**admin_headers, "Idempotency-Key": idempotency_key}
    payload = {
        "node_type": "output",
        "hardware_revision": "unknown",
        "owner_type": "user",
        "owner_id": user["user_id"],
    }

    created = client.post("/api/v1/nodes", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    node_id = created.json()["node_id"]
    detail = client.get(f"/api/v1/devices/{node_id}", headers=admin_headers)
    assert detail.status_code == 200
    assert detail.json()["owner_type"] == "user"
    assert detail.json()["owner_id"] == user["user_id"]

    retry = client.post("/api/v1/nodes", json=payload, headers=headers)
    assert retry.status_code == 409
    assert node_id in retry.json()["detail"]
    assert "bootstrap_token" not in retry.json()
    after_retry = client.get("/api/v1/devices/", headers=admin_headers)
    assert after_retry.json()["pagination"]["total_count"] == before.json()["pagination"]["total_count"] + 1

    invalid_owner = client.post(
        "/api/v1/nodes",
        json={
            **payload,
            "owner_id": str(uuid4()),
        },
        headers={**admin_headers, "Idempotency-Key": str(uuid4())},
    )
    assert invalid_owner.status_code == 404
    after_invalid = client.get("/api/v1/devices/", headers=admin_headers)
    assert after_invalid.json()["pagination"]["total_count"] == after_retry.json()["pagination"]["total_count"]

    disabled_user = client.post(
        "/api/v1/users",
        json={"display_name": "Disabled deployment owner"},
        headers=admin_headers,
    ).json()
    client.put(
        f"/api/v1/users/{disabled_user['user_id']}/status",
        json={"status": "disabled"},
        headers=admin_headers,
    )
    inactive_owner = client.post(
        "/api/v1/nodes",
        json={**payload, "owner_id": disabled_user["user_id"]},
        headers={**admin_headers, "Idempotency-Key": str(uuid4())},
    )
    assert inactive_owner.status_code == 409
    after_inactive = client.get("/api/v1/devices/", headers=admin_headers)
    assert after_inactive.json()["pagination"]["total_count"] == after_retry.json()["pagination"]["total_count"]

    viewer_create = client.post(
        "/api/v1/nodes",
        json=payload,
        headers={
            "Authorization": "Bearer test-viewer",
            "Idempotency-Key": str(uuid4()),
        },
    )
    assert viewer_create.status_code == 403


def test_node_policy_input_uses_database_owner_not_client_input(monkeypatch) -> None:
    from app import policy

    client = TestClient(create_app())
    admin_headers = {"Authorization": f"Bearer {settings.admin_token}"}
    node = client.post(
        "/api/v1/nodes", json={"node_type": "ear"}, headers=admin_headers
    )
    user = client.post(
        "/api/v1/users", json={"display_name": "Assigned"}, headers=admin_headers
    ).json()
    node_id = node.json()["node_id"]
    assigned = client.put(
        f"/api/v1/nodes/{node_id}/ownership",
        json={"owner_type": "user", "owner_id": user["user_id"]},
        headers=admin_headers,
    )
    assert assigned.status_code == 200

    inputs = []
    monkeypatch.setattr(policy, "evaluate", lambda data: inputs.append(data) or True)
    response = client.get(f"/api/v1/devices/{node_id}", headers=admin_headers)

    assert response.status_code == 200
    assert inputs[-1]["resource"]["owner_id"] == user["user_id"]


def test_admin_can_rotate_only_a_pending_nodes_bootstrap_token() -> None:
    client = TestClient(create_app())
    admin_headers = {"Authorization": "Bearer test-admin"}
    viewer_headers = {"Authorization": "Bearer test-viewer"}
    created = client.post(
        "/api/v1/nodes", json={"node_type": "output"}, headers=admin_headers
    )
    assert created.status_code == 200, created.text
    node_id = created.json()["node_id"]
    original_token = created.json()["bootstrap_token"]

    unauthorized = client.post(
        f"/api/v1/nodes/{node_id}/bootstrap-token", headers=viewer_headers
    )
    assert unauthorized.status_code == 403
    assert client.post(f"/api/v1/nodes/{node_id}/bootstrap-token").status_code == 401

    rotated = client.post(
        f"/api/v1/nodes/{node_id}/bootstrap-token", headers=admin_headers
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.headers["cache-control"] == "no-store"
    replacement_token = rotated.json()["bootstrap_token"]
    assert replacement_token != original_token
    assert rotated.json()["provisioning_state"] == "pending"

    old_token = client.post(
        "/api/v1/provision",
        json={"bootstrap_token": original_token, "hardware_revision": "OUTPUT-DEV-V1"},
    )
    assert old_token.status_code == 400

    provisioned = client.post(
        "/api/v1/provision",
        json={
            "bootstrap_token": replacement_token,
            "hardware_revision": "OUTPUT-DEV-V1",
        },
    )
    assert provisioned.status_code == 200, provisioned.text
    refused = client.post(
        f"/api/v1/nodes/{node_id}/bootstrap-token", headers=admin_headers
    )
    assert refused.status_code == 409


def test_regional_owner_imports_are_stable_read_only_and_memberless(monkeypatch) -> None:
    monkeypatch.setattr(settings, "regional_hub_id", "test-regional")
    client = TestClient(create_app())
    admin = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
    path = "/api/v1/identity-sync/owners"
    user_id, group_id = str(uuid4()), str(uuid4())
    items = [
        {
            "identity_id": identity_id, "identity_type": kind, "display_name": "Shared label",
            "status": "active", "identity_source": "regional", "regional_hub_id": "test-regional",
        }
        for identity_id, kind in ((user_id, "user"), (group_id, "group"))
    ]
    batch = {"regional_hub_id": "test-regional", "items": items}
    assert client.post(path, json=batch, headers=viewer).status_code == 403
    assert client.post(path, json={**batch, "dry_run": True}, headers=admin).json()["created"] == 2
    assert client.get(f"/api/v1/users/{user_id}", headers=admin).status_code == 404
    assert client.post(path, json=batch, headers=admin).json()["created"] == 2
    assert client.post(path, json=batch, headers=admin).json()["unchanged"] == 2
    user = client.get(f"/api/v1/users/{user_id}", headers=admin).json()
    assert user["identity_source"] == "regional"
    assert user["external_identities"] == []
    groups = client.get("/api/v1/groups", headers=admin, params={"page_size": 500}).json()["items"]
    group = next(item for item in groups if item["group_id"] == group_id)
    assert group["identity_source"] == "regional"
    assert group["regional_hub_id"] == "test-regional"
    assert group["created_by_user_id"] is None
    assert group["members"] == []
    for kind, identity_id in (("users", user_id), ("groups", group_id)):
        assert client.put(
            f"/api/v1/{kind}/{identity_id}/status", headers=admin, json={"status": "disabled"},
        ).status_code == 409
    assert client.put(
        f"/api/v1/groups/{group_id}/members/{user_id}", headers=admin, json={"role": "owner"},
    ).status_code == 409
    local = client.post("/api/v1/users", headers=admin, json={"display_name": "Shared label"}).json()
    conflict = client.post(
        path, headers=admin, json={**batch, "items": [{**items[0], "identity_id": local["user_id"]}]},
    )
    assert conflict.status_code == 409
    assert client.get(f"/api/v1/users/{local['user_id']}", headers=admin).json()["identity_source"] == "local"


def test_device_management_source_is_admin_only_and_preserves_owner(monkeypatch):
    from app.db import SessionLocal
    from app.models import DeviceOwnership, Node, User

    monkeypatch.setattr(settings, "regional_hub_id", "test-regional")
    node_id = f"EAR-TEST-{uuid4().hex.upper()}"
    with SessionLocal() as db:
        db.add(Node(node_id=node_id, node_type="ear"))
        owner = User(display_name="Local owner")
        db.add(owner)
        db.flush()
        db.add(DeviceOwnership(node_id=node_id, owner_type="user", owner_user_id=owner.user_id))
        db.commit()
    client = TestClient(create_app())
    admin = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
    path = f"/api/v1/nodes/{node_id}"
    original = client.get(f"/api/v1/devices/{node_id}", headers=admin).json()
    assert original["management_source"] == "local"
    assert original["owner_id"] is not None
    body = {"management_source": "regional"}
    assert client.put(f"{path}/management-source", json=body, headers=viewer).status_code == 403
    updated = client.put(f"{path}/management-source", json=body, headers=admin).json()
    assert updated["management_source"] == "regional"
    assert updated["regional_hub_id"] == "test-regional"
    assert updated["node_id"] == original["device_id"]
    for field in ("owner_id", "owner_type", "lifecycle_state"):
        assert updated[field] == original[field]


def test_regional_token_collision_keeps_administrator_access(monkeypatch):
    monkeypatch.setattr(settings, "regional_token", settings.admin_token)
    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {settings.admin_token}"}
    assert client.get("/api/v1/session", headers=headers).json()["role"] == "admin"
    integration = client.get("/api/v1/regional/integration", headers=headers)
    assert integration.status_code == 200
    assert integration.json()["principal"] == "local-admin"


def test_regional_service_is_opt_in_and_cannot_use_admin_endpoints(monkeypatch):
    monkeypatch.setattr(settings, "regional_token", "")
    client = TestClient(create_app())
    path = "/api/v1/regional/integration"
    headers = {"Authorization": "Bearer fixture-regional-token"}
    assert client.get(path, headers=headers).status_code == 401
    monkeypatch.setattr(settings, "regional_token", "fixture-regional-token")
    assert client.get(path, headers=headers).json() == {
        "hub_id": settings.hub_id,
        "principal": "regional-service",
        "external_device_route": None,
    }
    assert client.get(path, headers={"Authorization": "Bearer invalid"}).status_code == 401
    for endpoint in ("/api/v1/session", "/api/v1/users", "/api/v1/devices/", "/api/v1/hub/status"):
        assert client.get(endpoint, headers=headers).status_code == 403
    assert client.post("/api/v1/users", headers=headers, json={"display_name": "Denied"}).status_code == 403


def test_owner_cleanup_preserves_local_dependencies_and_inventory(monkeypatch):
    from datetime import UTC, datetime

    from app.db import SessionLocal
    from app.models import DeviceOwnership, Group, Node, User

    monkeypatch.setattr(settings, "regional_hub_id", "cleanup-region")
    source = {"identity_source": "regional", "regional_hub_id": "cleanup-region"}
    with SessionLocal() as db:
        current, historic, inventoried, remover, local, other = [
            User(display_name=name, **attrs)
            for name, attrs in (
                ("Current", source), ("Historic", source), ("Inventoried", source),
                ("Remove user", source), ("Local", {}),
                ("Other", {**source, "regional_hub_id": "other-region"}),
            )
        ]
        removable_group = Group(name="Remove group", **source)
        referenced_group = Group(name="Creator dependency", created_by_user_id=None)
        node = Node(node_id="EAR-CLEANUP", node_type="ear")
        db.add_all([current, historic, inventoried, remover, local, other, removable_group, node])
        db.flush()
        referenced_group.created_by_user_id = historic.user_id
        db.add(referenced_group)
        timestamp = datetime.now(UTC)
        db.add_all([
            DeviceOwnership(node_id=node.node_id, owner_type="user", owner_user_id=current.user_id),
            DeviceOwnership(node_id=node.node_id, owner_type="user", owner_user_id=historic.user_id,
                            valid_from=timestamp, valid_to=timestamp),
        ])
        ids = {u.display_name: u.user_id for u in (current, historic, inventoried, remover, local, other)}
        group_id = removable_group.group_id
        db.commit()

    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {settings.admin_token}"}
    payload = {"regional_hub_id": "cleanup-region", "clean": True, "items": [{
        **source, "identity_type": "user", "identity_id": ids["Inventoried"],
        "status": "active", "display_name": "Inventoried",
    }]}
    endpoint = "/api/v1/identity-sync/owners"
    preview = client.post(endpoint, headers=headers, json={**payload, "dry_run": True})
    assert preview.status_code == 200, preview.text
    result = preview.json()
    assert {row["identity_id"] for row in result["removals"]} == {ids["Remove user"], group_id}
    reasons = {row["identity_id"]: row["reasons"] for row in result["retained"]}
    assert "Current Local device ownership" in reasons[ids["Current"]]
    assert "Local device assignment history" in reasons[ids["Historic"]]
    assert "Local references in groups" in reasons[ids["Historic"]]
    assert "Required by Regional device ownership" in reasons[ids["Inventoried"]]
    assert client.get(f"/api/v1/users/{ids['Remove user']}", headers=headers).status_code == 200
    assert client.post(endpoint, headers=headers, json=payload).json()["removals"] == result["removals"]
    assert client.get(f"/api/v1/users/{ids['Remove user']}", headers=headers).status_code == 404
    for key in ("Local", "Other", "Current", "Historic", "Inventoried"):
        assert client.get(f"/api/v1/users/{ids[key]}", headers=headers).status_code == 200
    assert client.get("/api/v1/devices/EAR-CLEANUP", headers=headers).json()["owner_id"] == ids["Current"]


def test_regional_registration_uses_local_allocator_and_recovers_pending_token(monkeypatch):
    monkeypatch.setattr(settings, "regional_hub_id", "test-regional")
    monkeypatch.setattr(settings, "regional_token", "regional-device-test")
    client = TestClient(create_app())
    service_headers = {"Authorization": "Bearer regional-device-test"}
    group_id = str(uuid4())
    body = {"regional_hub_id": "test-regional", "items": [{
        "identity_id": group_id, "identity_type": "group", "display_name": "Field Example",
        "status": "active", "identity_source": "regional", "regional_hub_id": "test-regional",
    }]}
    assert client.post("/api/v1/identity-sync/owners", json={**body, "clean": True}, headers=service_headers).status_code == 403
    assert client.post("/api/v1/identity-sync/owners", json=body, headers=service_headers).json()["created"] == 1
    assert client.post("/api/v1/identity-sync/owners", json=body, headers=service_headers).json()["unchanged"] == 1

    mac = uuid4().hex[:12]
    headers = {**service_headers, "Idempotency-Key": str(uuid4())}
    registration = {
        "node_type": "ear", "owner_type": "group", "owner_id": group_id,
        "management_source": "regional", "chip_mac": mac,
    }
    first = client.post("/api/v1/nodes", headers=headers, json=registration)
    assert first.status_code == 200, first.text
    assert first.headers["Cache-Control"] == "no-store"
    node_id = first.json()["node_id"]
    assert node_id.startswith("EAR-")
    retry = client.post("/api/v1/nodes", headers=headers, json=registration)
    assert retry.status_code == 200, retry.text
    assert retry.json()["node_id"] == node_id
    assert retry.json()["bootstrap_token"] != first.json()["bootstrap_token"]
    chip = client.get(f"/api/v1/nodes/by-chip-mac/{mac}", headers=service_headers).json()
    assert chip["node_id"] == node_id and chip["owner_id"] == group_id
    assert chip["management_source"] == "regional"
    assert "bootstrap_token" not in chip and "reported" not in chip
    assert client.get(f"/api/v1/devices/{node_id}", headers=service_headers).status_code == 403
    assert client.post(f"/api/v1/nodes/{node_id}/bootstrap-token", headers=service_headers).status_code == 403
    assert client.post("/api/v1/nodes", headers={**headers, "Idempotency-Key": str(uuid4())}, json={
        **registration, "replaces_node_id": node_id, "replace_existing_chip_mac": True,
    }).status_code == 409
    admin_headers = {"Authorization": f"Bearer {settings.admin_token}"}
    stopped = client.put(f"/api/v1/devices/{node_id}/lifecycle", headers=admin_headers, json={
        "lifecycle_state": "deactivated",
    })
    assert stopped.status_code == 200
    replacement = client.post("/api/v1/nodes", headers={
        **service_headers, "Idempotency-Key": str(uuid4()),
    }, json={**registration, "replaces_node_id": node_id, "replace_existing_chip_mac": True})
    assert replacement.status_code == 200, replacement.text
    assert replacement.json()["node_id"] != node_id
    previous = client.get(f"/api/v1/devices/{node_id}", headers=admin_headers).json()
    assert previous["lifecycle_state"] == "deactivated" and previous["chip_mac"] is None
