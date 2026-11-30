from uuid import UUID

import pytest
from app.models import Base, ExternalIdentity, Node, User
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def test_users_have_independent_stable_ids_and_allow_multiple_identities() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(bind=engine)

    with Session(engine) as db:
        first = User(display_name="Alex")
        second = User(display_name="Alex")
        db.add_all([first, second])
        db.commit()

        assert first.user_id != second.user_id
        UUID(first.user_id)
        UUID(second.user_id)

        github_identity = ExternalIdentity(
            user_id=first.user_id,
            provider="github",
            provider_subject="12345678",
        )
        second_identity = ExternalIdentity(
            user_id=first.user_id,
            provider="oidc-example",
            provider_subject="subject-1",
        )
        db.add_all([github_identity, second_identity])
        db.commit()

        first.display_name = "Alex Example"
        db.commit()
        assert db.get(User, first.user_id).display_name == "Alex Example"
        assert len(db.get(User, first.user_id).external_identities) == 2


def test_provider_subject_is_unique_and_disabled_identity_is_retained() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(bind=engine)

    with Session(engine) as db:
        user = User(display_name="Alex")
        other_user = User(display_name="Alex")
        db.add_all([user, other_user])
        db.commit()

        identity = ExternalIdentity(
            user_id=user.user_id,
            provider="github",
            provider_subject="12345678",
        )
        db.add(identity)
        db.commit()

        duplicate = ExternalIdentity(
            user_id=other_user.user_id,
            provider="github",
            provider_subject="12345678",
        )
        db.add(duplicate)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        identity.status = "disabled"
        db.commit()
        assert db.get(ExternalIdentity, identity.identity_id).status == "disabled"
        assert db.get(User, user.user_id) is not None


def test_identity_tables_are_additive_to_existing_device_data() -> None:
    engine = create_engine("sqlite://")
    Node.__table__.create(bind=engine)

    with Session(engine) as db:
        db.add(Node(node_id="EAR-007", node_type="ear"))
        db.commit()

    Base.metadata.create_all(bind=engine)

    with Session(engine) as db:
        assert db.get(Node, "EAR-007").node_id == "EAR-007"
        assert db.get(Node, "EAR-007").node_type == "ear"


def test_management_source_migration_preserves_legacy_group_links(tmp_path, monkeypatch):
    from app import db
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{tmp_path / 'pre-regional.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE users (user_id TEXT PRIMARY KEY, display_name TEXT, status TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE groups (group_id TEXT PRIMARY KEY, name TEXT NOT NULL, "
            "created_by_user_id TEXT NOT NULL REFERENCES users(user_id), status TEXT NOT NULL, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE group_memberships (group_id TEXT REFERENCES groups(group_id), user_id TEXT)"
        )
        conn.exec_driver_sql("CREATE TABLE nodes (node_id TEXT PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO users VALUES ('user', 'User', 'active')")
        conn.exec_driver_sql(
            "INSERT INTO groups VALUES ('group', 'Group', 'user', 'active', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        conn.exec_driver_sql("INSERT INTO group_memberships VALUES ('group', 'user')")
        conn.exec_driver_sql("INSERT INTO nodes VALUES ('EAR-123')")
    monkeypatch.setattr(db, "engine", engine)
    db._migrate_management_sources()
    db._migrate_management_sources()
    with engine.begin() as conn:
        assert conn.exec_driver_sql(
            "SELECT identity_source, regional_hub_id FROM users WHERE user_id='user'"
        ).one() == ("local", None)
        assert conn.exec_driver_sql(
            "SELECT group_id, created_by_user_id, identity_source FROM groups"
        ).one() == ("group", "user", "local")
        assert conn.exec_driver_sql("SELECT * FROM group_memberships").one() == ("group", "user")
        assert conn.exec_driver_sql("SELECT management_source FROM nodes").scalar_one() == "local"
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
