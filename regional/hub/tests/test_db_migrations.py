from app.db import _migrate_user_login_credentials
from app.models import Base, Group, GroupMembership, User
from sqlalchemy import MetaData, create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex, CreateTable


def test_user_login_migration_preserves_existing_references_and_allows_internal_users(
    tmp_path,
):
    database_engine = create_engine(f"sqlite:///{tmp_path / 'legacy-regional.db'}")

    @event.listens_for(database_engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    legacy_user = User.__table__.to_metadata(MetaData(), name="users")
    legacy_user.c.username.nullable = False
    legacy_user.c.password_hash.nullable = False
    with database_engine.begin() as connection:
        connection.exec_driver_sql(
            str(CreateTable(legacy_user).compile(dialect=database_engine.dialect))
        )
        for index in User.__table__.indexes:
            connection.exec_driver_sql(
                str(CreateIndex(index).compile(dialect=database_engine.dialect))
            )
    Base.metadata.create_all(bind=database_engine)

    with Session(database_engine) as db:
        bootstrap_user = User(
            user_id="bootstrap-user",
            username="bootstrap-admin",
            display_name="Bootstrap Admin",
            password_hash="scrypt$existing-hash",
            role="admin",
        )
        db.add(bootstrap_user)
        db.flush()
        group = Group(name="Existing group", created_by_user_id=bootstrap_user.user_id)
        db.add(group)
        db.flush()
        db.add(
            GroupMembership(
                group_id=group.group_id,
                user_id=bootstrap_user.user_id,
                role="owner",
            )
        )
        db.commit()
        group_id = group.group_id

    _migrate_user_login_credentials(database_engine)

    with database_engine.connect() as connection:
        columns = {
            row[1]: row[3]
            for row in connection.exec_driver_sql("PRAGMA table_info(users)")
        }
        assert columns["username"] == 0
        assert columns["password_hash"] == 0
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []

    with Session(database_engine) as db:
        preserved = db.get(User, "bootstrap-user")
        assert preserved.username == "bootstrap-admin"
        assert preserved.password_hash == "scrypt$existing-hash"
        assert db.get(Group, group_id).created_by_user_id == preserved.user_id
        assert (
            db.query(GroupMembership)
            .filter_by(group_id=group_id, user_id=preserved.user_id)
            .one()
            .role
            == "owner"
        )

        internal = User(display_name="Internal User", role="member")
        db.add(internal)
        db.commit()
        assert internal.user_id
        assert internal.username is None
        assert internal.password_hash is None
        assert internal.login_enabled is False

    database_engine.dispose()


def test_device_catalog_upgrade_adds_pagination_and_chip_indexes(tmp_path, monkeypatch):
    from app import db
    from sqlalchemy import inspect

    database_engine = create_engine(f"sqlite:///{tmp_path / 'legacy-devices.db'}")
    Base.metadata.create_all(bind=database_engine)
    with database_engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_devices_chip_mac")
        connection.exec_driver_sql("DROP INDEX ix_devices_created")
        connection.exec_driver_sql("DROP INDEX ix_device_ownership_current_group")
        connection.exec_driver_sql("ALTER TABLE devices DROP COLUMN chip_mac")
        connection.exec_driver_sql("ALTER TABLE devices DROP COLUMN display_name")
        connection.exec_driver_sql("ALTER TABLE devices DROP COLUMN management_source")
        connection.exec_driver_sql("ALTER TABLE devices DROP COLUMN regional_hub_id")
        connection.exec_driver_sql(
            "INSERT INTO local_hubs "
            "(hub_id, name, https_url, mqtt_host, mqtt_port, mqtt_use_tls, api_token_hash, "
            "status, enrolled_at) VALUES "
            "('legacy', 'Legacy Hub', 'https://hub.example', 'mqtt.example', 8883, 1, "
            "'unused', 'active', '2026-01-01')"
        )
        connection.exec_driver_sql(
            "INSERT INTO devices (device_id, hub_id, node_type, registration_state, "
            "regional_labels_json, source_revision, local_status, health, availability, "
            "lifecycle_state, provisioning_state, created_at, updated_at) VALUES "
            "('legacy-device', 'legacy', 'ear', 'requested', '[\"home\"]', 0, "
            "'unknown', 'unknown', 'unobserved', 'unknown', 'unknown', "
            "'2026-01-01', '2026-01-01')"
        )

    monkeypatch.setattr(db, "engine", database_engine)
    db.init_db()
    db.init_db()
    metadata = inspect(database_engine)
    assert {"chip_mac", "display_name"} <= {
        column["name"] for column in metadata.get_columns("devices")
    }
    device_indexes = {index["name"]: index for index in metadata.get_indexes("devices")}
    assert device_indexes["ix_devices_chip_mac"]["unique"]
    assert device_indexes["ix_devices_created"]["column_names"] == ["created_at", "device_id"]
    assert "ix_device_ownership_current_group" in {
        index["name"] for index in metadata.get_indexes("device_ownership")
    }
    with database_engine.connect() as connection:
        row = connection.exec_driver_sql(
            "SELECT regional_labels_json, display_name, chip_mac, management_source, regional_hub_id FROM devices "
            "WHERE device_id = 'legacy-device'"
        ).one()
    assert tuple(row) == ('["home"]', None, None, 'regional', db.settings.hub_id)
