from conftest import _login


def test_device_id_pools_are_paginated_non_overlapping_and_admin_managed(client):
    admin, _ = _login(client, "test-admin", "secure-test-admin-password")
    member, _ = _login(client, "member-one", "secure-test-member-one-password")
    admin_headers = {"Authorization": f"Bearer {admin}"}
    member_headers = {"Authorization": f"Bearer {member}"}

    enrolled = client.post(
        "/api/v1/local-hubs",
        json={"hub_id": "pool-hub", "name": "Pool Hub"},
        headers=admin_headers,
    )
    assert enrolled.status_code == 201

    created = client.post(
        "/api/v1/device-id-pools",
        json={"hub_id": "pool-hub", "start_suffix": 1, "end_suffix": 999},
        headers=admin_headers,
    )
    assert created.status_code == 201
    pool = created.json()
    assert pool["initial_suffix"] == 1

    listed = client.get(
        "/api/v1/device-id-pools?hub_id=pool-hub&page_size=1", headers=member_headers
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    assert listed.json()["pagination"]["total_count"] == 1
    assert listed.json()["pagination"]["snapshot_id"] is not None

    overlap = client.post(
        "/api/v1/device-id-pools",
        json={"hub_id": "pool-hub", "start_suffix": 999, "end_suffix": 1200},
        headers=admin_headers,
    )
    assert overlap.status_code == 409

    assert client.put(
        f"/api/v1/device-id-pools/{pool['pool_id']}",
        json={"initial_suffix": 100},
        headers=member_headers,
    ).status_code == 403
    updated = client.put(
        f"/api/v1/device-id-pools/{pool['pool_id']}",
        json={"initial_suffix": 100},
        headers=admin_headers,
    )
    assert updated.status_code == 200
    assert updated.json()["initial_suffix"] == 100

    blocked_delete = client.delete("/api/v1/local-hubs/pool-hub", headers=admin_headers)
    assert blocked_delete.status_code == 409
    assert "device ID pool" in blocked_delete.json()["detail"]
