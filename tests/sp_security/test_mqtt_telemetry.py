"""MQTT telemetry stays on the existing usage and audit collectors."""

import os
import socket
import struct
import time
from datetime import UTC, datetime, timedelta

import pytest
from sensor_platform.security.audit import AuditStore
from sensor_platform.security.contracts import Credential, Inventory
from sensor_platform.security.mqtt_telemetry import (
    CAPACITY,
    EXCLUDED,
    EXCLUDED_LIMIT,
    KIND_BEACON,
    KIND_CONNECT,
    KIND_DENIAL,
    MAX_LIST_BYTES,
    OPEN_ROTATIONS,
    STATE_EMPTY,
    STATE_EXCLUDED,
    STATE_ROTATING,
    STATE_STABLE,
    UNATTRIBUTED,
    BrokerTelemetry,
    encode_datagram,
    seal,
)
from sensor_platform.security.usage import UsageCollector, UsageStore
from sqlalchemy import create_engine, text


def _collector(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'mqtt.db'}")
    store = UsageStore(engine)
    audit = AuditStore(engine)
    store.migrate()
    audit.migrate()
    return engine, UsageCollector(store, audit=audit)


def _names():
    return {"mqtt-1": "ear-1"}


def _telemetry(tmp_path, collector, engine):
    channel = BrokerTelemetry(
        tmp_path / "share", collector, engine, os.getuid(),
        credential_for=lambda username, reference: "mqtt-1" if reference == f"{username}/issued" else None,
        username_for=lambda credential_id: _names().get(credential_id),
    )
    channel.start()
    return channel


def _packet(
    channel, kind, username, reference, sequence=1, address="203.0.113.10",
    counters=(1, 1, 0, 0, 1, 0, 0, 0),
):
    occurred = datetime.now(UTC) - timedelta(seconds=1)
    payload = encode_datagram(
        kind=kind, instance=b"0123456789abcdef", sequence=sequence,
        occurred_ms=int(occurred.timestamp() * 1000),
        username=username, address=address, port=8883, reference=reference,
        counters=counters,
    )
    return seal(channel.key, payload), occurred


def test_stable_connect_records_one_use_and_denial_has_no_credential(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        assert channel.snapshot.publish("ear-1", "ear-1/issued", STATE_STABLE)
        connect, occurred = _packet(channel, KIND_CONNECT, "ear-1", "ear-1/issued")
        denial, _when = _packet(channel, KIND_DENIAL, "ear-1", "", 2)
        missing, _when = _packet(channel, KIND_DENIAL, "", "", 3)
        channel.receive_packet(connect, os.getuid())
        channel.receive_packet(denial, os.getuid())
        channel.receive_packet(missing, os.getuid())
        collector.flush_ready()
        usage = collector.store.get("mqtt-1")
        expected = datetime.fromtimestamp(int(occurred.timestamp() * 1000) / 1000, UTC)
        assert usage["last_success"] == expected.isoformat()
        assert usage["recent_source_ips"][0]["address"] == "203.0.113.10"
        assert channel.unattributed == 0
        assert channel.excluded == 0
        assert channel.partial is False
        denials = collector.audit.recent(10)
        assert len(denials) == 2
        assert {row.credential_id for row in denials} == {None}
        assert {row.reason for row in denials} == {None, "credential_missing"}
        assert {row.protocol for row in denials} == {"mqtt"}
    finally:
        channel.stop()


def test_rotation_and_bad_reference_create_no_use(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        channel.snapshot.publish("ear-1", "", STATE_ROTATING)
        unattributed, _when = _packet(channel, KIND_CONNECT, "ear-1", UNATTRIBUTED)
        malformed, _when = _packet(channel, KIND_CONNECT, "ear-1", "other/issued", 2)
        channel.receive_packet(unattributed, os.getuid())
        channel.receive_packet(malformed, os.getuid())
        collector.flush_ready()
        assert collector.store.get("mqtt-1")["last_success"] is None
        assert channel.unattributed == 1
        assert channel.rejected == 1
        assert channel.partial is True
    finally:
        channel.stop()


def test_excluded_management_traffic_does_not_degrade_coverage(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        channel.exclude(("monitor", "listener"))
        assert channel.snapshot.read("monitor") == (STATE_EXCLUDED, "")
        connect, _when = _packet(channel, KIND_CONNECT, "monitor", EXCLUDED)
        beacon, _when = _packet(
            channel, KIND_BEACON, "", "", 2, counters=(2, 2, 0, 0, 1, 0, 0, 1),
        )
        channel.receive_packet(connect, os.getuid())
        channel.receive_packet(beacon, os.getuid())
        collector.flush_ready()
        assert collector.store.get("mqtt-1")["last_success"] is None
        assert channel.excluded == 1
        assert channel.unattributed == 0
        assert channel.partial is False
        assert channel.broker_tracking() == "available"
        overview = channel.overview()
        assert overview["broker_excluded_connects"] == 1
        assert overview["broker_unattributed_connects"] == 0
        assert overview["broker_dropped_connects"] == 0
    finally:
        channel.stop()


def test_unknown_identity_is_not_treated_as_excluded(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        missing, _when = _packet(channel, KIND_CONNECT, "stranger", UNATTRIBUTED)
        claimed, _when = _packet(channel, KIND_CONNECT, "stranger", EXCLUDED, 2)
        channel.receive_packet(missing, os.getuid())
        channel.receive_packet(claimed, os.getuid())
        collector.flush_ready()
        assert collector.store.get("mqtt-1")["last_success"] is None
        assert channel.unattributed == 2
        assert channel.excluded == 0
        assert channel.partial is True
    finally:
        channel.stop()


def test_inconsistent_reference_remains_an_attribution_failure(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        channel.snapshot.publish("ear-1", "ear-1/issued", STATE_STABLE)
        packet, _when = _packet(channel, KIND_CONNECT, "ear-1", "ear-1/other")
        channel.receive_packet(packet, os.getuid())
        collector.flush_ready()
        assert collector.store.get("mqtt-1")["last_success"] is None
        assert channel.unattributed == 1
        assert channel.excluded == 0
        assert channel.partial is True
    finally:
        channel.stop()


def test_exclusion_does_not_replace_a_credential_slot(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        channel.snapshot.publish("ear-1", "ear-1/issued", STATE_STABLE)
        channel.snapshot.publish("ear-2", "", STATE_ROTATING)
        channel.exclude(("ear-1", "ear-2", "monitor"))
        assert channel.snapshot.read("ear-1") == (STATE_STABLE, "ear-1/issued")
        assert channel.snapshot.read("ear-2") == (STATE_ROTATING, "")
        assert channel.snapshot.read("monitor") == (STATE_EXCLUDED, "")
        with pytest.raises(RuntimeError, match="too many excluded MQTT identities"):
            channel.exclude(tuple(f"user-{index}" for index in range(EXCLUDED_LIMIT + 1)))
    finally:
        channel.stop()


def test_drops_and_unattributed_recover_on_a_quiet_beacon(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        first, _when = _packet(channel, KIND_BEACON, "", "", 1, counters=(0, 0, 0, 0, 1, 0, 0, 0))
        dropped, _when = _packet(channel, KIND_BEACON, "", "", 2, counters=(1, 0, 2, 0, 2, 0, 0, 0))
        quiet_drop, _when = _packet(channel, KIND_BEACON, "", "", 3, counters=(1, 0, 2, 0, 3, 0, 0, 4))
        channel.receive_packet(first, os.getuid())
        assert channel.partial is False
        channel.receive_packet(dropped, os.getuid())
        assert channel.partial is True
        assert channel.broker_tracking() == "partial"
        assert channel.overview()["broker_dropped_connects"] == 2
        channel.receive_packet(quiet_drop, os.getuid())
        assert channel.partial is False
        assert channel.broker_tracking() == "available"
        assert channel.overview()["broker_excluded_connects"] == 4
        missed, _when = _packet(channel, KIND_CONNECT, "stranger", UNATTRIBUTED, 4)
        channel.receive_packet(missed, os.getuid())
        assert channel.partial is True
        grown, _when = _packet(channel, KIND_BEACON, "", "", 5, counters=(2, 1, 2, 1, 4, 0, 0, 4))
        recovered, _when = _packet(channel, KIND_BEACON, "", "", 6, counters=(2, 1, 2, 1, 5, 0, 0, 4))
        channel.receive_packet(grown, os.getuid())
        assert channel.partial is True
        channel.receive_packet(recovered, os.getuid())
        assert channel.partial is False
        assert channel.overview()["broker_unattributed_connects"] == 1
        assert channel.broker_tracking() == "available"
    finally:
        channel.stop()


def test_replay_and_wrong_uid_are_rejected(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        packet, _when = _packet(channel, KIND_BEACON, "", "")
        channel.receive_packet(packet, os.getuid())
        channel.receive_packet(packet, os.getuid())
        channel.receive_packet(packet, os.getuid() + 1)
        assert channel.rejected == 2
        assert channel.broker_tracking() == "available"
    finally:
        channel.stop()


def test_socket_rejects_a_datagram_without_credentials(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        client.connect(str(channel.socket_path))
        packet, _when = _packet(channel, KIND_BEACON, "", "")
        client.send(packet)
        client.close()
        for _ in range(50):
            if channel.last_beacon is not None or channel.rejected:
                break
            time.sleep(0.02)
        assert channel.last_beacon is not None
        assert channel.rejected == 0
    finally:
        channel.stop()


def test_cache_over_capacity_stays_incomplete(tmp_path):
    engine, collector = _collector(tmp_path)
    clients = [{"username": f"user-{index}", "connections": []} for index in range(4097)]

    def listing():
        return {"totalCount": len(clients), "clients": clients}

    channel = BrokerTelemetry(
        tmp_path / "share", collector, engine, os.getuid(),
        credential_for=lambda *_args: None, username_for=lambda _credential: None,
        list_clients=listing,
    )
    channel.refresh_cache(0)
    assert channel.cache_state == "unknown"
    channel._have_complete = True
    channel._clients = {"kept": {"disabled": False, "connections": 0}}
    channel._last_refresh = 0
    channel.refresh_cache(31)
    assert channel.cache_state == "incomplete"


def test_password_command_is_not_repeated_or_stored(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    calls = []
    state = {"reference": ""}

    def command(body):
        calls.append(body["command"])
        assert "password" not in str(channel.rotations.rows())
        if body["command"] == "getClient" and state["reference"] == "" and calls.count("getClient") == 1:
            return {"error": "Client not found"}
        if body["command"] == "createClient":
            state["reference"] = body["textdescription"]
            return {}
        if body["command"] == "getClient":
            return {"data": {"client": {"username": body["username"], "textdescription": state["reference"]}}}
        return {}

    try:
        assert channel.install_client(
            command, username="ear-1", password="not-stored", roles=[], new_reference="ear-1/issued",
        ) == "installed"
        assert calls == ["getClient", "createClient", "getClient"]
        with engine.connect() as db:
            stored = db.execute(text(
                "SELECT previous_reference, new_reference FROM sp_security_mqtt_rotation"
            )).fetchall()
        assert stored == [("", "ear-1/issued")]
        assert "not-stored" not in str(stored)
        channel.finish("ear-1")
        assert channel.snapshot.read("ear-1") == (STATE_STABLE, "ear-1/issued")
    finally:
        channel.stop()


def test_failed_install_leaves_the_previous_reference_stable(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    commands = []

    def command(body):
        commands.append(body["command"])
        if body["command"] == "modifyClient":
            return {"error": "rejected"}
        return {"data": {"client": {"username": "ear-1", "textdescription": "ear-1/old"}}}

    try:
        assert channel.install_client(
            command, username="ear-1", password="secret", roles=[], new_reference="ear-1/new",
        ) == "unchanged"
        assert commands.count("modifyClient") == 1
        assert channel.snapshot.read("ear-1") == (STATE_STABLE, "ear-1/old")
        assert channel.rotations.get("ear-1") is None
    finally:
        channel.stop()


def test_disable_and_enable_keep_the_credential_identity(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sensor_platform.security.api import security_router

    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        channel.last_beacon = datetime.now(UTC)
        channel.cache_state = "current"
        channel._clients = {"ear-1": {"disabled": False, "connections": 0}}
        credential = Credential(
            id="mqtt-1", principal_id="node", purpose="device broker access",
            method="mqtt password", direction="inbound", status="issued",
        )
        inventory = Inventory(
            principals=lambda: (), credentials=lambda: (credential,), policies=lambda: (),
        )
        app = FastAPI()
        app.include_router(security_router(
            inventory, lambda: None, collector, AuditStore(engine), broker=channel,
        ))
        client = TestClient(app)
        enabled = client.get("/api/v1/security/credentials/mqtt-1").json()
        channel._clients["ear-1"]["disabled"] = True
        disabled = client.get("/api/v1/security/credentials/mqtt-1").json()
        channel._clients["ear-1"]["disabled"] = False
        restored = client.get("/api/v1/security/credentials/mqtt-1").json()
        assert [enabled["id"], disabled["id"], restored["id"]] == ["mqtt-1", "mqtt-1", "mqtt-1"]
        assert [enabled["status"], disabled["status"], restored["status"]] == ["issued", "issued", "issued"]
        assert [enabled["broker_status"], disabled["broker_status"], restored["broker_status"]] == [
            "enabled", "disabled", "enabled",
        ]
    finally:
        channel.stop()


def test_recover_after_crash_before_commit(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    calls = []

    def command(body):
        calls.append(body["command"])
        return {"data": {"client": {"username": "ear-1", "textdescription": "ear-1/new"}}}

    try:
        channel.rotations.insert("ear-1", "ear-1/old", "ear-1/new")
        channel.publish("ear-1", "", STATE_ROTATING)
        channel.recover(command)
        assert calls == ["getClient"]
        assert channel.rotations.get("ear-1")["phase"] == "installed"
        assert channel.snapshot.read("ear-1") == (STATE_ROTATING, "")
        packet, _when = _packet(channel, KIND_CONNECT, "ear-1", UNATTRIBUTED, 6)
        channel.receive_packet(packet, os.getuid())
        collector.flush_ready()
        assert collector.store.get("mqtt-1")["last_success"] is None
        channel.finish("ear-1")
        assert channel.rotations.get("ear-1") is None
        assert channel.snapshot.read("ear-1") == (STATE_STABLE, "ear-1/new")
    finally:
        channel.stop()


def test_recover_restores_the_previous_reference_when_the_password_was_not_applied(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)

    def command(body):
        assert body["command"] == "getClient"
        return {"data": {"client": {"username": "ear-1", "textdescription": "ear-1/old"}}}

    try:
        channel.rotations.insert("ear-1", "ear-1/old", "ear-1/new")
        channel.publish("ear-1", "", STATE_ROTATING)
        channel.recover(command)
        assert channel.rotations.get("ear-1") is None
        assert channel.snapshot.read("ear-1") == (STATE_STABLE, "ear-1/old")
    finally:
        channel.stop()


def test_torn_slot_and_full_table_create_no_use(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        assert channel.snapshot.publish("ear-1", "ear-1/issued", STATE_STABLE)
        offset = channel.snapshot._offset(channel.snapshot._index["ear-1"])
        sequence = struct.unpack_from("<Q", channel.snapshot.map, offset)[0]
        struct.pack_into("<Q", channel.snapshot.map, offset, sequence + 1)
        assert channel.snapshot.read("ear-1") == (STATE_EMPTY, "")
        for index in range(CAPACITY):
            channel.publish(f"slot-{index}", f"slot-{index}/issued", STATE_STABLE)
        assert channel.full_table == 1
        packet, _when = _packet(channel, KIND_CONNECT, "ear-1", UNATTRIBUTED, 4)
        channel.receive_packet(packet, os.getuid())
        collector.flush_ready()
        assert collector.store.get("mqtt-1")["last_success"] is None
        assert channel.unattributed == 1
    finally:
        channel.stop()


def test_rotation_cache_and_list_bounds(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        for index in range(OPEN_ROTATIONS):
            channel.rotations.insert(f"user-{index}", "", f"user-{index}/next")
        with pytest.raises(RuntimeError, match="too many open MQTT rotations"):
            channel.install_client(
                lambda _body: {}, username="overflow", password="secret", roles=[],
                new_reference="overflow/next",
            )
        oversized = {"totalCount": 1, "clients": [{"username": "ear-1", "pad": "x" * MAX_LIST_BYTES}]}
        channel.list_clients = lambda: oversized
        channel.refresh_cache(0)
        assert channel.cache_state == "unknown"
        collector.service_id = "hub"
        denial, _when = _packet(channel, KIND_DENIAL, "ear-1", "", 8)
        channel.receive_packet(denial, os.getuid())
        collector.flush_ready()
        stored = collector.audit.recent(5)
        assert stored[0].service_id == "hub"
        assert stored[0].protocol == "mqtt"
        assert stored[0].credential_id is None
    finally:
        channel.stop()


def test_detail_keeps_broker_fields_off_the_list(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sensor_platform.security.api import security_router

    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    try:
        channel.last_beacon = datetime.now(UTC)
        channel.cache_state = "current"
        channel._clients = {"ear-1": {"disabled": False, "connections": 1}}
        credential = Credential(
            id="mqtt-1", principal_id="node", purpose="device broker access",
            method="mqtt password", direction="inbound", status="issued",
        )
        inventory = Inventory(
            principals=lambda: (), credentials=lambda: (credential,), policies=lambda: (),
        )
        app = FastAPI()
        app.include_router(security_router(
            inventory, lambda: None, collector, AuditStore(engine), broker=channel,
        ))
        client = TestClient(app)
        listed = client.get("/api/v1/security/credentials?page=1").json()
        assert "broker_status" not in listed["items"][0]
        assert "usage_state" not in listed["items"][0]
        detail = client.get("/api/v1/security/credentials/mqtt-1").json()
        assert detail["broker_status"] == "enabled"
        assert detail["session_state"] == "connected"
        assert detail["status"] == "issued"
        overview = client.get("/api/v1/security/overview").json()
        assert overview["broker_tracking"] == "available"
    finally:
        channel.stop()


@pytest.mark.parametrize("host_commits", [False, True])
def test_prepared_rotation_recovers_on_either_side_of_host_commit(tmp_path, host_commits):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    client = {"reference": "ear-1/old"}
    with engine.begin() as db:
        db.execute(text("CREATE TABLE fixture_host_credential (reference TEXT)"))
        db.execute(text("INSERT INTO fixture_host_credential VALUES ('ear-1/old')"))

    def command(body):
        name = body["command"]
        if name == "getClient":
            if client["reference"] is None:
                return {"error": "Client not found"}
            return {"data": {"client": {"textdescription": client["reference"]}}}
        if name in ("modifyClient", "createClient"):
            client["reference"] = body["textdescription"]
        elif name == "deleteClient":
            client["reference"] = None
        return {}

    def committed_reference(_username):
        with engine.connect() as db:
            return db.scalar(text("SELECT reference FROM fixture_host_credential"))

    try:
        # Prepare before the real SQLite writer acquires its lock; apply cannot use a second writer.
        intent = channel.prepare_client(command, username="ear-1", new_reference="ear-1/new")
        with pytest.raises(RuntimeError, match="already open"):
            channel.prepare_client(command, username="ear-1", new_reference="ear-1/other")
        with engine.connect() as host:
            host.execute(text("BEGIN IMMEDIATE"))
            assert channel.apply_prepared_client(
                command, intent=intent, password="synthetic", roles=[],
            ) == "installed"
            assert channel.rotations.get("ear-1")["phase"] == "open"
            host.execute(text("UPDATE fixture_host_credential SET reference='ear-1/new'"))
            if host_commits:
                host.commit()
            else:
                host.rollback()
        # Simulate restart without finalization. Recovery must use the persisted product reference.
        channel.recover(command, committed_reference)
        assert channel.rotations.get("ear-1") is None
        if host_commits:
            assert client["reference"] == "ear-1/new"
            assert channel.snapshot.read("ear-1") == (STATE_STABLE, "ear-1/new")
        else:
            assert client["reference"] is None
            assert channel.snapshot.read("ear-1") == (STATE_EMPTY, "")
            retry = channel.prepare_client(command, username="ear-1", new_reference="ear-1/retry")
            assert retry["previous_reference"] == ""
            assert channel.apply_prepared_client(command, intent=retry, password="another", roles=[]) == "installed"
    finally:
        channel.stop()


def test_prepared_rotation_updates_existing_client_without_a_reference(tmp_path):
    engine, collector = _collector(tmp_path)
    channel = _telemetry(tmp_path, collector, engine)
    client = {}

    def command(body):
        if body["command"] == "getClient":
            return {"data": {"client": client}}
        assert body["command"] == "modifyClient"
        client["textdescription"] = body["textdescription"]
        return {}

    try:
        intent = channel.prepare_client(command, username="ear-1", new_reference="ear-1/current")
        assert channel.apply_prepared_client(
            command, intent=intent, password="synthetic", roles=[],
        ) == "installed"
        assert channel.resolve_prepared_client(command, "ear-1", "ear-1/current")
    finally:
        channel.stop()
