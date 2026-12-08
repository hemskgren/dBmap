"""Compare a disposable Mosquitto 2.1.4 broker with telemetry off and on.

This does not use the running Compose project. It reports one CPU sample, RSS,
connect latency, and telemetry drops for a bounded burst of 15 connections.
"""

from __future__ import annotations

import os
import shutil
import socket
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from sensor_platform.security.mqtt_telemetry import STATE_STABLE, BrokerTelemetry
from sensor_platform.security.usage import UsageCollector, UsageStore
from sqlalchemy import create_engine

OFFICIAL = "eclipse-mosquitto:2.1.4-alpine@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4"
IMAGE = "sp-mqtt-telemetry:repro"
ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "disposable-telemetry-secret-32xx"
SAMPLES = 15


def run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, text=True, capture_output=True)


def main() -> None:
    if shutil.which("docker") is None:
        raise SystemExit("docker is required")
    work = Path(tempfile.mkdtemp(prefix="sp-mqtt-resource-"))
    certs = work / "certs"
    certs.mkdir()
    try:
        run(["docker", "build", "-t", IMAGE, str(ROOT / "packages/sp-mqtt-telemetry")])
        baked = subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "sh", IMAGE, "-c",
             "test -f /opt/sp-mqtt-telemetry.so && ! command -v gcc"],
            text=True, capture_output=True, check=False,
        )
        if baked.returncode != 0:
            raise SystemExit(f"built image is missing the plugin or still contains the compiler\n{baked.stderr}")
        _certificates(certs)
        disabled = _measure(work, certs, enabled=False)
        enabled = _measure(work, certs, enabled=True)
        print("mode cpu rss_mib connect_ms_min connect_ms_median connect_ms_max drops")
        for row in (disabled, enabled):
            print(
                row["mode"], row["cpu"], f"{row['rss_mib']:.1f}",
                f"{row['min_ms']:.1f}", f"{row['median_ms']:.1f}", f"{row['max_ms']:.1f}",
                row["drops"],
            )
        if "global_plugin" in disabled["runtime"]:
            raise SystemExit("disabled broker activated the plugin")
        if "global_plugin /opt/sp-mqtt-telemetry.so" not in enabled["runtime"]:
            raise SystemExit("enabled broker did not activate the plugin")
        if enabled["beacon"] is None:
            raise SystemExit("enabled broker sent no coverage beacon")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _measure(work: Path, certs: Path, *, enabled: bool) -> dict:
    mode = "enabled" if enabled else "disabled"
    data = work / mode
    share = data / "share"
    data.mkdir()
    container = f"sp-mqtt-resource-{mode}-{os.getpid()}"
    channel = None
    port = _free_port()
    try:
        config = data / "mosquitto.conf"
        config.write_text(_config())
        if enabled:
            share.mkdir()
            engine = create_engine(f"sqlite:///{data / 'security.db'}")
            store = UsageStore(engine)
            store.migrate()
            channel = BrokerTelemetry(
                share, UsageCollector(store), engine, 1883,
                credential_for=lambda username, reference: "device" if reference == f"{username}/issued" else None,
                username_for=lambda credential_id: "device" if credential_id == "device" else None,
            )
            channel.start()
            channel.publish("device", "device/issued", STATE_STABLE)
            for path in (share, share / "telemetry.key", share / "telemetry.map", share / "telemetry.sock"):
                if path.exists():
                    path.chmod(0o777 if path.is_dir() else 0o666)
        mounts = [
            "-v", f"{config}:/mosquitto/config/mosquitto.conf:ro",
            "-v", f"{certs}:/mosquitto/certs:ro",
            "-v", f"{data}:/mosquitto/data",
            "-v", f"{ROOT / 'mqtt/docker-entrypoint.sh'}:/docker-entrypoint.sh:ro",
        ]
        if enabled:
            mounts.append("-v")
            mounts.append(f"{share}:/sp-mqtt-telemetry")
        run([
            "docker", "run", "-d", "--name", container, "--user", "0",
            "-e", f"MOSQUITTO_DYNSEC_PASSWORD={PASSWORD}",
            "-p", f"127.0.0.1:{port}:8883",
            *mounts, "--entrypoint", "/bin/sh",
            IMAGE if enabled else OFFICIAL, "/docker-entrypoint.sh",
        ])
        _wait_ready(container)
        samples = [_connect_ms(container) for _ in range(SAMPLES)]
        time.sleep(1)
        stats = run(["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}} {{.MemUsage}}", container])
        cpu, memory = stats.stdout.split(None, 1)
        rss = _mib(memory.split("/", 1)[0].strip())
        runtime = subprocess.run(
            ["docker", "exec", container, "grep", "-n", "global_plugin", "/mosquitto/data/mosquitto.runtime.conf"],
            text=True, capture_output=True, check=False,
        )
        dynsec = subprocess.run(
            ["docker", "exec", container, "test", "-s", "/mosquitto/data/dynamic-security.json"],
            capture_output=True, check=False,
        )
        if dynsec.returncode != 0:
            raise SystemExit(f"{mode} broker did not create Dynamic Security state")
        plugin_lines = runtime.stdout.count("global_plugin")
        if plugin_lines != (1 if enabled else 0):
            raise SystemExit(f"{mode} broker plugin activation was {plugin_lines}")
        drops = "n/a"
        beacon = None
        if channel is not None:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and channel.last_beacon is None:
                time.sleep(0.2)
            beacon = channel.last_beacon.isoformat() if channel.last_beacon else None
            drops = str(channel.beacon_drops)
        return {
            "mode": mode, "cpu": cpu.strip(), "rss_mib": rss,
            "min_ms": min(samples), "median_ms": statistics.median(samples), "max_ms": max(samples),
            "drops": drops, "runtime": runtime.stdout, "beacon": beacon,
        }
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True)
        if channel is not None:
            channel.stop()


def _connect_ms(container: str) -> float:
    options = "\n".join([
        "--cafile /mosquitto/data/runtime/ca.crt", "-h 127.0.0.1", "-p 8883",
        "-u admin", f"-P {PASSWORD}", "",
    ])
    subprocess.run(
        ["docker", "exec", "-i", container, "sh", "-c", "umask 077; cat > /tmp/ctrl.options"],
        input=options, text=True, check=True, capture_output=True,
    )
    started = time.perf_counter()
    completed = subprocess.run(
        ["docker", "exec", container, "mosquitto_ctrl", "-o", "/tmp/ctrl.options", "dynsec", "getClient", "admin"],
        text=True, capture_output=True, check=False,
    )
    elapsed = (time.perf_counter() - started) * 1000
    if completed.returncode != 0 or "Error:" in completed.stderr:
        raise SystemExit(f"authentication failed\n{completed.stderr}")
    return elapsed


def _mib(token: str) -> float:
    number = float("".join(character for character in token if character.isdigit() or character == "."))
    if token.endswith("GiB"):
        return number * 1024
    if token.endswith("KiB"):
        return number / 1024
    return number


def _wait_ready(container: str) -> None:
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        probe = subprocess.run(
            ["docker", "exec", container, "test", "-s", "/mosquitto/data/dynamic-security.json"],
            check=False, capture_output=True,
        )
        if probe.returncode == 0:
            return
        time.sleep(0.5)
    logs = subprocess.run(["docker", "logs", container], text=True, capture_output=True, check=False)
    raise SystemExit(f"broker did not finish startup\n{logs.stderr}")


def _config() -> str:
    return (
        "persistence true\npersistence_location /mosquitto/data/\nlog_dest stderr\n"
        "sys_interval 2\nplugin_load dynsec /usr/lib/mosquitto_dynamic_security.so\n"
        "plugin_opt_config_file /mosquitto/data/dynamic-security.json\n"
        "listener 8883 0.0.0.0\nprotocol mqtt\n"
        "cafile /mosquitto/data/runtime/ca.crt\ncertfile /mosquitto/data/runtime/mosquitto.crt\n"
        "keyfile /mosquitto/data/runtime/mosquitto.key\nrequire_certificate false\n"
        "listener_allow_anonymous false\ntls_version tlsv1.2\nplugin_use dynsec\n"
    )


def _certificates(certs: Path) -> None:
    run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-keyout", str(certs / "ca.key"), "-out", str(certs / "ca.crt"),
        "-subj", "/CN=sp-mqtt-resource-ca",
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


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


if __name__ == "__main__":
    main()
