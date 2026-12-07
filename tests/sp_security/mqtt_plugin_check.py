"""Disposable Mosquitto 2.1.4 check for the telemetry plugin.

This does not use the running Compose project. It builds the plugin inside the
pinned image, starts a separate broker, and checks success, denial, delivery,
and that a bad password is still refused.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from sensor_platform.security.audit import AuditStore
from sensor_platform.security.mqtt_telemetry import (
    STATE_ROTATING,
    STATE_STABLE,
    BrokerTelemetry,
)
from sensor_platform.security.usage import UsageCollector, UsageStore
from sqlalchemy import create_engine

IMAGE = "eclipse-mosquitto:2.1.4-alpine@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4"
ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "disposable-telemetry-secret-32xx"


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, text=True, capture_output=True, **kwargs)


def main() -> None:
    if shutil.which("docker") is None:
        raise SystemExit("docker is required")
    work = Path(tempfile.mkdtemp(prefix="sp-mqtt-telemetry-"))
    share = work / "share"
    certs = work / "certs"
    data = work / "data"
    share.mkdir()
    certs.mkdir()
    data.mkdir()
    container = f"sp-mqtt-telemetry-{os.getpid()}"
    try:
        run(["docker", "build", "-t", "sp-mqtt-telemetry-build", str(ROOT / "packages/sp-mqtt-telemetry")])
        create = run(["docker", "create", "--name", f"{container}-so", "sp-mqtt-telemetry-build"])
        run(["docker", "cp", f"{create.stdout.strip()}:/sp-mqtt-telemetry.so", str(work / "plugin.so")])
        run(["docker", "rm", create.stdout.strip()])
        run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-keyout", str(certs / "ca.key"), "-out", str(certs / "ca.crt"),
            "-subj", "/CN=sp-mqtt-telemetry-ca",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        ])
        run([
            "openssl", "req", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(certs / "mosquitto.key"), "-out", str(certs / "server.csr"),
            "-subj", "/CN=127.0.0.1",
        ])
        ext = certs / "server.ext"
        ext.write_text("subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n")
        run([
            "openssl", "x509", "-req", "-in", str(certs / "server.csr"),
            "-CA", str(certs / "ca.crt"), "-CAkey", str(certs / "ca.key"), "-CAcreateserial",
            "-out", str(certs / "mosquitto.crt"), "-days", "1", "-extfile", str(ext),
        ])
        config = work / "mosquitto.conf"
        config.write_text(
            "persistence true\n"
            "persistence_location /mosquitto/data/\n"
            "log_dest stderr\n"
            "log_type error\n"
            "log_type warning\n"
            "log_type notice\n"
            "sys_interval 2\n"
            "plugin_load dynsec /usr/lib/mosquitto_dynamic_security.so\n"
            "plugin_opt_config_file /mosquitto/data/dynamic-security.json\n"
            "global_plugin /opt/sp-mqtt-telemetry.so\n"
            "plugin_opt_socket /share/telemetry.sock\n"
            "plugin_opt_key /share/telemetry.key\n"
            "plugin_opt_map /share/telemetry.map\n"
            "listener 8883 0.0.0.0\n"
            "protocol mqtt\n"
            "cafile /mosquitto/data/runtime/ca.crt\n"
            "certfile /mosquitto/data/runtime/mosquitto.crt\n"
            "keyfile /mosquitto/data/runtime/mosquitto.key\n"
            "require_certificate false\n"
            "listener_allow_anonymous false\n"
            "tls_version tlsv1.2\n"
            "plugin_use dynsec\n"
        )
        engine = create_engine(f"sqlite:///{work / 'security.db'}")
        store = UsageStore(engine)
        audit = AuditStore(engine)
        store.migrate()
        audit.migrate()
        collector = UsageCollector(store, audit=audit)
        channel = BrokerTelemetry(
            share, collector, engine, 1883,
            credential_for=lambda username, reference: (
                "device" if reference in {f"{username}/issued", f"{username}/rotated"} else None
            ),
            username_for=lambda credential_id: "device" if credential_id == "device" else None,
        )
        channel.start()
        channel.publish("device", "device/issued", STATE_STABLE)
        _share_with_broker(share)
        port = _free_port()
        run([
            "docker", "run", "-d", "--name", container, "--user", "0",
            "-e", f"MOSQUITTO_DYNSEC_PASSWORD={PASSWORD}",
            "-p", f"127.0.0.1:{port}:8883",
            "-v", f"{config}:/mosquitto/config/mosquitto.conf:ro",
            "-v", f"{certs}:/mosquitto/certs:ro",
            "-v", f"{data}:/mosquitto/data",
            "-v", f"{share}:/share",
            "-v", f"{work / 'plugin.so'}:/opt/sp-mqtt-telemetry.so:ro",
            "-v", f"{ROOT / 'mqtt/docker-entrypoint.sh'}:/docker-entrypoint.sh:ro",
            "--entrypoint", "/bin/sh", IMAGE, "/docker-entrypoint.sh",
        ])
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            top = subprocess.run(["docker", "top", container], text=True, capture_output=True, check=False)
            if "mosquitto -c /mosquitto/config/mosquitto.conf" in top.stdout:
                break
            time.sleep(0.2)
        else:
            logs = subprocess.run(["docker", "logs", container], text=True, capture_output=True, check=False)
            raise SystemExit(f"broker did not reach its final process\n{logs.stdout}\n{logs.stderr}")
        channel.last_beacon = None
        channel.instance_id = ""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if channel.last_beacon is not None:
                break
            time.sleep(0.2)
        else:
            logs = subprocess.run(["docker", "logs", container], text=True, capture_output=True, check=False)
            raise SystemExit(f"no beacon\n{logs.stdout}\n{logs.stderr}")
        _ctrl(container, ["dynsec", "createClient", "device", "-p", "device-password"])
        _ctrl(container, ["dynsec", "setDefaultACLAccess", "publishClientSend", "allow"])
        _ctrl(container, ["dynsec", "setDefaultACLAccess", "subscribe", "allow"])
        _ctrl(container, ["dynsec", "setDefaultACLAccess", "publishClientReceive", "allow"])
        good = _publish(container, "device-password", "hello")
        bad = _publish(container, "wrong-password", "nope")
        delivered = _deliver(container, "device-password", "hello")
        if good.returncode != 0 or delivered.returncode != 0:
            logs = subprocess.run(["docker", "logs", container], text=True, capture_output=True, check=False)
            raise SystemExit(
                f"accepted authentication failed\n{good.stderr}\n{delivered.stderr}\n{logs.stderr}"
            )
        if bad.returncode == 0:
            raise SystemExit("bad password was accepted")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and collector.queue.empty() and collector.denial.empty():
            time.sleep(0.05)
        collector.flush_ready()
        usage = store.get("device")
        if usage["last_success"] is None:
            raise SystemExit(f"successful authentication was not recorded: {usage}")
        denials = [row for row in audit.recent(10) if row.protocol == "mqtt"]
        if not denials or any(row.credential_id or row.reason for row in denials):
            raise SystemExit(f"denial was missing or attributed: {denials}")
        previous_instance = channel.instance_id
        run(["docker", "restart", container])
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if channel.instance_id and channel.instance_id != previous_instance:
                break
            time.sleep(0.2)
        else:
            raise SystemExit("broker restart did not send a new telemetry instance")
        again = _publish(container, "device-password", "after-restart")
        if again.returncode != 0:
            raise SystemExit(f"authentication failed after broker restart\n{again.stderr}")
        _flush(collector)
        restarted = store.get("device")["last_success"]
        if restarted is None or restarted == usage["last_success"]:
            raise SystemExit("authentication after broker restart was not attributed")
        before_unattributed = channel.unattributed
        channel.publish("device", "", STATE_ROTATING)
        rotating = _publish(container, "device-password", "during-rotation")
        if rotating.returncode != 0:
            raise SystemExit(f"authentication failed during rotation\n{rotating.stderr}")
        _flush(collector)
        if store.get("device")["last_success"] != restarted or channel.unattributed <= before_unattributed:
            raise SystemExit("rotating credential was attributed")
        channel.publish("device", "device/rotated", STATE_STABLE)
        rotated = _publish(container, "device-password", "after-rotation")
        if rotated.returncode != 0:
            raise SystemExit(f"authentication failed after rotation\n{rotated.stderr}")
        _flush(collector)
        if store.get("device")["last_success"] == restarted:
            raise SystemExit("rotated credential was not attributed")
        channel.stop()
        lost = _publish(container, "device-password", "while-telemetry-down")
        refused = _publish(container, "wrong-password", "still-refused")
        if lost.returncode != 0 or refused.returncode == 0:
            raise SystemExit("telemetry loss changed authentication or delivery")
        time.sleep(3)
        channel.start()
        _share_with_broker(share)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and channel.beacon_drops < 1:
            time.sleep(0.2)
        if channel.beacon_drops < 1:
            raise SystemExit(f"telemetry loss was not reported: {channel.overview()}")
        recovered = _publish(container, "device-password", "telemetry-recovered")
        if recovered.returncode != 0:
            raise SystemExit(f"authentication failed after telemetry recovery\n{recovered.stderr}")
        before = channel.full_table
        for index in range(1024):
            channel.publish(f"filler-{index}", f"filler-{index}/issued", STATE_STABLE)
        if channel.full_table <= before:
            raise SystemExit("snapshot accepted more than 1024 credentials")
        bounded = _publish(container, "device-password", "table-full")
        if bounded.returncode != 0:
            raise SystemExit(f"full telemetry table changed message delivery\n{bounded.stderr}")
        print(
            "recorded", store.get("device")["last_success"],
            "denials", len(denials), "drops", channel.beacon_drops,
            "full", channel.full_table, "at", datetime.now(UTC).isoformat(),
        )
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True)
        channel_stop = locals().get("channel")
        if channel_stop is not None:
            channel_stop.stop()
        shutil.rmtree(work, ignore_errors=True)


def _ctrl(container: str, args: list[str]) -> None:
    options = "\n".join([
        "--cafile /mosquitto/data/runtime/ca.crt",
        "-h 127.0.0.1",
        "-p 8883",
        "-u admin",
        f"-P {PASSWORD}",
        "",
    ])
    subprocess.run(
        ["docker", "exec", "-i", container, "sh", "-c", "umask 077; cat > /tmp/ctrl.options"],
        input=options, text=True, check=True, capture_output=True,
    )
    completed = subprocess.run(
        ["docker", "exec", container, "mosquitto_ctrl", "-o", "/tmp/ctrl.options", *args],
        text=True, capture_output=True, check=False,
    )
    if completed.returncode != 0 or "Error:" in completed.stderr:
        raise SystemExit(f"broker control failed: {' '.join(args)}\n{completed.stderr}\n{completed.stdout}")


def _share_with_broker(share: Path) -> None:
    for path in (share, share / "telemetry.key", share / "telemetry.map", share / "telemetry.sock"):
        if path.exists():
            path.chmod(0o755 if path.is_dir() else 0o666)


def _publish(container: str, password: str, message: str) -> subprocess.CompletedProcess:
    return subprocess.run([
        "docker", "exec", container, "mosquitto_pub", "--cafile", "/mosquitto/data/runtime/ca.crt",
        "-h", "127.0.0.1", "-p", "8883", "-u", "device", "-P", password,
        "-t", "device/report", "-m", message, "-q", "1",
    ], text=True, capture_output=True, check=False)


def _deliver(container: str, password: str, message: str) -> subprocess.CompletedProcess:
    subscriber = subprocess.Popen([
        "docker", "exec", container, "mosquitto_sub", "--cafile", "/mosquitto/data/runtime/ca.crt",
        "-h", "127.0.0.1", "-p", "8883", "-u", "device", "-P", password,
        "-t", "device/report", "-C", "1", "-W", "10",
    ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(0.5)
    published = _publish(container, password, message)
    stdout, stderr = subscriber.communicate(timeout=15)
    if published.returncode != 0 or stdout.strip() != message:
        return subprocess.CompletedProcess(published.args, 1, stdout, stderr or published.stderr)
    return published


def _flush(collector: UsageCollector) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and collector.queue.empty() and collector.denial.empty():
        time.sleep(0.05)
    collector.flush_ready()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


if __name__ == "__main__":
    main()
