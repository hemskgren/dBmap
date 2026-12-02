def test_bootstrap_principal_id_is_applied_only_when_the_user_is_created(tmp_path):
    from app.models import Base, User
    from app.security import bootstrap_accounts
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path / 'bootstrap.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    bootstrap_accounts(db, {"test-admin": "regional.bootstrap.admin"})
    admin = db.query(User).filter_by(username="test-admin").one()
    assert admin.user_id == "regional.bootstrap.admin"
    bootstrap_accounts(db, {"test-admin": "regional.bootstrap.other"})
    db.refresh(admin)
    assert admin.user_id == "regional.bootstrap.admin"
    db.close()


def test_login_failure_does_not_record_the_offered_account(client):
    from time import sleep

    from app.sp_security import security
    from sensor_platform.security.audit import AuditStore
    from sensor_platform.security.domain import DomainCollector
    from sensor_platform.security.host import SecurityHost

    assert isinstance(security, SecurityHost)
    assert isinstance(security.audit, AuditStore)
    assert isinstance(security.collector, DomainCollector)
    assert security.audit.engine.url.database.endswith("regional-test.db")
    offered = "member-one"
    assert client.post("/api/v1/auth/login", json={
        "username": offered, "password": "not-the-account-password",
    }, headers={"X-Forwarded-For": "198.51.100.50"}).status_code == 401
    member = client.post("/api/v1/auth/login", json={
        "username": offered, "password": "secure-test-member-one-password",
    }).json()
    assert client.get(
        "/api/v1/security/credentials",
        headers={"Authorization": f"Bearer {member['access_token']}"},
    ).status_code == 403
    administrator = client.post("/api/v1/auth/login", json={
        "username": "test-admin", "password": "secure-test-admin-password",
    }).json()
    for _ in range(50):
        if security.collector.is_owner:
            break
        sleep(0.02)
    security.collector.flush_ready()
    admin = {"Authorization": f"Bearer {administrator['access_token']}"}
    assert client.get(
        "/api/v1/security/audit?operation=GET%20/api/v1/auth/login", headers=admin,
    ).status_code == 422
    login = client.get(
        "/api/v1/security/audit?operation=session.login&context=recorded", headers=admin,
    )
    assert login.status_code == 200
    assert login.headers["cache-control"] == "no-store"
    row = login.json()["items"][0]
    assert row["kind"] == "authentication"
    assert row["reason"] == "credential_rejected"
    assert row["protocol"] == "https"
    assert row["principal_id"] is None
    assert row["credential_id"] is None
    assert row["source_state"] == "unavailable"
    assert offered not in str(row)
    denied = client.get("/api/v1/security/audit?kind=authorization", headers=admin).json()["items"]
    assert denied[0]["principal_id"] == member["user"]["user_id"]
    assert denied[0]["reason"] == "not_authorized"
    assert denied[0]["operation"] == "regional.api"


def test_enrolled_hub_rotation_keeps_the_creation_event(client):
    from datetime import UTC, datetime

    from app.db import SessionLocal
    from app.models import LocalHub
    from app.sp_security import security
    from sensor_platform.security.audit import AuditEvent

    created = datetime(2026, 11, 20, tzinfo=UTC)
    rotated = datetime(2026, 12, 1, tzinfo=UTC)
    with SessionLocal() as db:
        db.add(LocalHub(
            hub_id="se-test-01", name="Test Hub", api_token_hash="ab" * 32,
            security_credential_id="regional.inbound.se-test-01",
            security_generation=2, security_epoch="epoch-2", status="active",
        ))
        db.add(LocalHub(
            hub_id="se-test-02", name="Rotation only", api_token_hash="cd" * 32,
            security_credential_id="regional.inbound.se-test-02",
            security_generation=2, security_epoch="epoch-2", status="active",
        ))
        db.commit()
    security.audit.append((
        AuditEvent(
            occurred_at=created, kind="credential", outcome="success",
            credential_id="regional.inbound.se-test-01", reason="credential_created",
            principal_id="regional.bootstrap.admin", operation="credential.create",
        ),
        AuditEvent(
            occurred_at=rotated, kind="credential", outcome="success",
            credential_id="regional.inbound.se-test-01", reason="credential_rotated",
            principal_id="regional.bootstrap.admin", operation="credential.rotate",
        ),
        AuditEvent(
            occurred_at=rotated, kind="credential", outcome="success",
            credential_id="regional.inbound.se-test-02", reason="credential_rotated",
            principal_id="regional.bootstrap.admin", operation="credential.rotate",
        ),
    ), rotated)
    try:
        administrator = client.post("/api/v1/auth/login", json={
            "username": "test-admin", "password": "secure-test-admin-password",
        }).json()
        listed = client.get("/api/v1/security/credentials", headers={
            "Authorization": f"Bearer {administrator['access_token']}",
        })
        assert listed.status_code == 200
        rows = {row["id"]: row for row in listed.json()["items"]}
        kept = rows["regional.inbound.se-test-01"]
        assert datetime.fromisoformat(kept["created_at"]) == created
        assert kept["created_by"] == "regional.bootstrap.admin"
        assert datetime.fromisoformat(kept["rotated_at"]) == rotated
        unknown = rows["regional.inbound.se-test-02"]
        assert unknown["created_at"] is None
        assert unknown["created_by"] is None
        assert datetime.fromisoformat(unknown["rotated_at"]) == rotated
    finally:
        with SessionLocal() as db:
            db.query(LocalHub).filter(LocalHub.hub_id.in_(("se-test-01", "se-test-02"))).delete()
            db.commit()
        with security.audit.engine.begin() as db:
            db.exec_driver_sql(
                "DELETE FROM sp_security_audit WHERE credential_id IN "
                "('regional.inbound.se-test-01', 'regional.inbound.se-test-02')"
            )


def test_security_requires_administrator_and_uses_existing_sessions(client):
    path = "/api/v1/security/credentials"
    assert client.get(path).status_code == 401
    member = client.post("/api/v1/auth/login", json={
        "username": "member-one", "password": "secure-test-member-one-password",
    }).json()
    assert client.get(path, headers={"Authorization": f"Bearer {member['access_token']}"}).status_code == 403
    administrator = client.post("/api/v1/auth/login", json={
        "username": "test-admin", "password": "secure-test-admin-password",
    }).json()
    headers = {"Authorization": f"Bearer {administrator['access_token']}"}
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert administrator["access_token"] not in response.text
    assert {row["method"] for row in response.json()["items"]} >= {"password", "bearer session"}
    from datetime import UTC, datetime

    from app.db import SessionLocal
    from app.models import User

    with SessionLocal() as db:
        account = db.query(User).filter_by(username="test-admin").one()
        account_created = account.created_at
        account_id = account.user_id
    password = next(
        row for row in response.json()["items"]
        if row["method"] == "password" and row["principal_id"] == account_id
    )
    if account_created.tzinfo is None:
        account_created = account_created.replace(tzinfo=UTC)
    assert datetime.fromisoformat(password["created_at"]) == account_created
    assert password["established_at"] is None
