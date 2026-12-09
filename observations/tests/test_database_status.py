from app.config import settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_database_status_is_owned_by_observations_and_restricted() -> None:
    client = TestClient(create_app())
    admin = client.get(
        "/api/v1/observations/components/database/details",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    viewer = client.get(
        "/api/v1/observations/components/database/details",
        headers={"Authorization": f"Bearer {settings.viewer_token}"},
    )
    anonymous = client.get("/api/v1/observations/components/database/details")
    unpublished = client.get(
        "/api/v1/observations/database",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )

    assert admin.status_code == 200
    body = admin.json()
    assert body["service"] == "Observations database"
    assert body["status"] == "online"
    assert body["engine"] == "sqlite"
    assert body["path_owned"] == "observations.db"
    assert isinstance(body["tables"], list)
    assert viewer.status_code == 200
    assert viewer.json()["status"] == "online"
    assert viewer.json()["path_owned"] == "observations.db"
    assert anonymous.status_code == 401
    assert unpublished.status_code == 404
