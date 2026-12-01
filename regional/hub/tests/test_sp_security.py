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

    offered = "member-one"
    assert client.post("/api/v1/auth/login", json={
        "username": offered, "password": "not-the-account-password",
    }).status_code == 401
    for _ in range(50):
        if security.collector.is_owner:
            break
        sleep(0.02)
    security.collector.flush_ready()
    rows = list(security.audit.iter_recent(20))
    login = next(row for row in rows if row.operation == "session.login")
    assert login.kind == "authentication"
    assert login.reason == "credential_rejected"
    assert login.principal_id is None
    assert login.credential_id is None
    assert offered not in str(login)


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
