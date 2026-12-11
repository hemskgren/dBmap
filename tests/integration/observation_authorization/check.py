"""Confirm real broker authorization without a Hub process or database."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from types import SimpleNamespace
from uuid import uuid4

import paho.mqtt.client as mqtt
from app import mqtt_security
from sensor_platform.device_management import reconcile_administrative_lifecycle
from sensor_platform.security.mqtt import (
    BrokerControl,
    control_command,
)

TOPIC = "esp-ear/local/+/observation"
PASSWORD = "fixture-device-password"


class Peer:
    def __init__(self, port: int, ca: str, username: str):
        self.events = Queue()
        self.connected = Queue()
        self.subscribed = Queue()
        self.published = Queue()
        self.disconnected = Queue()
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id=f"fixture-{uuid4().hex}", protocol=mqtt.MQTTv5,
        )
        self.client.username_pw_set(username, PASSWORD)
        self.client.tls_set(ca_certs=ca)
        self.client.on_connect = lambda c, u, f, reason, p: self.connected.put(reason)
        self.client.on_message = lambda c, u, m: self.events.put((m.topic, json.loads(m.payload)))
        self.client.on_subscribe = lambda c, u, mid, reasons, p: self.subscribed.put(reasons)
        self.client.on_publish = lambda c, u, mid, reason, p: self.published.put(reason)
        self.client.on_disconnect = lambda c, u, flags, reason, p: self.disconnected.put(reason)
        self.client.connect("localhost", port, keepalive=10)
        self.client.loop_start()

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()

    def send(self, topic, node_id):
        return self.send_payload(topic, {"node_id": node_id})

    def send_payload(self, topic, payload):
        self.client.publish(topic, json.dumps(payload), qos=1)
        return self.published.get(timeout=5)


def _empty_l0() -> dict:
    return {
        "schema": "l0",
        "version": 1,
        "band_plan_version": 1,
        "crest_threshold_version": 1,
        "crest_threshold_db": 12.0,
        "mic_index": 0,
        "sample_rate_hz": 16000,
        "analysis_window_ms": 1000,
        "window_count": 0,
        "clipped_window_count": 0,
        "n_crest": 0,
        "rms": {"mean_dbfs": None, "min_dbfs": None, "max_dbfs": None},
        "bands": {
            "mean_dbfs": [None, None, None, None],
            "fraction": [None, None, None, None],
        },
        "hl": {"mean_db": None},
        "t1": {"rms_stdev_db": None, "rms_range_db": None},
        "t2": {"rms_slope_db_per_s": None},
        "t3": {
            "crest_max_db": None,
            "high_crest_count": None,
            "high_crest_rate": None,
        },
        "t6": {"hl_slope_db_per_s": None},
    }


def report(node: str, sequence: int) -> dict:
    return {
        "protocol_version": 1, "message_type": "observation",
        "identity": {
            "node_id": node, "observation_id": "ce2c69a6-252c-4c62-8357-07f7d99b76ae",
            "sequence_number": sequence,
        },
        "context": {
            "event_time_utc": datetime.now(UTC).isoformat(),
            "capture_timestamp_monotonic_us": sequence, "timing_quality": "estimated",
            "timestamp_uncertainty_ms": 10, "interval_duration_ms": 1000,
            "episode_duration_ms": 1000, "emission_kind": "periodic",
        },
        "acoustic": {"signal_level_dbfs": -50, "measurements": _empty_l0()},
        "spatial": {},
    }


def main(port: int, ca: str) -> None:
    broker = BrokerControl("localhost", port, ca, "fixture-admin", "fixture-admin-password")
    command = partial(control_command, broker)
    for attempt in range(30):
        try:
            assert not command({"command": "listClients"}).get("error")
            break
        except mqtt_security.MqttSecurityError:
            if attempt == 29:
                raise
            time.sleep(0.1)
    mqtt_security._command = command
    mqtt_security.ensure_broker_security()
    mqtt_security.ensure_observations_reader(command, PASSWORD)
    mqtt_security.ensure_node_security("ear", "EAR-001", PASSWORD)
    mqtt_security.ensure_node_security("output", "OUT-001", PASSWORD)

    peers = []
    def connect(username):
        peer = Peer(port, ca, username)
        peers.append(peer)
        return peer

    own = "esp-ear/local/ear-001/observation"
    other = "esp-ear/local/ear-002/observation"
    try:
        subscriber = connect("observations")
        assert not subscriber.connected.get(timeout=5).is_failure
        subscriber.client.subscribe(TOPIC, qos=1)
        assert not subscriber.subscribed.get(timeout=5)[0].is_failure
        assert connect("unknown-ear").connected.get(timeout=5).is_failure
        ear = connect("ear-001")
        output = connect("out-001")
        assert not ear.connected.get(timeout=5).is_failure
        assert not output.connected.get(timeout=5).is_failure
        assert not ear.send(own, "EAR-001").is_failure
        assert subscriber.events.get(timeout=5) == (own, {"node_id": "EAR-001"})
        assert ear.send(other, "EAR-002").is_failure
        assert output.send(own, "EAR-001").is_failure
        assert subscriber.send(own, "EAR-001").is_failure
        # The broker can authenticate a topic but cannot validate the application payload.
        assert not ear.send(own, "EAR-002").is_failure
        topic, payload = subscriber.events.get(timeout=5)
        assert mqtt_security.topic_root("ear", payload["node_id"]) + "/observation" != topic

        # The original publishing session is present at the time of deactivation.
        assert ear.client.is_connected()
        mqtt_security.set_node_security_active("ear", "EAR-001", active=False)
        ear.disconnected.get(timeout=5)
        assert mqtt_security.broker_lifecycle_matches("ear", "EAR-001", active=False)
        assert connect("ear-001").connected.get(timeout=5).is_failure
        try:
            subscriber.events.get(timeout=0.3)
        except Empty:
            pass
        else:
            raise AssertionError("an unauthorized report reached the subscriber")

        # Reconcile a deliberately stale fixture broker grant against persisted lifecycle.
        mqtt_security.set_node_security_active("ear", "EAR-001", active=True)
        device = SimpleNamespace(node_type="ear", node_id="EAR-001", lifecycle_state="deactivated")
        results = reconcile_administrative_lifecycle(
            [device], matches=mqtt_security.broker_lifecycle_matches,
            restore=mqtt_security.restore_node_security, security_error=mqtt_security.MqttSecurityError,
        )
        assert results[0]["confirmed"], results
        assert mqtt_security.broker_lifecycle_matches("ear", "EAR-001", active=False)
        assert connect("ear-001").connected.get(timeout=5).is_failure
        device.lifecycle_state = "active"
        results = reconcile_administrative_lifecycle(
            [device], matches=mqtt_security.broker_lifecycle_matches,
            restore=mqtt_security.restore_node_security, security_error=mqtt_security.MqttSecurityError,
        )
        assert results[0]["confirmed"], results
        active = connect("ear-001")
        assert not active.connected.get(timeout=5).is_failure
        assert not active.send(own, "EAR-001").is_failure
        assert subscriber.events.get(timeout=5) == (own, {"node_id": "EAR-001"})

        # Now hand the real read-only identity to the service, with no Hub process
        # or Hub database mounted anywhere in the Observation process.
        subscriber.close()
        root = Path(__file__).resolve().parents[3]
        imports = ":".join(str(path) for path in [
            root / "observations", root / "packages/sp-observation/src", root / "packages/sp-security/src",
        ])
        with subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("consumer.py")), str(port), ca],
            env={**os.environ, "PYTHONPATH": imports}, cwd=root / "observations",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as process:
            try:
                assert process.stdout.readline().strip() == "ready"
                for _ in range(50):
                    assert not active.send_payload(own, report("EAR-001", 7)).is_failure
                    process.stdin.write("list\n")
                    process.stdin.flush()
                    result = json.loads(process.stdout.readline())
                    if result["reports"]:
                        break
                    time.sleep(0.1)
                assert [row["identity"]["sequence_number"] for row in result["reports"]] == [7]
                assert not active.send_payload(own, report("EAR-002", 8)).is_failure
                assert active.send_payload(other, report("EAR-002", 9)).is_failure
                # A subsequent reference delivery acts as a FIFO barrier.
                assert not active.send_payload(own, report("EAR-001", 10)).is_failure
                for _ in range(40):
                    process.stdin.write("list\n")
                    process.stdin.flush()
                    result = json.loads(process.stdout.readline())
                    if result["reports"][0]["identity"]["sequence_number"] == 10:
                        break
                    time.sleep(0.1)
                assert [row["identity"]["sequence_number"] for row in result["reports"]] == [10, 7]
                print("Independent Observations process stored the two authorized reports and rejected identity substitution.")
            finally:
                process.stdin.write("stop\n")
                process.stdin.flush()
                process.wait(timeout=10)

    finally:
        for peer in peers:
            peer.close()
    print("Real broker verified topic isolation, session eviction, reconnect denial, and lifecycle reconciliation.")


if __name__ == "__main__":
    main(int(sys.argv[1]), sys.argv[2])
