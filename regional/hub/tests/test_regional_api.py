from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app import api
from app.db import SessionLocal, engine
from app.models import Device, Group, GroupMembership, User
from conftest import _auth, _create_hub, _login
from fastapi import HTTPException


def test_bootstrap_is_idempotent_and_passwords_are_hashed(client):
    token, user = _login(client, "test-admin", "secure-test-admin-password")
    assert user["role"] == "admin"
    assert user["login_capability"] == "username_password"
    assert "password_hash" not in user

    with engine.begin() as connection:
        admin = connection.exec_driver_sql(
            "SELECT password_hash FROM users WHERE username = 'test-admin'"
        ).scalar_one()
        group_count = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM groups WHERE name = 'Community Members'"
        ).scalar_one()
    assert admin.startswith("scrypt$")
    assert admin != "secure-test-admin-password"
    assert group_count == 1

    from app.db import SessionLocal
    from app.security import bootstrap_accounts

    db = SessionLocal()
    try:
        original_hash = db.query(User).filter_by(username="test-admin").one().password_hash
        bootstrap_accounts(db)
        assert db.query(User).filter_by(username="test-admin").one().password_hash == original_hash
        assert db.query(GroupMembership).count() == 2
    finally:
        db.close()
    assert token


def test_users_are_self_scoped_and_admin_user_management_is_authorized(client):
    admin_token, admin = _login(
        client, "test-admin", "secure-test-admin-password"
    )
    member_token, member = _login(
        client, "member-one", "secure-test-member-one-password"
    )
    other_token, other = _login(
        client, "member-two", "secure-test-member-two-password"
    )

    member_users = client.get("/api/v1/users", headers=_auth(member_token)).json()
    assert member_users["pagination"]["total_count"] == 1
    assert [user["user_id"] for user in member_users["items"]] == [member["user_id"]]
    assert client.get(
        f"/api/v1/users/{other['user_id']}", headers=_auth(member_token)
    ).status_code == 404
    assert client.post(
        "/api/v1/users",
        headers=_auth(member_token),
        json={"display_name": "Not Allowed"},
    ).status_code == 403

    created = client.post(
        "/api/v1/users",
        headers=_auth(admin_token),
        json={"display_name": "New Member"},
    )
    assert created.status_code == 201
    created_user = created.json()
    assert created_user["user_id"] not in {
        admin["user_id"],
        member["user_id"],
        other["user_id"],
    }
    assert created_user["username"] is None
    assert created_user["login_capability"] == "none"
    assert created_user["role"] == "member"
    assert created_user["external_identities"] == []
    assert "password_hash" not in created_user
    assert client.post(
        "/api/v1/users",
        headers=_auth(admin_token),
        json={
            "display_name": "Credential fields rejected",
            "username": "unrequested-login",
            "password": "secure-initial-password",
        },
    ).status_code == 422
    assert client.post(
        "/api/v1/auth/login",
        json={
            "username": created_user["user_id"],
            "password": "secure-initial-password",
        },
    ).status_code == 401

    internal_group = client.post(
        "/api/v1/groups",
        headers=_auth(admin_token),
        json={
            "name": "Internal user owned group",
            "owner_user_id": created_user["user_id"],
        },
    )
    assert internal_group.status_code == 201
    group_id = internal_group.json()["group_id"]
    group_members = client.get(
        f"/api/v1/groups/{group_id}/members", headers=_auth(admin_token)
    ).json()["items"]
    assert group_members == [
        {
            "user_id": created_user["user_id"],
            "display_name": "New Member",
            "role": "owner",
        }
    ]
    member_group = client.post(
        "/api/v1/groups",
        headers=_auth(admin_token),
        json={"name": "Internal user membership", "owner_user_id": admin["user_id"]},
    )
    assert member_group.status_code == 201
    internal_membership = client.put(
        f"/api/v1/groups/{member_group.json()['group_id']}/members/{created_user['user_id']}",
        headers=_auth(admin_token),
        json={"role": "member"},
    )
    assert internal_membership.status_code == 200
    assert {
        item["user_id"]: item["role"]
        for item in client.get(
            f"/api/v1/groups/{member_group.json()['group_id']}/members",
            headers=_auth(admin_token),
        ).json()["items"]
    }[created_user["user_id"]] == "member"

    hub, _ = _create_hub(client, admin_token)
    device = client.post(
        "/api/v1/devices/",
        headers=_auth(admin_token),
        json={
            "node_type": "ear",
            "hub_id": hub["hub_id"],
            "owner_type": "user",
            "owner_id": created_user["user_id"],
        },
    )
    assert device.status_code == 201
    device_view = client.get(
        f"/api/v1/devices/{device.json()['device_id']}",
        headers=_auth(admin_token),
    ).json()
    assert device_view["owner_type"] == "user"
    assert device_view["owner_id"] == created_user["user_id"]
    searched_internal = client.get(
        "/api/v1/users",
        params={"search": "New Member"},
        headers=_auth(admin_token),
    ).json()
    assert searched_internal["pagination"]["total_count"] == 1
    assert searched_internal["items"][0]["user_id"] == created_user["user_id"]

    linked = client.post(
        f"/api/v1/users/{created_user['user_id']}/identities",
        headers=_auth(admin_token),
        json={"provider": "github", "provider_subject": "123456"},
    )
    assert linked.status_code == 200
    assert linked.json()["external_identities"][0]["provider_subject"] == "123456"
    identity_id = linked.json()["external_identities"][0]["identity_id"]

    disabled_identity = client.put(
        f"/api/v1/users/{created_user['user_id']}/identities/{identity_id}/status",
        headers=_auth(admin_token),
        json={"status": "disabled"},
    )
    assert disabled_identity.status_code == 200
    assert disabled_identity.json()["external_identities"][0]["status"] == "disabled"

    assert client.put(
        f"/api/v1/users/{created_user['user_id']}/status",
        headers=_auth(admin_token),
        json={"status": "disabled"},
    ).json()["status"] == "disabled"
    assert client.put(
        f"/api/v1/users/{created_user['user_id']}/status",
        headers=_auth(admin_token),
        json={"status": "active"},
    ).json()["status"] == "active"
    assert client.put(
        f"/api/v1/users/{member['user_id']}/status",
        headers=_auth(member_token),
        json={"status": "disabled"},
    ).status_code == 403
    assert client.put(
        f"/api/v1/users/{admin['user_id']}/status",
        headers=_auth(admin_token),
        json={"status": "disabled"},
    ).status_code == 409
    assert client.get("/api/v1/users", headers=_auth(other_token)).json()[
        "pagination"
    ]["total_count"] == 1


def test_member_created_group_is_owned_and_admin_can_manage_members(client):
    admin_token, _ = _login(
        client, "test-admin", "secure-test-admin-password"
    )
    member_token, member = _login(
        client, "member-one", "secure-test-member-one-password"
    )
    _, other = _login(client, "member-two", "secure-test-member-two-password")

    created = client.post(
        "/api/v1/groups",
        headers=_auth(member_token),
        json={"name": "Member-created group"},
    )
    assert created.status_code == 201
    group = created.json()
    assert group["created_by_user_id"] == member["user_id"]
    assert group["member_count"] == 1
    own_members = client.get(
        f"/api/v1/groups/{group['group_id']}/members",
        headers=_auth(member_token),
    )
    assert own_members.status_code == 200, own_members.text
    assert own_members.json()["items"] == [
        {
            "user_id": member["user_id"],
            "display_name": member["display_name"],
            "role": "owner",
        }
    ]

    visible_groups = client.get(
        "/api/v1/groups", headers=_auth(member_token)
    ).json()
    assert group["group_id"] in {
        item["group_id"] for item in visible_groups["items"]
    }
    assert client.post(
        "/api/v1/groups",
        headers=_auth(member_token),
        json={"name": "Spoofed owner", "owner_user_id": other["user_id"]},
    ).status_code == 403

    member_url = f"/api/v1/groups/{group['group_id']}/members/{other['user_id']}"
    assert client.put(
        member_url,
        headers=_auth(member_token),
        json={"role": "member"},
    ).status_code == 403
    assert client.delete(
        member_url, headers=_auth(member_token)
    ).status_code == 403
    assert client.put(
        f"/api/v1/groups/{group['group_id']}/status",
        headers=_auth(member_token),
        json={"status": "disabled"},
    ).status_code == 403

    added = client.put(
        member_url,
        headers=_auth(admin_token),
        json={"role": "viewer"},
    )
    assert added.status_code == 200
    added_members = client.get(
        f"/api/v1/groups/{group['group_id']}/members",
        headers=_auth(admin_token),
    ).json()["items"]
    assert {item["user_id"]: item["role"] for item in added_members} == {
        member["user_id"]: "owner",
        other["user_id"]: "viewer",
    }

    saved = client.put(
        member_url,
        headers=_auth(admin_token),
        json={"role": "member"},
    )
    assert saved.status_code == 200
    saved_members = client.get(
        f"/api/v1/groups/{group['group_id']}/members",
        headers=_auth(admin_token),
    ).json()["items"]
    assert {item["user_id"]: item["role"] for item in saved_members}[
        other["user_id"]
    ] == "member"
    removed = client.delete(member_url, headers=_auth(admin_token))
    assert removed.status_code == 200
    remaining_members = client.get(
        f"/api/v1/groups/{group['group_id']}/members",
        headers=_auth(admin_token),
    ).json()["items"]
    assert [item["user_id"] for item in remaining_members] == [
        member["user_id"]
    ]
    disabled = client.put(
        f"/api/v1/groups/{group['group_id']}/status",
        headers=_auth(admin_token),
        json={"status": "disabled"},
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled"


def test_directory_search_pagination_and_visibility_precede_totals(client):
    admin_token, admin = _login(
        client, "test-admin", "secure-test-admin-password"
    )
    member_token, member = _login(
        client, "member-one", "secure-test-member-one-password"
    )
    other_token, _ = _login(
        client, "member-two", "secure-test-member-two-password"
    )

    db = SessionLocal()
    try:
        scale_users = [
            User(
                username=f"scale-{index:04d}",
                display_name=f"Scale User {index:04d}",
                password_hash="scrypt$test-only",
                role="member",
                status="disabled" if index == 998 else "active",
            )
            for index in range(1000)
        ]
        db.add_all(scale_users)
        db.flush()
        membership_group = Group(
            name="Scale membership group",
            created_by_user_id=member["user_id"],
        )
        db.add(membership_group)
        db.flush()
        memberships = [
            GroupMembership(
                group_id=membership_group.group_id,
                user_id=member["user_id"],
                role="owner",
            )
        ]
        memberships.extend(
            GroupMembership(
                group_id=membership_group.group_id,
                user_id=user.user_id,
                role="member",
            )
            for user in scale_users[:45]
        )
        db.add_all(memberships)

        groups = [
            Group(
                name=f"Regional Search Group {index:03d}",
                status="disabled" if index == 104 else "active",
                created_by_user_id=admin["user_id"],
            )
            for index in range(105)
        ]
        db.add_all(groups)
        db.flush()
        db.add_all(
            GroupMembership(
                group_id=group.group_id,
                user_id=admin["user_id"],
                role="owner",
            )
            for group in groups
        )
        db.commit()
        membership_group_id = membership_group.group_id
    finally:
        db.close()

    first = client.get(
        "/api/v1/users?page=1&page_size=100&order=newest",
        headers=_auth(admin_token),
    )
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["pagination"]["total_count"] == 1003
    assert first_body["pagination"]["total_pages"] == 11
    assert len(first_body["items"]) == 100

    # A new insert after page one is excluded by the snapshot on subsequent pages.
    db = SessionLocal()
    try:
        db.add(
            User(
                username="post-snapshot-user",
                display_name="Post Snapshot User",
                password_hash="scrypt$test-only",
            )
        )
        db.commit()
    finally:
        db.close()
    user_ids = [item["user_id"] for item in first_body["items"]]
    for page in range(2, 12):
        response = client.get(
            "/api/v1/users",
            params={
                "page": page,
                "page_size": 100,
                "order": "newest",
                "snapshot_id": first_body["pagination"]["snapshot_id"],
            },
            headers=_auth(admin_token),
        )
        assert response.status_code == 200
        page_body = response.json()
        assert page_body["pagination"]["total_count"] == 1003
        user_ids.extend(item["user_id"] for item in page_body["items"])
    assert len(user_ids) == len(set(user_ids)) == 1003
    assert client.get(
        "/api/v1/users",
        params={"search": "scale user 0999", "status": "active", "role": "member"},
        headers=_auth(admin_token),
    ).json()["pagination"]["total_count"] == 1
    assert client.get(
        "/api/v1/users",
        params={"search": "scale user 0998", "status": "disabled"},
        headers=_auth(admin_token),
    ).json()["pagination"]["total_count"] == 1
    assert client.get(
        "/api/v1/users",
        params={
            "search": "Community Member 1",
            "status": "active",
            "exclude_group_id": membership_group_id,
        },
        headers=_auth(admin_token),
    ).json()["pagination"]["total_count"] == 0
    member_users_page_two = client.get(
        "/api/v1/users",
        params={"page": 2, "page_size": 1},
        headers=_auth(member_token),
    ).json()
    assert member_users_page_two["pagination"]["total_count"] == 1
    assert member_users_page_two["items"] == []
    assert client.get(
        "/api/v1/users",
        params={"exclude_group_id": membership_group_id},
        headers=_auth(member_token),
    ).status_code == 403
    assert client.get(
        "/api/v1/users?page_size=501",
        headers=_auth(admin_token),
    ).status_code == 422
    assert client.get(
        "/api/v1/groups?order=unsupported",
        headers=_auth(admin_token),
    ).status_code == 422

    groups_page = client.get(
        "/api/v1/groups?page=2&page_size=10&order=oldest",
        headers=_auth(admin_token),
    )
    assert groups_page.status_code == 200
    assert groups_page.json()["pagination"]["total_count"] == 107
    assert len(groups_page.json()["items"]) == 10
    assert client.get(
        "/api/v1/groups",
        params={"search": "Regional Search Group 104", "status": "disabled"},
        headers=_auth(admin_token),
    ).json()["pagination"]["total_count"] == 1
    group_first_page = client.get(
        "/api/v1/groups?page=1&page_size=20&order=oldest",
        headers=_auth(admin_token),
    ).json()
    db = SessionLocal()
    try:
        post_snapshot_group = Group(
            name="Post Snapshot Group",
            created_by_user_id=admin["user_id"],
        )
        db.add(post_snapshot_group)
        db.flush()
        db.add(
            GroupMembership(
                group_id=post_snapshot_group.group_id,
                user_id=admin["user_id"],
                role="owner",
            )
        )
        db.commit()
        post_snapshot_group_id = post_snapshot_group.group_id
    finally:
        db.close()
    group_ids = [item["group_id"] for item in group_first_page["items"]]
    for page in range(2, 7):
        response = client.get(
            "/api/v1/groups",
            params={
                "page": page,
                "page_size": 20,
                "order": "oldest",
                "snapshot_id": group_first_page["pagination"]["snapshot_id"],
            },
            headers=_auth(admin_token),
        )
        assert response.status_code == 200
        assert response.json()["pagination"]["total_count"] == 107
        group_ids.extend(item["group_id"] for item in response.json()["items"])
    assert len(group_ids) == len(set(group_ids)) == 107
    assert post_snapshot_group_id not in group_ids
    member_groups = client.get(
        "/api/v1/groups?page_size=10", headers=_auth(member_token)
    ).json()
    assert member_groups["pagination"]["total_count"] == 2
    assert client.get(
        "/api/v1/groups?page=3&page_size=1",
        headers=_auth(member_token),
    ).json()["items"] == []
    member_group_list = client.get(
        f"/api/v1/groups/{membership_group_id}/members",
        params={"page": 1, "page_size": 20},
        headers=_auth(member_token),
    )
    assert member_group_list.status_code == 200, member_group_list.text
    assert member_group_list.json()["pagination"]["total_count"] == 46

    member_first = client.get(
        f"/api/v1/groups/{membership_group_id}/members",
        params={"page": 1, "page_size": 20},
        headers=_auth(admin_token),
    ).json()
    member_second = client.get(
        f"/api/v1/groups/{membership_group_id}/members",
        params={
            "page": 2,
            "page_size": 20,
            "snapshot_id": member_first["pagination"]["snapshot_id"],
        },
        headers=_auth(admin_token),
    ).json()
    assert len(member_first["items"]) == len(member_second["items"]) == 20
    assert not {
        item["user_id"] for item in member_first["items"]
    }.intersection(item["user_id"] for item in member_second["items"])
    assert client.get(
        f"/api/v1/groups/{membership_group_id}/members",
        params={"search": "Scale User 0044", "role": "member"},
        headers=_auth(admin_token),
    ).json()["pagination"]["total_count"] == 1
    assert client.get(
        f"/api/v1/groups/{membership_group_id}/members",
        headers=_auth(other_token),
    ).status_code == 404


def test_individual_group_ownership_and_reference_visibility(client):
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    member_token, member = _login(
        client, "member-one", "secure-test-member-one-password"
    )
    other_token, _ = _login(client, "member-two", "secure-test-member-two-password")
    hub, _ = _create_hub(client, admin_token)
    group = client.get("/api/v1/groups", headers=_auth(member_token)).json()["items"][0]

    denied = client.post("/api/v1/devices/", headers=_auth(member_token), json={
        "node_type": "ear", "hub_id": hub["hub_id"], "owner_type": "user", "owner_id": member["user_id"],
    })
    assert denied.status_code == 403
    assert client.get("/api/v1/registration-requests", headers=_auth(admin_token)).json() == []

    individual = client.post(
        "/api/v1/devices/",
        headers=_auth(admin_token),
        json={
            "node_type": "ear",
            "hub_id": hub["hub_id"],
            "owner_type": "user",
            "owner_id": member["user_id"],
            "member_reference_url": "https://member.example.test/device",
            "admin_reference_url": "https://admin.example.test/device",
        },
    )
    assert individual.status_code == 201
    group_device = client.post(
        "/api/v1/devices/",
        headers=_auth(admin_token),
        json={
            "node_type": "ear",
            "hub_id": hub["hub_id"],
            "owner_type": "group",
            "owner_id": group["group_id"],
        },
    )
    assert group_device.status_code == 201

    visible = client.get("/api/v1/devices/", headers=_auth(member_token)).json()["items"]
    assert {item["device_id"] for item in visible} == {
        individual.json()["device_id"],
        group_device.json()["device_id"],
    }
    individual_view = client.get(
        f"/api/v1/devices/{individual.json()['device_id']}", headers=_auth(member_token)
    ).json()
    assert individual_view["member_reference_url"] == "https://member.example.test/device"
    assert "admin_reference_url" not in individual_view
    denied = client.get(
        f"/api/v1/devices/{individual.json()['device_id']}", headers=_auth(other_token)
    )
    assert denied.status_code == 403

    group_edit = client.put(
        f"/api/v1/devices/{group_device.json()['device_id']}/metadata",
        headers=_auth(member_token),
        json={"regional_labels": ["shared-space"]},
    )
    assert group_edit.status_code == 200
    denied_transfer = client.put(
        f"/api/v1/devices/{individual.json()['device_id']}/metadata",
        headers=_auth(member_token),
        json={"owner_type": "user", "owner_id": "not-an-owner"},
    )
    assert denied_transfer.status_code == 403
    denied_admin_reference = client.put(
        f"/api/v1/devices/{individual.json()['device_id']}/metadata",
        headers=_auth(member_token),
        json={"admin_reference_url": "https://new-admin.example.test"},
    )
    assert denied_admin_reference.status_code == 403
    denied_hub_reassignment = client.put(
        f"/api/v1/devices/{individual.json()['device_id']}/metadata",
        headers=_auth(member_token),
        json={"hub_id": "unregistered-hub"},
    )
    assert denied_hub_reassignment.status_code == 403

    admin_view = client.get(
        f"/api/v1/devices/{individual.json()['device_id']}", headers=_auth(admin_token)
    ).json()
    assert admin_view["admin_reference_url"] == "https://admin.example.test/device"


def test_hub_sync_registration_ack_retries_and_revision_conflicts(client):
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    member_token, member = _login(
        client, "member-one", "secure-test-member-one-password"
    )
    hub, hub_credential = _create_hub(client, admin_token)
    registration = client.post(
        "/api/v1/devices/",
        headers=_auth(admin_token),
        json={
            "node_type": "ear",
            "hub_id": hub["hub_id"],
            "owner_type": "user",
            "owner_id": member["user_id"],
        },
    ).json()
    initial = client.get(
        f"/api/v1/devices/{registration['device_id']}", headers=_auth(member_token)
    ).json()
    assert initial["sync_state"] == "unobserved"
    assert initial["status"] == "unknown"

    batch_id = str(uuid4())
    body = {
        "protocol_version": 1,
        "batch_id": batch_id,
        "full_snapshot": True,
        "acknowledgments": [{
            "request_id": registration["request_id"],
            "outcome": "accepted",
            "local_device_id": "ear-local-001",
        }],
        "devices": [{
            "local_device_id": "ear-local-001",
            "source_revision": 1,
            "source_updated_at": "2025-01-01T00:00:00Z",
            "node_type": "ear",
            "local_status": "online",
            "health": "healthy",
            "availability": "available",
            "lifecycle_state": "active",
            "provisioning_state": "active",
            "firmware_version": "1.2.3",
            "last_seen_at": "2025-01-01T00:00:00Z",
            "installation": {"latitude": 59.3, "longitude": 18.0},
        }],
    }
    result = client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(hub_credential),
        json=body,
    )
    assert result.status_code == 200
    assert result.json()["results"][0]["result"] == "updated"
    assert result.json()["registration_requests"] == []
    assert client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(hub_credential),
        json=body,
    ).json()["results"] == [{"batch_id": batch_id, "result": "duplicate"}]

    modified_retry = {**body, "devices": []}
    assert client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(hub_credential),
        json=modified_retry,
    ).status_code == 409

    revision_two = {
        **body,
        "batch_id": str(uuid4()),
        "acknowledgments": [],
        "devices": [{
            **body["devices"][0],
            "source_revision": 2,
            "source_updated_at": "2025-01-02T00:00:00Z",
        }],
    }
    assert client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(hub_credential),
        json=revision_two,
    ).json()["results"][0]["result"] == "updated"
    stale = {
        **body,
        "batch_id": str(uuid4()),
        "acknowledgments": [],
        "devices": [body["devices"][0]],
    }
    assert client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(hub_credential),
        json=stale,
    ).json()["results"][0]["result"] == "stale_revision"

    conflict = {
        **revision_two,
        "batch_id": str(uuid4()),
        "devices": [{**revision_two["devices"][0], "local_status": "offline"}],
    }
    assert client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync",
        headers=_auth(hub_credential),
        json=conflict,
    ).status_code == 409

    device = client.get(
        f"/api/v1/devices/{registration['device_id']}", headers=_auth(member_token)
    ).json()
    assert device["availability"] == "available"
    assert device["registration_state"] == "registered"
    assert device["hub_id"] == hub["hub_id"]
    db = SessionLocal()
    try:
        stored_device = db.get(Device, registration["device_id"])
        stored_device.last_confirmed_at = datetime.now(UTC) - timedelta(seconds=60)
        db.commit()
    finally:
        db.close()
    stale_device = client.get(
        f"/api/v1/devices/{registration['device_id']}", headers=_auth(member_token)
    ).json()
    assert stale_device["sync_state"] == "stale"
    assert stale_device["status"] == "online"


def test_hub_credentials_and_opa_failure_deny(client, monkeypatch):
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    hub, credential = _create_hub(client, admin_token)
    url = f"/api/v1/local-hubs/{hub['hub_id']}/sync"
    payload = {"protocol_version": 1, "batch_id": str(uuid4())}
    assert client.post(url, json=payload).status_code == 401
    assert client.post(url, headers=_auth("wrong-token"), json=payload).status_code == 401
    assert client.post(url, headers=_auth(credential), json=payload).status_code == 200

    def opa_unavailable(*_args, **_kwargs):
        raise HTTPException(status_code=503, detail="Regional authorization unavailable")

    monkeypatch.setattr(api, "_policy_decision", opa_unavailable)
    assert client.get("/api/v1/local-hubs", headers=_auth(admin_token)).status_code == 503


def test_local_hub_enrollment_starts_without_a_device_route(client):
    token, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, _ = _login(client, "member-one", "secure-test-member-one-password")
    rejected = client.post(
        "/api/v1/local-hubs",
        headers=_auth(token),
        json={
            "hub_id": "manual-route",
            "name": "Manual",
            "https_url": "https://hub.example.test",
            "mqtt_host": "mqtt.example.test",
            "mqtt_port": 8883,
            "mqtt_use_tls": True,
        },
    )
    assert rejected.status_code == 422

    created = client.post(
        "/api/v1/local-hubs",
        headers=_auth(token),
        json={"hub_id": "empty-route", "name": "Empty route"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["https_url"] is None
    assert body["mqtt_host"] is None
    assert body["mqtt_port"] is None
    assert body["mqtt_endpoint"] is None
    assert body["mqtt_use_tls"] is None
    assert body["mqtt_profile"] == "external"
    assert body["configuration_source"] == "Local Hub"
    assert body["route_state"] == "not_configured"
    assert body["route_verified_at"] is None
    assert body["last_sync_at"] is None
    assert "hub.local" not in created.text
    assert client.post(
        "/api/v1/local-hubs/empty-route/device-route/refresh", headers=_auth(member),
    ).status_code == 403


def test_device_pages_apply_visibility_filters_and_snapshot_before_counting(client):
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    token, member = _login(client, "member-one", "secure-test-member-one-password")
    _, other = _login(client, "member-two", "secure-test-member-two-password")
    hub, _ = _create_hub(client, admin_token)
    headers = _auth(token)

    def register(name, owner, family="ear"):
        response = client.post(
            "/api/v1/devices/",
            headers=_auth(admin_token),
            json={
                "hub_id": hub["hub_id"], "owner_type": "user", "owner_id": owner,
                "node_type": family, "display_name": name, "regional_labels": ["floor %1"],
            },
        )
        assert response.status_code == 201
        return response.json()["device_id"]

    first = register("West hall", member["user_id"])
    register("Hidden hall", other["user_id"])
    second = register("East hall", member["user_id"])
    register("Hall speaker", member["user_id"], "output")
    filters = {
        "search": "hall", "node_type": "ear", "status": "unknown",
        "lifecycle_state": "unknown", "hub_id": hub["hub_id"], "page_size": 1,
        "order": "oldest",
    }

    page = client.get("/api/v1/devices/", headers=headers, params=filters).json()
    assert page["pagination"]["total_count"] == 2
    assert page["pagination"]["total_pages"] == 2
    assert [item["device_id"] for item in page["items"]] == [first]
    assert page["items"][0]["display_name"] == "West hall"
    assert page["items"][0]["owner_name"] == member["display_name"]

    later = register("New hall", member["user_id"])
    next_page = client.get(
        "/api/v1/devices/",
        headers=headers,
        params={**filters, "snapshot_id": page["pagination"]["snapshot_id"], "page": 2},
    ).json()
    assert next_page["pagination"]["total_count"] == 2
    assert [item["device_id"] for item in next_page["items"]] == [second]
    refreshed = client.get(
        "/api/v1/devices/", headers=headers, params={**filters, "order": "newest"}
    ).json()
    assert refreshed["pagination"]["total_count"] == 3
    assert refreshed["items"][0]["device_id"] == later

    owner_search = client.get(
        "/api/v1/devices/",
        headers=headers,
        params={"search": member["display_name"], "owner_id": member["user_id"]},
    ).json()
    assert owner_search["pagination"]["total_count"] == 4
    escaped = client.get("/api/v1/devices/", headers=headers, params={"search": "%1"}).json()
    assert escaped["pagination"]["total_count"] == 4
    assert client.get(
        "/api/v1/devices/", headers=headers, params={"search": "floor _1"}
    ).json()["pagination"]["total_count"] == 0


def test_device_transfer_preserves_metadata_and_usb_identity(client):
    admin_token, _ = _login(client, "test-admin", "secure-test-admin-password")
    token, member = _login(client, "member-one", "secure-test-member-one-password")
    other_token, other = _login(client, "member-two", "secure-test-member-two-password")
    hub, credential = _create_hub(client, admin_token)
    headers = _auth(token)
    group = client.post("/api/v1/groups", headers=headers, json={"name": "Field team"}).json()
    group_id = group["group_id"]
    assignment = client.put(
        f"/api/v1/groups/{group_id}/members/{other['user_id']}",
        headers=_auth(admin_token),
        json={"role": "viewer"},
    )
    assert assignment.status_code == 200

    fields = {
        "hub_id": hub["hub_id"], "owner_type": "user", "owner_id": member["user_id"],
        "node_type": "ear", "chip_mac": "aabbccddeeff", "regional_labels": ["home", "work"],
        "member_reference_url": "https://member.example.test/",
        "admin_reference_url": "https://admin.example.test/",
    }
    identity_path = f"/api/v1/devices/usb-identity/{fields['chip_mac']}"
    assert client.get(identity_path, headers=headers).status_code == 204
    response = client.post("/api/v1/devices/", headers=_auth(admin_token), json=fields)
    assert response.status_code == 201
    request = response.json()
    device_path = f"/api/v1/devices/{request['device_id']}"
    assert client.post("/api/v1/devices/", headers=_auth(admin_token), json=fields).status_code == 409
    assert client.get(identity_path, headers=_auth(other_token)).status_code == 403
    assert client.get(identity_path, headers=headers).json()["request_id"] == request["request_id"]

    transfer = client.put(
        f"{device_path}/metadata", headers=headers,
        json={"owner_type": "group", "owner_id": group_id},
    )
    assert transfer.status_code == 200
    device = transfer.json()
    assert device["owner_name"] == "Field team"
    assert device["regional_labels"] == ["home", "work"]
    assert device["member_reference_url"] == fields["member_reference_url"]
    assert "admin_reference_url" not in device
    current, previous = device["assignment_history"]
    assert current["owner_id"] == group_id
    assert current["valid_to"] is None
    assert previous["owner_id"] == member["user_id"]
    assert previous["valid_to"] == current["valid_from"]
    assert client.get(device_path, headers=_auth(admin_token)).json()[
        "admin_reference_url"
    ] == fields["admin_reference_url"]

    viewer_headers = _auth(other_token)
    listed = client.get("/api/v1/devices/", headers=viewer_headers).json()
    assert listed["pagination"]["total_count"] == 1
    assert listed["items"][0]["device_id"] == request["device_id"]
    viewer_device = client.get(device_path, headers=viewer_headers).json()
    assert not viewer_device["can_manage"]
    assert viewer_device["member_reference_url"] == fields["member_reference_url"]
    assert client.get(identity_path, headers=viewer_headers).status_code == 403
    assert client.put(
        f"{device_path}/metadata", headers=viewer_headers, json={"regional_labels": []},
    ).status_code == 403
    assert client.get("/api/v1/groups", headers=viewer_headers, params={
        "editable_only": "true", "search": "Field team",
    }).json()["pagination"]["total_count"] == 0

    assert client.put(
        f"{device_path}/metadata", headers=headers, json={"admin_reference_url": None},
    ).status_code == 403
    repeat = client.put(
        f"{device_path}/metadata", headers=headers,
        json={"owner_type": "group", "owner_id": group_id, "member_reference_url": None},
    ).json()
    assert repeat["assignment_history"] == device["assignment_history"]
    assert repeat["member_reference_url"] is None

    sync = client.post(
        f"/api/v1/local-hubs/{hub['hub_id']}/sync", headers=_auth(credential),
        json={"batch_id": str(uuid4()), "protocol_version": 1},
    )
    assert sync.status_code == 200
    assert sync.json()["registration_requests"][0]["chip_mac"] == fields["chip_mac"]

def test_regional_collections_share_the_local_pagination_parameters(client):
    specification = client.get("/openapi.json").json()["paths"]
    parameters = []
    for path in ("/api/v1/users", "/api/v1/groups", "/api/v1/devices/"):
        parameters.append({
            parameter["name"]: parameter["schema"]
            for parameter in specification[path]["get"]["parameters"]
            if parameter["name"] in {"page", "page_size", "order", "snapshot_id"}
        })
    assert parameters[0] == parameters[1] == parameters[2]
    assert parameters[0]["page"]["default"] == 1
    assert parameters[0]["page_size"]["default"] == 200
    assert parameters[0]["page_size"]["maximum"] == 500
    assert parameters[0]["order"]["enum"] == ["newest", "oldest"]


def test_publisher_reads_only_its_revision_state_and_preserves_names(client):
    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, _ = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin)
    other_hub = client.post(
        "/api/v1/local-hubs",
        headers=_auth(admin),
        json={"hub_id": "other-hub", "name": "Other Local Hub"},
    ).json()
    path = f"/api/v1/local-hubs/{hub['hub_id']}/sync"
    other_path = "/api/v1/local-hubs/other-hub/sync"
    headers = _auth(credential)
    projection = {
        "local_device_id": "EAR-123456",
        "display_name": "EAR-123456",
        "source_revision": 1,
        "source_updated_at": "2026-11-28T10:00:00Z",
        "node_type": "ear",
        "local_status": "unknown",
        "health": "unknown",
        "availability": "unobserved",
        "lifecycle_state": "active",
        "provisioning_state": "pending",
        "availability_windows": {
            "24h": {"percent": 90.2, "state_summary": "degraded", "score_ready": True},
        },
    }
    assert client.get(path, headers=_auth(admin)).status_code == 401
    assert client.get(other_path, headers=headers).status_code == 401
    for target, token in ((path, credential), (other_path, other_hub["api_credential"])):
        result = client.post(
            target, headers=_auth(token),
            json={"batch_id": str(uuid4()), "devices": [projection]},
        )
        assert result.status_code == 200

    baseline = client.get(path, headers=headers, params={"page_size": 1}).json()
    assert baseline["pagination"]["total_count"] == 1
    assert baseline["items"][0]["local_device_id"] == "EAR-123456"
    assert baseline["items"][0]["availability_windows"] == projection["availability_windows"]
    assert "owner_id" not in baseline["items"][0]
    assert client.get("/api/v1/devices/", headers=_auth(member)).json()["items"] == []

    registered = client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"]
    assert len(registered) == 2
    assert {item["display_name"] for item in registered} == {"EAR-123456"}
    assert {item["hub_id"] for item in registered} == {hub["hub_id"], "other-hub"}
    primary = next(item for item in registered if item["hub_id"] == hub["hub_id"])
    confirmation = client.post(path, headers=headers, json={
        "batch_id": str(uuid4()),
        "confirmations": [{
            "local_device_id": "EAR-123456", "source_revision": 1,
            "confirmed_at": "2026-11-28T10:01:00Z",
        }],
    })
    assert confirmation.json()["results"] == [
        {"local_device_id": "EAR-123456", "result": "confirmed"},
    ]
    detail = client.get(f"/api/v1/devices/{primary['device_id']}", headers=_auth(admin)).json()
    assert detail["last_confirmed_at"] >= primary["last_confirmed_at"]
    assert detail["source_revision"] == 1
    hubs = client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
    assert next(item for item in hubs if item["hub_id"] == hub["hub_id"])["last_sync_at"]


def test_hub_owner_projection_and_admin_removal(client):
    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, user = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin)
    group = client.post("/api/v1/groups", headers=_auth(member), json={"name": "Sync owner group"}).json()
    created = []
    for owner_type, owner_id in [("user", user["user_id"])] * 2 + [("group", group["group_id"])]:
        registration = client.post("/api/v1/devices/", headers=_auth(admin), json={
            "node_type": "ear", "hub_id": hub["hub_id"], "owner_type": owner_type, "owner_id": owner_id,
        })
        assert registration.status_code == 201
        created.append(registration.json()["device_id"])
    path = f"/api/v1/local-hubs/{hub['hub_id']}/owners"
    for kind, identity_id in (("user", user["user_id"]), ("group", group["group_id"])):
        body = client.get(path, headers=_auth(credential), params={"owner_type": kind}).json()
        assert body["pagination"]["total_count"] == 1
        assert body["items"][0]["identity_id"] == identity_id
        assert body["items"][0]["identity_source"] == "regional"
        assert set(body["items"][0]) == {
            "identity_id", "identity_type", "identity_source", "display_name", "regional_hub_id", "status",
        }
    assert client.get(path, headers=_auth(admin), params={"owner_type": "user"}).status_code == 401
    assert client.get(
        "/api/v1/local-hubs/another-hub/owners", headers=_auth(credential), params={"owner_type": "user"},
    ).status_code == 401
    for device_id in created[:2]:
        route = f"/api/v1/devices/{device_id}"
        assert client.delete(route, headers=_auth(member)).status_code == 403
        assert client.delete(route, headers=_auth(admin)).status_code == 204
        assert client.get(route, headers=_auth(admin)).status_code == 404
    assert not client.get(path, headers=_auth(credential), params={"owner_type": "user"}).json()["items"]
    assert len(client.get("/api/v1/registration-requests", headers=_auth(admin)).json()) == 1


def test_usb_registration_recovers_local_id_and_reconciles_published_device(client, monkeypatch):
    from app.local_hub_client import LocalHubConnectionError

    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, user = _login(client, "member-one", "secure-test-member-one-password")
    other, other_user = _login(client, "member-two", "secure-test-member-two-password")
    hub, hub_credential = _create_hub(client, admin)
    calls = []
    local_records = {}

    class Local:
        def __init__(self, hub_id):
            assert hub_id == hub["hub_id"]

        def verify(self):
            return {"verified": True}

        def external_device_route(self):
            return {
                "https_url": "https://hub.example.test",
                "mqtt_host": "mqtt.example.test",
                "mqtt_port": 8883,
                "mqtt_use_tls": True,
            }

        def request(self, path, *, method="GET", body=None, idempotency_key=None):
            calls.append((path, method, body, idempotency_key))
            if path.startswith("/api/v1/nodes/by-chip-mac/"):
                chip = path.rsplit("/", 1)[-1]
                for node in local_records.values():
                    if node["chip_mac"] == chip:
                        return node
                raise LocalHubConnectionError("Not found", 404)
            if path == "/api/v1/identity-sync/owners":
                assert len(body["items"]) == 1
                return {"created": 1}
            assert path == "/api/v1/nodes" and idempotency_key and method == "POST"
            assert body["management_source"] == "regional"
            node = local_records.setdefault(idempotency_key, {
                **body, "node_id": f"EAR-{len(local_records) + 1:03}",
                "regional_hub_id": api.settings.hub_id,
                "lifecycle_state": "active", "provisioning_state": "pending",
            })
            return {**node, "bootstrap_token": "fixture-bootstrap"}

    monkeypatch.setattr(api, "LocalHubClient", Local)
    monkeypatch.setattr(api.firmware_catalog, "get_entry", lambda *args, **kwargs: object())
    monkeypatch.setattr(api.firmware_catalog, "public_entry", lambda *args: {
        "platform": "esp32s3", "node_type": "ear", "firmware_version": "1.0", "hardware_revision": "generic",
    })
    fields = {
        "attempt_id": str(uuid4()), "hub_id": hub["hub_id"], "node_type": "ear",
        "owner_type": "user", "owner_id": user["user_id"], "chip_mac": "001122aabbcc",
        "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
    }
    url = "/api/v1/devices/usb-registration"
    lookup = f"/api/v1/local-hubs/{hub['hub_id']}/usb-identity/{fields['chip_mac']}"
    assert client.post(url, headers=_auth(other), json=fields).status_code == 403
    assert not calls
    assert client.get(lookup, headers=_auth(member)).json() == {"mode": "new"}

    original_owner = api._owner

    def fail_mapping(*args):
        raise HTTPException(status_code=409, detail="Simulated Regional mapping failure")

    monkeypatch.setattr(api, "_owner", fail_mapping)
    failure = client.post(url, headers=_auth(member), json=fields)
    assert failure.status_code == 409
    assert "fixture-bootstrap" not in failure.text
    assert len(local_records) == 1
    monkeypatch.setattr(api, "_owner", original_owner)
    assert client.get(lookup, headers=_auth(member)).json()["mode"] == "recover"
    assert client.get(lookup, headers=_auth(other)).json() == {"mode": "blocked"}

    sync_path = f"/api/v1/local-hubs/{hub['hub_id']}/sync"
    projected = {
        "local_device_id": "EAR-001", "display_name": "EAR-001", "node_type": "ear",
        "source_revision": 1, "source_updated_at": "2026-11-29T10:00:00Z",
        "local_status": "unknown", "health": "unknown", "availability": "unobserved",
        "lifecycle_state": "active", "provisioning_state": "pending",
    }
    assert client.post(sync_path, headers=_auth(hub_credential), json={
        "batch_id": str(uuid4()), "devices": [projected],
    }).status_code == 200
    published = client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"][0]
    assert published["owner_id"] is None
    success = client.post(url, headers=_auth(member), json=fields)
    assert success.status_code == 201, success.text
    assert success.headers["Cache-Control"] == "no-store"
    registration = success.json()
    assert registration["device_id"] == published["device_id"]
    assert registration["local_device_id"] == registration["display_name"] == "EAR-001"
    assert registration["bootstrap_token"] == "fixture-bootstrap"
    assert registration["provisioning"] == {
        "hub_id": hub["hub_id"],
        "hub_url": "https://hub.example.test",
        "mqtt_profile": "external",
        "mqtt_host": "mqtt.example.test",
        "mqtt_port": 8883,
    }
    cached = next(item for item in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                  if item["hub_id"] == hub["hub_id"])
    assert cached["route_state"] == "verified"
    assert cached["https_url"] == "https://hub.example.test"
    assert cached["last_sync_at"]
    assert len(local_records) == 1
    assert client.post(url, headers=_auth(other), json={**fields, "owner_id": other_user["user_id"]}).status_code == 409
    assert client.post(sync_path, headers=_auth(hub_credential), json={
        "batch_id": str(uuid4()), "devices": [{**projected, "source_revision": 2}],
    }).status_code == 200
    devices = client.get("/api/v1/devices/", headers=_auth(member)).json()["items"]
    assert len(devices) == 1 and devices[0]["owner_id"] == user["user_id"]

    group = client.post("/api/v1/groups", headers=_auth(member), json={"name": "Registration Group"}).json()
    group_id = group["group_id"]
    group_result = client.post(url, headers=_auth(member), json={
        **fields, "attempt_id": str(uuid4()), "chip_mac": "001122aabbdd",
        "owner_type": "group", "owner_id": group_id,
    })
    assert group_result.status_code == 201
    assert group_result.json()["local_device_id"] == "EAR-002"
    assert any(call[2] and call[2].get("items", [{}])[0].get("identity_id") == group_id for call in calls)
    old_chip = "001122aabbee"
    local_records["imported"] = {
        "chip_mac": old_chip, "node_id": "EAR-OLD", "node_type": "ear", "lifecycle_state": "deactivated",
        "provisioning_state": "active", "management_source": "regional", "regional_hub_id": api.settings.hub_id,
    }
    assert client.post(sync_path, headers=_auth(hub_credential), json={
        "batch_id": str(uuid4()),
        "devices": [{**projected, "local_device_id": "EAR-OLD", "lifecycle_state": "deactivated"}],
    }).status_code == 200
    imported = next(item for item in client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"]
                    if item["local_device_id"] == "EAR-OLD")
    assert client.put(
        f"/api/v1/devices/{imported['device_id']}/metadata", headers=_auth(admin),
        json={"owner_type": "user", "owner_id": user["user_id"]},
    ).status_code == 200
    old_lookup = f"/api/v1/local-hubs/{hub['hub_id']}/usb-identity/{old_chip}"
    assert client.get(old_lookup, headers=_auth(member)).json() == {
        "mode": "replace", "local_device_id": "EAR-OLD",
    }
    assert client.get(old_lookup, headers=_auth(other)).json() == {"mode": "blocked"}


def test_usb_registration_checks_deleted_identity_and_cross_hub_conflicts(client, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from app.local_hub_client import LocalHubConnectionError

    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, user = _login(client, "member-one", "secure-test-member-one-password")
    hub_result = client.post("/api/v1/local-hubs", headers=_auth(admin), json={
        "hub_id": "local-01", "name": "sth-hub-01",
    })
    assert hub_result.status_code == 201
    hub, _ = _create_hub(client, admin)
    chip = "f85b1b92901c"
    reported = {"reported_node_id": "EAR-005", "reported_hub_id": "local-01"}
    lookup = f"/api/v1/local-hubs/local-01/usb-identity/{chip}"
    cross_lookup = f"/api/v1/local-hubs/{hub['hub_id']}/usb-identity/{chip}"
    calls = []
    known = {"local-01": {}, hub["hub_id"]: {}}
    errors = {}

    class Local:
        def __init__(self, hub_id):
            assert hub_id in known
            self.hub_id = hub_id

        def verify(self):
            calls.append((self.hub_id, "verify", ""))
            if self.hub_id in errors:
                raise errors[self.hub_id]

        def external_device_route(self):
            return {
                "https_url": f"https://{self.hub_id}.example.test",
                "mqtt_host": f"{self.hub_id}.example.test",
                "mqtt_port": 8883,
                "mqtt_use_tls": True,
            }

        def request(self, path, *, method="GET", body=None, idempotency_key=None):
            calls.append((self.hub_id, method, path))
            if method == "GET":
                parsed = urlsplit(path)
                assert parsed.path.startswith("/api/v1/nodes/by-chip-mac/")
                records = known[self.hub_id]
                by_mac = records.get(parsed.path.rsplit("/", 1)[-1])
                if parsed.query:
                    node_id = parse_qs(parsed.query)["reported_node_id"][0]
                    return {"by_mac": by_mac, "by_reported_id": records.get(node_id)}
                if by_mac:
                    return by_mac
                raise LocalHubConnectionError("unknown chip MAC", 404)
            assert body.get("replaces_node_id") is None
            if path == "/api/v1/identity-sync/owners":
                return {}
            assert path == "/api/v1/nodes" and idempotency_key
            return {"node_id": "EAR-006", "bootstrap_token": "synthetic", "provisioning_state": "pending"}

    monkeypatch.setattr(api, "LocalHubClient", Local)
    monkeypatch.setattr(api.firmware_catalog, "get_entry", lambda *args, **kwargs: object())
    monkeypatch.setattr(api.firmware_catalog, "public_entry", lambda *args: {
        "platform": "esp32s3", "node_type": "ear", "firmware_version": "1.0", "hardware_revision": "generic",
    })
    expected = {"mode": "missing", "previous_hub_name": "sth-hub-01"}
    assert client.get(lookup, headers=_auth(member), params=reported).json() == expected
    calls.clear()
    assert client.get(cross_lookup, headers=_auth(member), params=reported).json() == expected
    assert {hub_id for hub_id, method, _ in calls if method == "GET"} == {"local-01", hub["hub_id"]}

    known["local-01"]["EAR-005"] = {"node_id": "EAR-005"}
    blocked = client.get(cross_lookup, headers=_auth(member), params=reported)
    assert blocked.json() == {
        "mode": "blocked", "local_device_id": "EAR-005", "management_hub_name": "sth-hub-01",
    }
    assert client.get(lookup, headers=_auth(member), params=reported).json() == blocked.json()
    known["local-01"].clear()

    unknown = client.get(cross_lookup, headers=_auth(member), params={**reported, "reported_hub_id": "unknown"})
    assert unknown.json() == {"mode": "unknown", "reported_hub_id": "unknown"}
    for error, message in (
        (LocalHubConnectionError("unreachable"), "Try again"),
        (LocalHubConnectionError("TLS verification failed for local-01"), "secure connection"),
        (LocalHubConnectionError("access denied", 403), "denied"),
    ):
        errors["local-01"] = error
        failure = client.get(cross_lookup, headers=_auth(member), params=reported)
        assert failure.status_code == 502 and message in failure.json()["detail"]
    errors.clear()

    fields = {
        **reported, "attempt_id": str(uuid4()), "hub_id": "local-01", "node_type": "ear",
        "owner_type": "user", "owner_id": user["user_id"], "chip_mac": chip,
        "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
    }
    url = "/api/v1/devices/usb-registration"
    assert client.post(url, headers=_auth(member), json=fields).status_code == 409
    confirmed = {**fields, "confirm_missing_identity": True}
    known["local-01"]["EAR-005"] = {"node_id": "EAR-005"}
    assert client.post(url, headers=_auth(member), json=confirmed).status_code == 409
    known["local-01"].clear()
    assert not any(method == "POST" for _, method, _ in calls)
    assert client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"] == []

    result = client.post(url, headers=_auth(member), json=confirmed)
    assert result.status_code == 201, result.text
    assert result.json()["local_device_id"] == "EAR-006"

    # A surviving Regional mapping is flagged even after Local deletes its record.
    assert client.get(lookup, headers=_auth(member), params=reported).json() == {"mode": "reconcile"}
    calls.clear()
    assert client.post(url, headers=_auth(member), json={
        **confirmed, "attempt_id": str(uuid4()),
    }).status_code == 409
    # A reported Local ID can also identify a surviving mapping with a different or absent MAC.
    assert client.get(lookup.replace(chip, "f85b1b92901d"), headers=_auth(member), params={
        **reported, "reported_node_id": "EAR-006",
    }).json() == {"mode": "reconcile"}
    assert not any(method == "POST" for _, method, _ in calls)
    devices = client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"]
    assert [device["device_id"] for device in devices] == [result.json()["device_id"]]


def test_hub_ownership_inventory_exports_history_and_detects_in_place_edits(client):
    admin, administrator = _login(client, "test-admin", "secure-test-admin-password")
    _, member = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin)
    prefix = f"/api/v1/local-hubs/{hub['hub_id']}"
    second = client.post("/api/v1/local-hubs", headers=_auth(admin), json={
        "hub_id": "local-02", "name": "Second Local Hub",
    }).json()
    created_group = client.post("/api/v1/groups", headers=_auth(admin), json={
        "name": "member-1g", "owner_user_id": administrator["user_id"],
    })
    assert created_group.status_code == 201, created_group.text
    group = created_group.json()

    def register(local_id, owner_id, target, token):
        request = client.post("/api/v1/devices/", headers=_auth(admin), json={
            "node_type": "ear", "hub_id": target["hub_id"], "owner_type": "user", "owner_id": owner_id,
        }).json()
        response = client.post(f"/api/v1/local-hubs/{target['hub_id']}/sync", headers=_auth(token), json={
            "batch_id": str(uuid4()), "acknowledgments": [{
                "request_id": request["request_id"], "local_device_id": local_id, "outcome": "accepted",
            }],
        })
        assert response.status_code == 200, response.text
        return request["device_id"]

    regional_id = register("EAR-006", member["user_id"], hub, credential)
    register("EAR-007", member["user_id"], hub, credential)
    register("EAR-006", member["user_id"], second, second["api_credential"])

    first = client.get(prefix + "/ownership", headers=_auth(credential), params={"page_size": 1}).json()
    original = first["items"][0]
    assert original["regional_device_id"] == regional_id
    assert original["revision"] == 2
    assert original["current_assignment_id"] == original["assignments"][0]["assignment_id"]
    assert first["pagination"]["total_count"] == 2
    assert client.get(prefix + "/ownership", headers=_auth(second["api_credential"])).status_code == 401
    assert client.get(prefix + "/ownership", headers=_auth(admin)).status_code == 401

    transferred = client.put(f"/api/v1/devices/{regional_id}/metadata", headers=_auth(admin), json={
        "owner_type": "group", "owner_id": group["group_id"],
    })
    assert transferred.status_code == 200, transferred.text
    after = client.get(prefix + "/ownership", headers=_auth(credential), params={
        "page": 1, "page_size": 1, "snapshot_id": first["pagination"]["snapshot_id"],
    }).json()
    assert after["ownership_snapshot"] != first["ownership_snapshot"]
    updated = after["items"][0]
    assert updated["revision"] == 5
    prior, current = updated["assignments"]
    assert prior["assignment_id"] == original["current_assignment_id"]
    assert prior["valid_to"] == current["valid_from"]
    assert current["owner_id"] == group["group_id"]

    # A disabled historical identity keeps its status and remains available to import.
    disabled = client.put(f"/api/v1/users/{member['user_id']}/status", headers=_auth(admin), json={"status": "disabled"})
    assert disabled.status_code == 200, disabled.text
    history = client.get(prefix + "/owners", headers=_auth(credential), params={
        "owner_type": "user", "include_history": True,
    }).json()
    assert history["items"][0]["identity_id"] == member["user_id"]
    assert history["items"][0]["status"] == "disabled"
    assert "password_hash" not in history["items"][0]
    assert history["ownership_snapshot"] != after["ownership_snapshot"]
    assert client.get(prefix + "/ownership", headers=_auth(credential)).json()["ownership_snapshot"] == history["ownership_snapshot"]


def test_local_hubs_keep_distinct_public_routes_and_external_provisioning(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.local_hub_client import LocalHubConnectionError

    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, user = _login(client, "member-one", "secure-test-member-one-password")
    specs = {
        "hub-a": {
            "name": "Site A",
            "https_url": "https://hub.my-public-name.com:8443",
            "mqtt_host": "hub.my-public-name.com",
            "mqtt_port": 8883,
        },
        "hub-b": {
            "name": "Site B",
            "https_url": "https://hub.my-public-name.com:8444",
            "mqtt_host": "hub.my-public-name.com",
            "mqtt_port": 8884,
        },
        "hub-c": {
            "name": "Site C",
            "https_url": "https://gbg.example.test:8443",
            "mqtt_host": "gbg.example.test",
            "mqtt_port": 8885,
        },
    }
    credentials = {}
    for hub_id, spec in specs.items():
        created = client.post("/api/v1/local-hubs", headers=_auth(admin), json={
            "hub_id": hub_id, "name": spec["name"],
        })
        assert created.status_code == 201, created.text
        credentials[hub_id] = created.json()["api_credential"]
        assert created.json()["route_state"] == "not_configured"
        assert created.json()["https_url"] is None
        assert created.json()["mqtt_host"] is None
        assert created.json()["mqtt_port"] is None
        assert created.json()["mqtt_profile"] == "external"

    duplicated = client.post("/api/v1/local-hubs", headers=_auth(admin), json={
        "hub_id": "hub-a", "name": "Again",
        "https_url": "https://hub.my-public-name.com:8443", "mqtt_host": "hub.my-public-name.com", "mqtt_port": 8883,
    })
    assert duplicated.status_code == 422
    assert client.put("/api/v1/local-hubs/hub-a", headers=_auth(member), json={
        "name": "Site A",
    }).status_code == 403
    assert client.post(
        "/api/v1/local-hubs/hub-a/device-route/refresh", headers=_auth(member),
    ).status_code == 403
    assert client.delete("/api/v1/local-hubs/hub-a", headers=_auth(member)).status_code == 403

    synced = client.post(
        "/api/v1/local-hubs/hub-a/sync", headers=_auth(credentials["hub-a"]),
        json={"batch_id": str(uuid4())},
    )
    assert synced.status_code == 200, synced.text
    before = next(hub for hub in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                  if hub["hub_id"] == "hub-a")
    edited = client.put("/api/v1/local-hubs/hub-b", headers=_auth(admin), json={
        "name": "Site B edited",
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["name"] == "Site B edited"
    assert edited.json()["hub_id"] == "hub-b"
    assert edited.json()["route_state"] == "not_configured"
    specs["hub-b"]["name"] = "Site B edited"
    listed = {hub["hub_id"]: hub for hub in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()}
    assert listed["hub-a"]["last_sync_at"] == before["last_sync_at"]
    assert listed["hub-a"]["https_url"] is None
    assert listed["hub-b"]["name"] == "Site B edited"
    assert client.put("/api/v1/local-hubs/hub-b", headers=_auth(admin), json={
        "name": "Site B edited", "mqtt_host": "sth-02.example.net", "mqtt_port": 8886,
    }).status_code == 422

    class Local:
        def __init__(self, hub_id):
            assert hub_id in specs
            self.hub_id = hub_id

        def verify(self):
            return {"hub_id": self.hub_id, "verified": True}

        def external_device_route(self):
            spec = specs[self.hub_id]
            return {
                "https_url": spec["https_url"],
                "mqtt_host": spec["mqtt_host"],
                "mqtt_port": spec["mqtt_port"],
                "mqtt_use_tls": True,
            }

        def request(self, path, *, method="GET", body=None, idempotency_key=None):
            if method == "GET":
                raise LocalHubConnectionError("unknown chip MAC", 404)
            if path == "/api/v1/identity-sync/owners":
                return {}
            assert path == "/api/v1/nodes" and method == "POST" and idempotency_key
            return {
                "node_id": f"EAR-{self.hub_id}",
                "bootstrap_token": f"token-{self.hub_id}",
                "provisioning_state": "pending",
            }

    monkeypatch.setattr(api, "LocalHubClient", Local)
    monkeypatch.setattr(api.firmware_catalog, "get_entry", lambda *args, **kwargs: object())
    monkeypatch.setattr(api.firmware_catalog, "public_entry", lambda *args: {
        "platform": "esp32s3", "node_type": "ear", "firmware_version": "1.0", "hardware_revision": "generic",
    })

    def register(hub_id, chip, **extra):
        return client.post("/api/v1/devices/usb-registration", headers=_auth(member), json={
            "attempt_id": str(uuid4()), "hub_id": hub_id, "node_type": "ear",
            "owner_type": "user", "owner_id": user["user_id"], "chip_mac": chip,
            "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
            **extra,
        })

    chips = {"hub-a": "001122aabb01", "hub-b": "001122aabb02", "hub-c": "001122aabb03"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(chips, pool.map(lambda item: register(*item), chips.items()), strict=True))
    routes = {}
    for hub_id, result in results.items():
        assert result.status_code == 201, result.text
        routes[hub_id] = result.json()["provisioning"]
        spec = specs[hub_id]
        assert routes[hub_id] == {
            "hub_id": hub_id,
            "hub_url": spec["https_url"],
            "mqtt_profile": "external",
            "mqtt_host": spec["mqtt_host"],
            "mqtt_port": spec["mqtt_port"],
        }
        cached = next(hub for hub in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                      if hub["hub_id"] == hub_id)
        assert cached["route_state"] == "verified"
        assert cached["https_url"] == spec["https_url"]
        assert cached["mqtt_endpoint"] == f"{spec['mqtt_host']}:{spec['mqtt_port']}"
        assert cached["name"] == spec["name"]
    assert listed["hub-a"]["last_sync_at"] == next(
        hub["last_sync_at"] for hub in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
        if hub["hub_id"] == "hub-a"
    )
    assert routes["hub-a"] != routes["hub-b"]
    assert routes["hub-a"]["mqtt_host"] != routes["hub-c"]["mqtt_host"]
    assert all(route["mqtt_profile"] == "external" and "hub.local" not in route["mqtt_host"] for route in routes.values())

    unknown_chip = "001122aabb04"
    lookup = f"/api/v1/local-hubs/hub-b/usb-identity/{unknown_chip}"
    reported = {"reported_node_id": "EAR-OLD", "reported_hub_id": "not-registered"}
    assert client.get(lookup, headers=_auth(member), params=reported).json() == {
        "mode": "unknown", "reported_hub_id": "not-registered",
    }
    refused = register("hub-b", unknown_chip, **reported)
    assert refused.status_code == 409 and "not registered here" in refused.json()["detail"]
    assert client.get("/api/v1/devices/", headers=_auth(admin)).json()["pagination"]["total_count"] == 3
    accepted = register("hub-b", unknown_chip, confirm_unknown_hub=True, **reported)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["provisioning"] == routes["hub-b"]

    for hub_id in specs:
        blocked = client.delete(f"/api/v1/local-hubs/{hub_id}", headers=_auth(admin))
        assert blocked.status_code == 409 and "device registration" in blocked.json()["detail"]
    assert {item["hub_id"] for item in client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"]} >= set(specs)
    spare = client.post("/api/v1/local-hubs", headers=_auth(admin), json={
        "hub_id": "spare-hub", "name": "Spare",
    })
    assert spare.status_code == 201, spare.text
    assert client.post(
        "/api/v1/local-hubs/spare-hub/sync", headers=_auth(spare.json()["api_credential"]),
        json={"batch_id": str(uuid4())},
    ).status_code == 200
    assert client.delete("/api/v1/local-hubs/spare-hub", headers=_auth(admin)).status_code == 204
    remaining = {hub["hub_id"] for hub in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()}
    assert "spare-hub" not in remaining
    assert set(specs) <= remaining


def test_route_refresh_keeps_the_last_verified_cache_until_the_next_success(client, monkeypatch):
    from app.local_hub_client import LocalHubConnectionError
    from app.models import LocalHub

    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, user = _login(client, "member-one", "secure-test-member-one-password")
    hub, credential = _create_hub(client, admin)
    hub_id = hub["hub_id"]
    good = {
        "https_url": "https://hub.my-public-name.com:8443",
        "mqtt_host": "hub.my-public-name.com",
        "mqtt_port": 8883,
        "mqtt_use_tls": True,
    }
    state = {"route": good, "mutations": []}

    class Local:
        def __init__(self, requested_hub_id):
            assert requested_hub_id == hub_id

        def verify(self):
            return {"verified": True}

        def external_device_route(self):
            route = state["route"]
            if isinstance(route, Exception):
                raise route
            return route

        def request(self, path, *, method="GET", body=None, idempotency_key=None):
            state["mutations"].append((method, path))
            if method == "GET":
                raise LocalHubConnectionError("unknown chip MAC", 404)
            if path == "/api/v1/identity-sync/owners":
                return {}
            return {
                "node_id": state.get("node_id", "EAR-ROUTE"),
                "bootstrap_token": "fixture-bootstrap",
                "provisioning_state": "pending",
            }

    monkeypatch.setattr(api, "LocalHubClient", Local)
    monkeypatch.setattr(api.firmware_catalog, "get_entry", lambda *args, **kwargs: object())
    monkeypatch.setattr(api.firmware_catalog, "public_entry", lambda *args: {
        "platform": "esp32s3", "node_type": "ear", "firmware_version": "1.0", "hardware_revision": "generic",
    })
    with SessionLocal() as db:
        row = db.get(LocalHub, hub_id)
        row.https_url = "https://manual.example"
        row.mqtt_host = "manual.example"
        row.mqtt_port = 8883
        row.mqtt_use_tls = 1
        row.name = "Unverified"
        db.commit()
        credential_hash = row.api_token_hash

    registered = client.post("/api/v1/devices/usb-registration", headers=_auth(member), json={
        "attempt_id": str(uuid4()), "hub_id": hub_id, "node_type": "ear",
        "owner_type": "user", "owner_id": user["user_id"], "chip_mac": "001122aabbcc",
        "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
    })
    assert registered.status_code == 201, registered.text
    assert registered.json()["provisioning"]["mqtt_host"] == good["mqtt_host"]
    assert registered.json()["provisioning"]["hub_url"] == good["https_url"]
    assert "manual.example" not in registered.text
    assert any(method == "POST" and path == "/api/v1/nodes" for method, path in state["mutations"])
    verified = next(item for item in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                    if item["hub_id"] == hub_id)
    assert verified["route_state"] == "verified"
    assert verified["https_url"] == good["https_url"]
    assert verified["mqtt_host"] == good["mqtt_host"]
    assert verified["mqtt_port"] == good["mqtt_port"]
    assert verified["mqtt_use_tls"] is True
    assert verified["route_last_error"] is None
    assert verified["route_verified_at"]
    assert verified["name"] == "Unverified"
    assert verified["last_sync_at"] is None

    synced = client.post(f"/api/v1/local-hubs/{hub_id}/sync", headers=_auth(credential), json={
        "batch_id": str(uuid4()),
    })
    assert synced.status_code == 200, synced.text
    last_sync = next(item["last_sync_at"] for item in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                     if item["hub_id"] == hub_id)
    assert last_sync

    state["route"] = {"https_url": "https://hub.my-public-name.com:8443", "mqtt_host": "hub.local", "mqtt_port": 8883, "mqtt_use_tls": True}
    failed = client.post(f"/api/v1/local-hubs/{hub_id}/device-route/refresh", headers=_auth(admin))
    assert failed.status_code == 422, failed.text
    assert ".local" in failed.json()["detail"]
    stale = next(item for item in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                 if item["hub_id"] == hub_id)
    assert stale["route_state"] == "stale"
    assert stale["https_url"] == good["https_url"]
    assert stale["mqtt_host"] == good["mqtt_host"]
    assert stale["mqtt_port"] == good["mqtt_port"]
    assert stale["mqtt_use_tls"] is True
    assert stale["route_verified_at"] == verified["route_verified_at"]
    assert stale["route_last_error"]
    assert "Bearer" not in stale["route_last_error"]
    assert stale["last_sync_at"] == last_sync
    assert stale["name"] == "Unverified"
    with SessionLocal() as db:
        assert db.get(LocalHub, hub_id).api_token_hash == credential_hash

    state["mutations"].clear()
    state["route"] = {
        "https_url": "http://hub.my-public-name.com:8443",
        "mqtt_host": "hub.my-public-name.com:8883",
        "mqtt_port": 0,
        "mqtt_use_tls": False,
    }
    blocked = client.post("/api/v1/devices/usb-registration", headers=_auth(member), json={
        "attempt_id": str(uuid4()), "hub_id": hub_id, "node_type": "ear",
        "owner_type": "user", "owner_id": user["user_id"], "chip_mac": "001122aabbcc",
        "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
    })
    assert blocked.status_code == 422, blocked.text
    assert state["mutations"] == []
    devices = client.get("/api/v1/devices/", headers=_auth(admin)).json()["items"]
    assert [item["local_device_id"] for item in devices] == ["EAR-ROUTE"]
    still_stale = next(item for item in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                       if item["hub_id"] == hub_id)
    assert still_stale["https_url"] == good["https_url"]
    assert still_stale["route_state"] == "stale"

    state["route"] = good
    recovered = client.post(f"/api/v1/local-hubs/{hub_id}/device-route/refresh", headers=_auth(admin))
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["route_state"] == "verified"
    assert recovered.json()["route_last_error"] is None
    assert recovered.json()["https_url"] == good["https_url"]
    assert recovered.json()["last_sync_at"] == last_sync

    state["mutations"].clear()
    state["node_id"] = "EAR-ROUTE-2"
    state["route"] = {
        "https_url": "https://hub.my-public-name.com:9443",
        "mqtt_host": "live.example",
        "mqtt_port": 8884,
        "mqtt_use_tls": True,
    }
    from_stale = client.post("/api/v1/devices/usb-registration", headers=_auth(member), json={
        "attempt_id": str(uuid4()), "hub_id": hub_id, "node_type": "ear",
        "owner_type": "user", "owner_id": user["user_id"], "chip_mac": "001122aabbcd",
        "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
    })
    assert from_stale.status_code == 201, from_stale.text
    assert from_stale.json()["provisioning"]["hub_url"] == "https://hub.my-public-name.com:9443"
    assert from_stale.json()["provisioning"]["mqtt_host"] == "live.example"
    assert from_stale.json()["provisioning"]["mqtt_port"] == 8884
    assert any(method == "POST" and path == "/api/v1/nodes" for method, path in state["mutations"])


def test_failed_live_discovery_blocks_registration_with_audience_specific_errors(client, monkeypatch):
    from app.local_hub_client import LocalHubConnectionError
    from app.models import LocalHub

    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, user = _login(client, "member-one", "secure-test-member-one-password")
    hub, _credential = _create_hub(client, admin)
    hub_id = hub["hub_id"]
    state = {"code": "not_configured", "calls": 0, "mutations": []}

    class Local:
        def __init__(self, requested_hub_id):
            assert requested_hub_id == hub_id
            state["calls"] += 1

        def external_device_route(self):
            raise LocalHubConnectionError("public device route is not configured", code=state["code"])

        def request(self, path, *, method="GET", body=None, idempotency_key=None):
            state["mutations"].append((method, path))
            raise AssertionError("registration must not continue after route discovery fails")

    monkeypatch.setattr(api, "LocalHubClient", Local)
    monkeypatch.setattr(api.firmware_catalog, "get_entry", lambda *args, **kwargs: object())
    monkeypatch.setattr(api.firmware_catalog, "public_entry", lambda *args: {
        "platform": "esp32s3", "node_type": "ear", "firmware_version": "1.0", "hardware_revision": "generic",
    })

    def register():
        return client.post("/api/v1/devices/usb-registration", headers=_auth(member), json={
            "attempt_id": str(uuid4()), "hub_id": hub_id, "node_type": "ear",
            "owner_type": "user", "owner_id": user["user_id"], "chip_mac": "001122aabbee",
            "chip_variant": "ESP32-S3", "chip_family": "esp32s3", "firmware_id": "ear-fixture",
        })

    missing = register()
    assert missing.status_code == 422, missing.text
    assert missing.json()["detail"] == (
        f"Device registration unavailable. Hub {hub_id} is not currently configured to "
        "accept external devices. Please contact the Hub administrator and try again later."
    )
    assert "Local Hub" not in missing.json()["detail"]
    assert "MQTT" not in missing.json()["detail"]
    assert "HTTPS" not in missing.json()["detail"]
    assert state["mutations"] == []
    assert client.get("/api/v1/devices/", headers=_auth(admin)).json()["pagination"]["total_count"] == 0
    cached = next(item for item in client.get("/api/v1/local-hubs", headers=_auth(admin)).json()
                  if item["hub_id"] == hub_id)
    assert cached["route_state"] == "not_configured"
    assert "public HTTPS URL" in cached["route_last_error"]
    admin_refresh = client.post(f"/api/v1/local-hubs/{hub_id}/device-route/refresh", headers=_auth(admin))
    assert admin_refresh.status_code == 422, admin_refresh.text
    assert "public HTTPS URL" in admin_refresh.json()["detail"]
    assert "MQTT" in admin_refresh.json()["detail"]

    state["code"] = "unreachable"
    unavailable = register()
    assert unavailable.status_code == 502, unavailable.text
    assert unavailable.json()["detail"] == (
        f"Hub {hub_id} is temporarily unavailable. Please try again later."
    )
    assert state["mutations"] == []
    with SessionLocal() as db:
        row = db.get(LocalHub, hub_id)
        assert row.https_url is None
        assert "could not be reached" in (row.route_last_error or "")


def test_static_api_credentials_read_and_reject_administration(client):
    from app.config import settings

    settings.admin_token = "a" * 32
    settings.viewer_token = "v" * 32
    try:
        viewer = {"Authorization": "Bearer " + settings.viewer_token}
        status = client.get("/api/v1/hub/status", headers=viewer)
        assert status.status_code == 200
        assert status.json()["mode"] == "Regional Hub"
        denied = client.post(
            "/api/v1/users", headers=viewer, json={"display_name": "Should not create"}
        )
        assert denied.status_code == 403
        admin = client.get(
            "/api/v1/hub/status",
            headers={"Authorization": "Bearer " + settings.admin_token},
        )
        assert admin.status_code == 200
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "test-admin", "password": "secure-test-admin-password"},
        )
        assert login.status_code == 200
    finally:
        settings.admin_token = ""
        settings.viewer_token = ""
