from app.config import settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_device_pages_filter_and_freeze_the_local_inventory():
    client = TestClient(create_app())
    admin = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
    owner = client.post("/api/v1/users", json={"display_name": "West_gate%"}, headers=admin)
    assert owner.status_code == 200
    owner_id = owner.json()["user_id"]

    def register():
        result = client.post("/api/v1/nodes", headers=admin, json={
            "node_type": "ear", "owner_type": "user", "owner_id": owner_id,
        })
        assert result.status_code == 200
        return result.json()["node_id"]

    first_id, second_id = register(), register()
    filters = {
        "search": "west_gate%", "node_type": "ear", "status": "offline",
        "lifecycle_state": "active", "hub_id": settings.hub_id, "owner_id": owner_id,
        "page_size": 1, "order": "oldest",
    }
    response = client.get("/api/v1/devices/", headers=viewer, params=filters)
    assert response.status_code == 200
    first = response.json()
    assert first["pagination"]["total_count"] == 2
    assert first["pagination"]["total_pages"] == 2
    assert [row["device_id"] for row in first["items"]] == [first_id]
    assert first["items"][0]["hub_id"] == settings.hub_id
    assert "node_id" not in first["items"][0]

    third_id = register()
    snapshot = first["pagination"]["snapshot_id"]
    second = client.get("/api/v1/devices/", headers=viewer, params={
        **filters, "page": 2, "snapshot_id": snapshot,
    }).json()
    assert second["pagination"]["total_count"] == 2
    assert second["pagination"]["snapshot_id"] == snapshot
    assert [row["device_id"] for row in second["items"]] == [second_id]
    fresh = client.get("/api/v1/devices/", headers=viewer, params={
        **filters, "order": "newest",
    }).json()
    assert fresh["pagination"]["total_count"] == 3
    assert [row["device_id"] for row in fresh["items"]] == [third_id]
    assert client.get("/api/v1/devices/", headers=viewer, params={
        **filters, "search": "%",
    }).json()["pagination"]["total_count"] == 3
    for extra in ({"hub_id": "another-hub"}, {"status": "unknown"}, {"search": "westXgate"}):
        assert client.get("/api/v1/devices/", headers=viewer, params={
            **filters, **extra,
        }).json()["items"] == []

    detail_path = f"/api/v1/devices/{first_id}"
    detail = client.get(detail_path, headers=viewer).json()
    assert detail["device_id"] == first_id and "node_id" not in detail
    assert {"desired", "reported", "monitoring", "observation_statistics"} <= detail.keys()
    assert detail["observation_statistics"]["server_measured_source"] == "observations"
    assert detail["monitoring"]["events_endpoint"] == f"/api/v1/nodes/{first_id}/monitoring/events"
    assert client.put(f"{detail_path}/installation", headers=viewer, json={
        "latitude": 59.3, "longitude": 18.1,
    }).status_code == 403
    placed = client.put(f"{detail_path}/installation", headers=admin, json={
        "latitude": 59.3, "longitude": 18.1,
    })
    assert placed.status_code == 200
    assert placed.json()["device_id"] == first_id
    assert placed.json()["installation"]["latitude"] == 59.3
    assert client.get("/api/v1/devices", headers=viewer, follow_redirects=False).status_code == 307
    assert client.get("/api/v1/devices/", headers=viewer, params={"page_size": 501}).status_code == 422
