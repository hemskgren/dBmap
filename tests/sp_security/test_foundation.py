import json
import multiprocessing
from pathlib import Path
from time import monotonic, sleep

from sensor_platform.security.audit import AuditStore
from sensor_platform.security.binding import BINDING_HISTORY, BindingStore
from sensor_platform.security.config import ConfiguredCredential, load_security_config
from sensor_platform.security.host import SecurityHost
from sensor_platform.security.usage import PolicyGap, UsageCollector, UsageStore, Use
from sqlalchemy import create_engine, text


def write_config(path: Path, **changes) -> None:
    body = {
        "schema_version": 1,
        "domain": "local-01",
        "participants": [
            {"service": "hub", "base_path": "/api/v1/security"},
            {"service": "reference", "base_path": "/api/v1/reference/security"},
        ],
        "credentials": [{
            "id": "local.admin",
            "principal_id": "local-admin",
            "generation": 1,
            "epoch": "epoch-1",
            "secret_env": "DBMAP_ADMIN_TOKEN",
            "purpose": "administration",
            "method": "bearer",
            "direction": "inbound",
        }],
    }
    body.update(changes)
    path.write_text(json.dumps(body))


def host_for(tmp_path, service, secret, generation=1, epoch="epoch-1", schema=1):
    path = tmp_path / f"{service}.json"
    body_changes = {}
    if schema != 1:
        body_changes["schema_version"] = schema
    write_config(path, **body_changes)
    if generation != 1 or epoch != "epoch-1":
        loaded = json.loads(path.read_text())
        loaded["credentials"][0]["generation"] = generation
        loaded["credentials"][0]["epoch"] = epoch
        path.write_text(json.dumps(loaded))
    engine = create_engine(f"sqlite:///{tmp_path / service}.db")
    host = SecurityHost(engine)
    return host, path, secret


def wait_owner(host):
    end = monotonic() + 5
    while monotonic() < end:
        if getattr(host.collector, "is_owner", True):
            return
        sleep(0.02)
    raise AssertionError("collector did not become owner")


def activate(monkeypatch, path, service, secret):
    monkeypatch.delenv("SP_SECURITY_DOMAIN", raising=False)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", service)
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", secret)


def test_legacy_identity_remains_when_configuration_is_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("SP_SECURITY_CONFIG", raising=False)
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'legacy.db'}"))
    with host.run():
        assert host.public_identity()["configuration_status"] == "legacy"
        assert host.public_identity()["correlation"] == "unverified"
        first = host.handle("local-admin", "synthetic-administrator")
        assert first == host.handle("local-admin", "synthetic-administrator")
        assert host.attribute_reference("local-admin", "synthetic-administrator") is False


def test_binding_rejects_a_changed_secret_and_keeps_the_previous_generation(tmp_path, monkeypatch):
    host, path, _secret = host_for(tmp_path, "hub", "synthetic-administrator")
    activate(monkeypatch, path, "hub", "synthetic-administrator")
    with host.run():
        assert host.binding_states["local.admin"] == "initialized"
        wait_owner(host)
        assert host.submit_use("local-admin", "synthetic-administrator") is True
    recorded = host.collector.store.get_generation("local.admin", 1, "epoch-1")["last_success"]
    assert recorded is not None
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "synthetic-administrator-rotated")
    restarted = SecurityHost(host.engine)
    with restarted.run():
        assert restarted.binding_states["local.admin"] == "mismatch"
        assert restarted.submit_use("local-admin", "synthetic-administrator-rotated") is True
    assert restarted.collector.store.get_generation("local.admin", 1, "epoch-1")["last_success"] == recorded


def test_matching_ids_do_not_prove_equal_secrets_across_services(tmp_path, monkeypatch):
    _host, path, _secret = host_for(tmp_path, "hub", "one-secret")
    other = tmp_path / "reference.db"
    activate(monkeypatch, path, "hub", "one-secret")
    left = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'hub.db'}"))
    with left.run():
        wait_owner(left)
        left.collector.submit(Use("local.admin", "203.0.113.10", 1, "epoch-1"))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "reference")
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "other-secret")
    right = SecurityHost(create_engine(f"sqlite:///{other}"))
    with right.run():
        assert left.binding_states["local.admin"] == "initialized"
        assert right.binding_states["local.admin"] == "initialized"
        assert right.public_identity()["correlation"] == "unverified"
        assert "one-secret" not in json.dumps(right.public_identity())
        assert right.collector.store.get_generation("local.admin", 1, "epoch-1")["last_success"] is None
    assert left.collector.store.get_generation("local.admin", 1, "epoch-1")["last_success"] is not None


def test_a_reused_epoch_does_not_start_another_generation(tmp_path, monkeypatch):
    host, path, secret = host_for(tmp_path, "hub", "synthetic-administrator")
    activate(monkeypatch, path, "hub", secret)
    with host.run():
        assert host.binding_states["local.admin"] == "initialized"
    loaded = json.loads(path.read_text())
    loaded["credentials"][0]["generation"] = 2
    path.write_text(json.dumps(loaded))
    restarted = SecurityHost(host.engine)
    with restarted.run():
        assert restarted.binding_states["local.admin"] == "unavailable"
        assert "synthetic-administrator" not in json.dumps(restarted.public_identity())
    with host.engine.connect() as db:
        rows = db.execute(text("SELECT generation, epoch FROM sp_security_binding")).all()
    assert rows == [(1, "epoch-1")]
    loaded["credentials"][0]["generation"] = 1
    loaded["credentials"][0]["epoch"] = "epoch-2"
    path.write_text(json.dumps(loaded))
    shifted = SecurityHost(host.engine)
    with shifted.run():
        assert shifted.binding_states["local.admin"] == "unavailable"
    with host.engine.connect() as db:
        rows = db.execute(text("SELECT generation, epoch FROM sp_security_binding")).all()
    assert rows == [(1, "epoch-1")]


def test_configuration_rejects_a_repeated_epoch(tmp_path, monkeypatch):
    path = tmp_path / "dup.json"
    write_config(path)
    body = json.loads(path.read_text())
    body["credentials"].append({
        **body["credentials"][0],
        "id": "local.viewer",
        "principal_id": "local-viewer",
        "secret_env": "DBMAP_VIEWER_TOKEN",
    })
    path.write_text(json.dumps(body))
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    loaded = load_security_config()
    assert loaded.status == "invalid"
    assert loaded.config is None


def test_rotation_and_rollback_keep_separate_usage(tmp_path, monkeypatch):
    host, path, _secret = host_for(tmp_path, "hub", "generation-one")
    activate(monkeypatch, path, "hub", "generation-one")
    with host.run():
        wait_owner(host)
        host.submit_use("local-admin", "generation-one")
    loaded = json.loads(path.read_text())
    loaded["credentials"][0]["generation"] = 2
    loaded["credentials"][0]["epoch"] = "epoch-2"
    path.write_text(json.dumps(loaded))
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "generation-two")
    rotated = SecurityHost(host.engine)
    with rotated.run():
        assert rotated.binding_states["local.admin"] == "initialized"
        wait_owner(rotated)
        rotated.submit_use("local-admin", "generation-two")
    loaded["credentials"][0]["generation"] = 1
    loaded["credentials"][0]["epoch"] = "epoch-1"
    path.write_text(json.dumps(loaded))
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "generation-one")
    restored = SecurityHost(host.engine)
    with restored.run():
        assert restored.binding_states["local.admin"] == "established"
        wait_owner(restored)
        restored.submit_use("local-admin", "generation-one")
    store = host.collector.store
    assert store.get_generation("local.admin", 1, "epoch-1")["last_success"] is not None
    assert store.get_generation("local.admin", 2, "epoch-2")["last_success"] is not None


def test_established_at_follows_the_generation_and_not_creation(tmp_path, monkeypatch):
    host, path, _secret = host_for(tmp_path, "hub", "synthetic-administrator")
    activate(monkeypatch, path, "hub", "synthetic-administrator")
    with host.run():
        view = host.configured_view(host.configured_credentials()[0])
        assert view.binding_state == "initialized"
        assert view.created_at is None
        assert view.rotated_at is None
        assert view.established_at is not None
        first = view.established_at
    restarted = SecurityHost(host.engine)
    with restarted.run():
        view = restarted.configured_view(restarted.configured_credentials()[0])
        assert view.binding_state == "established"
        assert view.established_at == first
        assert view.created_at is None
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "replacement-secret")
    mismatched = SecurityHost(host.engine)
    with mismatched.run():
        view = mismatched.configured_view(mismatched.configured_credentials()[0])
        assert view.binding_state == "mismatch"
        assert view.established_at is None
        assert view.created_at is None
    loaded = json.loads(path.read_text())
    loaded["credentials"][0]["generation"] = 2
    loaded["credentials"][0]["epoch"] = "epoch-2"
    path.write_text(json.dumps(loaded))
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "generation-two")
    rotated = SecurityHost(host.engine)
    with rotated.run():
        view = rotated.configured_view(rotated.configured_credentials()[0])
        assert view.binding_state == "initialized"
        assert view.established_at is not None
        assert view.established_at != first
        assert view.created_at is None
        assert view.rotated_at is None


def test_database_replacement_initializes_without_claiming_history(tmp_path, monkeypatch):
    host, path, _secret = host_for(tmp_path, "hub", "synthetic-administrator")
    activate(monkeypatch, path, "hub", "synthetic-administrator")
    with host.run():
        assert host.binding_states["local.admin"] == "initialized"
    replaced = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'replaced.db'}"))
    with replaced.run():
        assert replaced.binding_states["local.admin"] == "initialized"
        assert replaced.public_identity()["configuration_detail"] is None


def test_unsupported_and_invalid_configuration_do_not_replace_legacy_ids(tmp_path, monkeypatch):
    host, path, _secret = host_for(tmp_path, "hub", "synthetic-administrator", schema=2)
    activate(monkeypatch, path, "hub", "synthetic-administrator")
    with host.run():
        assert host.public_identity()["configuration_status"] == "unsupported"
        assert host.attribute_reference("local-admin", "synthetic-administrator") is False
        assert host.handle("local-admin", "synthetic-administrator")
    path.write_text("{")
    invalid = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'invalid.db'}"))
    with invalid.run():
        assert invalid.public_identity()["configuration_status"] == "invalid"
        assert "synthetic-administrator" not in json.dumps(invalid.public_identity())


def test_binding_history_is_bounded(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bindings.db'}")
    store = BindingStore(engine)
    store.migrate()
    key = b"\x22" * 32
    active = set()
    for generation in range(1, BINDING_HISTORY + 6):
        credential = ConfiguredCredential(
            id="local.admin", principal_id="local-admin", generation=generation,
            epoch=f"epoch-{generation}", secret_env="DBMAP_ADMIN_TOKEN",
            purpose="administration", method="bearer", direction="inbound",
        )
        active = {(credential.id, credential.generation, credential.epoch)}
        assert store.evaluate(key, "local-01", credential, f"secret-{generation}", active) == "initialized"
    with engine.connect() as db:
        retained = db.scalar(text("SELECT COUNT(*) FROM sp_security_binding"))
    assert retained == BINDING_HISTORY + 1


def _integration_config(path: Path) -> None:
    body = {
        "schema_version": 1,
        "domain": "local-01",
        "participants": [{"service": "hub", "base_path": "/api/v1/security"}],
        "credentials": [
            {
                "id": "local.admin", "principal_id": "local-admin", "generation": 1,
                "epoch": "epoch-1", "secret_env": "DBMAP_ADMIN_TOKEN",
                "purpose": "administration", "method": "bearer", "direction": "inbound",
            },
            {
                "id": "local.regional-inbound", "principal_id": "regional-service",
                "generation": 1, "epoch": "regional-inbound-1",
                "secret_env": "DBMAP_REGIONAL_TOKEN", "purpose": "peer integration",
                "method": "bearer", "direction": "inbound", "optional": True,
            },
            {
                "id": "local.regional-outbound", "principal_id": "outbound-regional",
                "generation": 1, "epoch": "regional-outbound-1",
                "secret_env": "DBMAP_REGIONAL_HUB_TOKEN", "purpose": "peer synchronization",
                "method": "bearer", "direction": "outbound", "optional": True,
            },
        ],
    }
    path.write_text(json.dumps(body))


def test_optional_integration_credentials_stay_absent_until_configured(tmp_path, monkeypatch):
    path = tmp_path / "optional.json"
    _integration_config(path)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "synthetic-administrator")
    monkeypatch.delenv("DBMAP_REGIONAL_TOKEN", raising=False)
    monkeypatch.delenv("DBMAP_REGIONAL_HUB_TOKEN", raising=False)
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'optional.db'}"))
    with host.run():
        assert "local.regional-inbound" not in host.binding_states
        assert host.configuration_warnings == []
        inbound = host.configured_view(host.configured_credentials()[1])
        outbound = host.configured_view(host.configured_credentials()[2], connected=True)
        assert inbound.status == "absent"
        assert outbound.status == "absent"
        assert "synthetic-administrator" not in json.dumps(host.public_identity())
    with host.engine.connect() as db:
        rows = db.execute(text("SELECT credential_id FROM sp_security_binding")).all()
    assert [row[0] for row in rows] == ["local.admin"]


def test_optional_conflict_disables_only_the_optional_credential(tmp_path, monkeypatch):
    path = tmp_path / "conflict.json"
    _integration_config(path)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "shared-synthetic-secret")
    monkeypatch.setenv("DBMAP_REGIONAL_TOKEN", "shared-synthetic-secret")
    monkeypatch.delenv("DBMAP_REGIONAL_HUB_TOKEN", raising=False)
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'conflict.db'}"))
    with host.run():
        assert host.binding_states["local.admin"] == "initialized"
        assert "local.regional-inbound" not in host.binding_states
        view = host.configured_view(host.configured_credentials()[1])
        assert view.status == "disabled"
        assert view.binding_state == "unavailable"
        detail = host.public_identity()["configuration_detail"]
        assert "DBMAP_REGIONAL_TOKEN is disabled because it matches DBMAP_ADMIN_TOKEN" in detail
        assert "shared-synthetic-secret" not in detail
        assert host.submit_use("regional-service", "shared-synthetic-secret") is True
    usage = host.collector.store.get_generation("local.regional-inbound", 1, "regional-inbound-1")
    assert usage["last_success"] is None


def test_outbound_use_records_generation_without_a_source_address(tmp_path, monkeypatch):
    path = tmp_path / "outbound.json"
    _integration_config(path)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "synthetic-administrator")
    monkeypatch.setenv("DBMAP_REGIONAL_HUB_TOKEN", "synthetic-outbound")
    monkeypatch.delenv("DBMAP_REGIONAL_TOKEN", raising=False)
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'outbound.db'}"))
    with host.run():
        wait_owner(host)
        assert host.binding_states["local.regional-outbound"] == "initialized"
        assert host.submit_use("outbound-regional", "synthetic-outbound") is True
    usage = host.collector.store.get_generation("local.regional-outbound", 1, "regional-outbound-1")
    assert usage["last_success"] is not None
    assert usage["recent_source_ips"] == []


def test_policy_gap_is_separate_from_authentication_failures(tmp_path):
    store = UsageStore(create_engine(f"sqlite:///{tmp_path / 'policy.db'}"))
    audit = AuditStore(store.engine)
    store.migrate()
    audit.migrate()
    collector = UsageCollector(store, audit=audit, interval=0.01)
    collector.submit(PolicyGap())
    collector.start()
    collector.stop(wait=True)
    assert collector.coverage()["policy_unavailable_since_start"] == 1
    assert [event.kind for event in audit.recent(10)] == ["policy"]
    assert audit.recent(10)[0].outcome == "unavailable"


def service_process(service, database, secret, config, pipe):
    import os
    os.environ["SP_SECURITY_CONFIG"] = str(config)
    os.environ["SP_SECURITY_SERVICE_ID"] = service
    os.environ["DBMAP_ADMIN_TOKEN"] = secret
    service_host = SecurityHost(create_engine(f"sqlite:///{database}"))
    with service_host.run():
        state = service_host.binding_states["local.admin"]
        service_id = service_host.public_identity()["service_id"]
        end = monotonic() + 5
        while monotonic() < end and not service_host.collector.is_owner:
            sleep(0.02)
        service_host.submit_use("local-admin", secret)
    pipe.send((state, service_id))
    pipe.close()


def test_two_processes_own_separate_collectors(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    config = tmp_path / "shared.json"
    write_config(config)

    results = []
    processes = []
    for service, secret in (("hub", "shared-secret"), ("reference", "shared-secret")):
        parent, child = ctx.Pipe()
        process = ctx.Process(
            target=service_process,
            args=(service, tmp_path / f"{service}.db", secret, config, child),
        )
        process.start()
        child.close()
        processes.append((process, parent))
    for process, parent in processes:
        assert parent.poll(20)
        results.append(parent.recv())
        process.join(5)
        assert process.exitcode == 0
    assert {item[1] for item in results} == {"hub", "reference"}
    assert {item[0] for item in results} == {"initialized"}
    for service in ("hub", "reference"):
        recorded = UsageStore(create_engine(f"sqlite:///{tmp_path / service}.db"))
        assert recorded.get_generation("local.admin", 1, "epoch-1")["last_success"] is not None
