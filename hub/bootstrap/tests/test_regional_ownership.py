from datetime import datetime
from uuid import uuid4

from app import api
from app import db as hub_db
from app.config import settings
from app.main import create_app
from app.models import (
    Base,
    DesiredState,
    DeviceObservationStats,
    DeviceOwnership,
    Group,
    InstallationMetadata,
    Node,
    NodeCredential,
    RegistrationRequest,
    User,
)
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

START = "2026-11-29T11:42:20.652507+00:00"
TRANSFER = "2026-11-29T11:45:22.820345+00:00"
LOCAL_START = "2026-11-29T11:42:20.401000+00:00"
REGION = "c3a-region"
HUB = "local-01"
IMPORT = "/api/v1/identity-sync/assignments"


def test_sync_ear_006_history_and_reconcile_original_registration(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'ownership.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "regional_hub_id", REGION)
    monkeypatch.setattr(settings, "hub_id", HUB)
    monkeypatch.setattr(settings, "regional_token", "c3a-regional-service")
    monkeypatch.setattr(settings, "admin_token", "c3a-fixture-administrator")
    monkeypatch.setattr(settings, "viewer_token", "c3a-fixture-viewer")
    admin = {"Authorization": f"Bearer {settings.admin_token}"}
    viewer = {"Authorization": f"Bearer {settings.viewer_token}"}
    regional_service = {"Authorization": "Bearer c3a-regional-service"}
    app = create_app()

    def session():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[api.get_db] = session
    client = TestClient(app)
    user_a, user_b, group_a, group_b = (str(uuid4()) for _ in range(4))
    original_id, regional_id, local_mapping, offline_mapping = (str(uuid4()) for _ in range(4))
    with Session(engine) as db:
        db.add_all([
            User(user_id=user_a, display_name="Community Member 1", status="disabled",
                 identity_source="regional", regional_hub_id=REGION),
            Group(group_id=group_a, name="member-1g", identity_source="regional", regional_hub_id=REGION),
            Node(node_id="EAR-006", node_type="ear", management_source="regional", regional_hub_id=REGION,
                 lifecycle_state="deactivated", created_at=datetime.fromisoformat(LOCAL_START)),
            Node(node_id="EAR-LOCAL", node_type="ear"),
            Node(node_id="EAR-OFFLINE", node_type="ear", management_source="regional", regional_hub_id=REGION),
            DeviceOwnership(assignment_id=original_id, node_id="EAR-006", owner_type="user",
                            owner_user_id=user_a, valid_from=datetime.fromisoformat(LOCAL_START)),
            RegistrationRequest(idempotency_key=str(uuid4()), node_id="EAR-006"),
            NodeCredential(node_id="EAR-006", mqtt_username="ear-006", device_api_token_hash="fixture"),
            DesiredState(node_id="EAR-006", firmware_id="fixture-firmware"),
            InstallationMetadata(node_id="EAR-006", latitude=59.3, longitude=18.0),
            DeviceObservationStats(
                node_id="EAR-006", started_at=datetime.fromisoformat(START), updated_at=datetime.fromisoformat(START),
            ),
        ])
        db.commit()

    def interval(kind, owner, start, end=None):
        return {
            "assignment_id": str(uuid4()), "owner_type": kind, "owner_id": owner,
            "valid_from": start, "valid_to": end,
        }

    def device(history, *, node="EAR-006", mapping=regional_id):
        return {
            "regional_device_id": mapping, "local_device_id": node,
            "revision": 2 * len(history) + sum(row["valid_to"] is not None for row in history),
            "current_assignment_id": history[-1]["assignment_id"] if history and history[-1]["valid_to"] is None else None,
            "assignments": history,
        }

    def apply(*devices, dry_run=False, planned=(), headers=admin, hub=HUB):
        return client.post(IMPORT, headers=headers, json={
            "hub_id": hub, "regional_hub_id": REGION, "dry_run": dry_run,
            "planned_identities": list(planned), "items": list(devices),
        })

    def history(node="EAR-006"):
        response = client.get(f"/api/v1/nodes/{node}/ownership", headers=admin)
        assert response.status_code == 200, response.text
        return response.json()

    def identity(kind, identifier, name):
        return {"identity_type": kind, "identity_id": identifier, "display_name": name, "status": "active",
                "identity_source": "regional", "regional_hub_id": REGION}

    def protected_rows():
        with Session(engine) as db:
            return [
                {column.name: getattr(record, column.name) for column in model.__table__.columns}
                for model in (NodeCredential, DesiredState, InstallationMetadata, DeviceObservationStats)
                if (record := db.get(model, "EAR-006")) is not None
            ]

    protected_before = protected_rows()
    first = interval("user", user_a, START, TRANSFER)
    second = interval("group", group_a, TRANSFER)
    initial = device([first, second])
    assert apply(initial, headers=viewer).status_code == 403
    assert apply(initial, headers=regional_service).status_code == 403
    assert apply(initial, hub="local-02").status_code == 409
    assert client.put("/api/v1/nodes/EAR-006/ownership", headers=admin, json={}).status_code == 409
    unchanged = history()
    assert apply(initial, dry_run=True).json()["changed"] == 1
    assert history() == unchanged
    with Session(engine) as db:
        assert db.get(Node, "EAR-006").ownership_revision is None

    unrelated = device([], node="EAR-LOCAL", mapping=local_mapping)
    result = apply(initial, unrelated).json()
    assert (result["changed"], result["conflicts"]) == (1, 1)
    at_transfer = history()
    assert at_transfer["current_owner_id"] == group_a
    assert [row["regional_assignment_id"] for row in at_transfer["assignments"]] == [
        first["assignment_id"], second["assignment_id"],
    ]
    assert datetime.fromisoformat(at_transfer["assignments"][0]["valid_from"]) == datetime.fromisoformat(START)
    assert datetime.fromisoformat(at_transfer["assignments"][0]["valid_to"]) == datetime.fromisoformat(TRANSFER)
    assert datetime.fromisoformat(at_transfer["assignments"][1]["valid_from"]) == datetime.fromisoformat(TRANSFER)
    assert at_transfer["superseded_assignments"] == unchanged["assignments"]
    assert apply(initial).json()["unchanged"] == 1
    assert history() == at_transfer

    times = [f"2026-11-29T12:0{i}:00+00:00" for i in range(5)]
    later = [
        first, {**second, "valid_to": times[0]},
        interval("user", user_a, times[0], times[1]),
        interval("user", user_b, times[1], times[2]),
        interval("group", group_a, times[2], times[3]),
        interval("group", group_b, times[3]),
    ]
    final = device(later)
    identities = [identity("user", user_b, "Second User"), identity("group", group_b, "Second Group")]
    assert apply(final).json()["conflicts"] == 1
    assert apply(final, dry_run=True, planned=identities).json()["changed"] == 1
    assert history() == at_transfer
    with Session(engine) as db:
        assert db.get(User, user_b) is None
        assert db.get(Group, group_b) is None
    assert client.post("/api/v1/identity-sync/owners", headers=admin, json={
        "regional_hub_id": REGION, "items": identities,
    }).json()["created"] == 2
    assert apply(final).json()["changed"] == 1
    assert history()["current_owner_id"] == group_b
    assert len(history()["assignments"]) == 6
    assert apply(initial).json()["conflicts"] == 1
    assert apply(device([*later[:-1], {**later[-1], "owner_id": group_a}])).json()["conflicts"] == 1
    assert apply(device(later, mapping=str(uuid4()))).json()["conflicts"] == 1
    assert apply(final).json()["unchanged"] == 1

    unassigned = device([*later[:-1], {**later[-1], "valid_to": times[4]}])
    assert apply(unassigned).json()["changed"] == 1
    assert history()["current_owner_id"] is None
    assert apply(unassigned).json()["unchanged"] == 1
    assert apply(device([interval("user", user_b, START)], node="EAR-OFFLINE", mapping=offline_mapping)).json()["changed"] == 1
    assert history("EAR-OFFLINE")["current_owner_id"] == user_b
    cleanup = client.post("/api/v1/identity-sync/owners", headers=admin, json={
        "regional_hub_id": REGION, "items": [], "clean": True, "dry_run": True,
    }).json()
    assert {item["identity_id"] for item in cleanup["retained"]} == {user_a, user_b, group_a, group_b}
    assert cleanup["removals"] == []
    assert protected_rows() == protected_before
    assert client.put("/api/v1/nodes/EAR-LOCAL/ownership", headers=admin, json={
        "owner_type": "user", "owner_id": user_b,
    }).status_code == 200
    assert history("EAR-LOCAL")["current_owner_id"] == user_b

    with Session(engine) as db:
        db.add_all([
            Node(node_id="EAR-LEGACY", node_type="ear", management_source="regional", regional_hub_id=REGION),
            Node(node_id="EAR-CONFLICT", node_type="ear", management_source="regional", regional_hub_id=REGION),
            DeviceOwnership(node_id="EAR-LEGACY", owner_type="user", owner_user_id=user_a,
                            valid_from=datetime.fromisoformat("2026-11-28T11:00:00+00:00"),
                            valid_to=datetime.fromisoformat("2026-11-28T12:00:00+00:00")),
            DeviceOwnership(node_id="EAR-CONFLICT", owner_type="user", owner_user_id=user_a,
                            valid_from=datetime.fromisoformat(LOCAL_START)),
        ])
        db.commit()
    earlier = history("EAR-LEGACY")["assignments"][0]
    conflict_before = history("EAR-CONFLICT")
    result = apply(
        device([second], node="EAR-LEGACY", mapping=str(uuid4())),
        device([second], node="EAR-CONFLICT", mapping=str(uuid4())),
    ).json()
    assert (result["changed"], result["conflicts"]) == (1, 1)
    assert history("EAR-LEGACY")["assignments"][0] == earlier
    assert history("EAR-CONFLICT") == conflict_before
    engine.dispose()


def test_regional_ownership_migration_preserves_existing_rows(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-ownership.db'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE nodes (node_id VARCHAR PRIMARY KEY)")
        connection.exec_driver_sql(
            "CREATE TABLE device_ownership (assignment_id VARCHAR PRIMARY KEY, node_id VARCHAR, valid_to DATETIME)"
        )
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX uq_device_ownership_current ON device_ownership(node_id) WHERE valid_to IS NULL"
        )
        connection.exec_driver_sql("INSERT INTO device_ownership VALUES ('original', 'EAR-006', NULL)")
    monkeypatch.setattr(hub_db, "engine", engine)
    hub_db._migrate_regional_ownership()
    hub_db._migrate_regional_ownership()
    with engine.begin() as connection:
        original = connection.exec_driver_sql("SELECT * FROM device_ownership").one()
        assert tuple(original) == ("original", "EAR-006", None, None, None)
        connection.exec_driver_sql(
            "UPDATE device_ownership SET superseded_by_regional_assignment_id = 'regional' WHERE assignment_id = 'original'"
        )
        connection.exec_driver_sql(
            "INSERT INTO device_ownership (assignment_id, node_id, regional_assignment_id) "
            "VALUES ('imported', 'EAR-006', 'regional')"
        )
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM device_ownership").scalar_one() == 2
    engine.dispose()
