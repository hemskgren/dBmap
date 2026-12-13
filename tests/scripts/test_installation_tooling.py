"""Installation-aware host tools and Local Compose path isolation."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
INIT = SCRIPTS / "init-local-secrets.sh"
CERTS = SCRIPTS / "gen-mqtt-certs.sh"
FAIL2BAN = SCRIPTS / "fail2ban.sh"
MDNS = SCRIPTS / "publish-hub-mdns.sh"


def _catalog(root: Path) -> None:
    deploy = root / "deploy"
    deploy.mkdir(parents=True)
    (deploy / "compose-targets.json").write_text(
        json.dumps(
            {
                "local-01": {
                    "role": "local",
                    "env_file": "deployments/local-01/.env",
                    "compose_file": "compose.yaml",
                    "hub_id_variable": "DBMAP_HUB_ID",
                },
                "local-02": {
                    "role": "local",
                    "env_file": "deployments/local-02/.env",
                    "compose_file": "compose.yaml",
                    "hub_id_variable": "DBMAP_HUB_ID",
                },
                "regional": {
                    "role": "regional",
                    "env_file": "regional/.env",
                    "compose_file": "regional/compose.yaml",
                    "hub_id_variable": "REGIONAL_HUB_ID",
                },
            }
        ),
        encoding="utf-8",
    )


def _flags(root: Path, *, local_02: str = "false", regional: str = "false") -> None:
    (root / ".env").write_text(
        "LOCAL_01_ENABLED=true\n"
        f"LOCAL_02_ENABLED={local_02}\n"
        f"REGIONAL_ENABLED={regional}\n",
        encoding="utf-8",
    )


def _run(script: Path, root: Path, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["DBMAP_COMPOSE_ROOT"] = str(root)
    environment.pop("DBMAP_LAN_IP", None)
    if extra_env:
        environment.update(extra_env)
    return subprocess.run(
        [str(script), *args],
        cwd=root,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )


def test_init_writes_a_disabled_installation_without_touching_root_flags(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    root_before = (tmp_path / ".env").read_text(encoding="utf-8")
    completed = _run(INIT, tmp_path, "--target", "local-02", "192.0.2.22")
    assert completed.returncode == 0, completed.stderr
    destination = tmp_path / "deployments" / "local-02" / ".env"
    assert destination.is_file()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    text = destination.read_text(encoding="utf-8")
    assert "DBMAP_LAN_IP=192.0.2.22" in text
    assert "DBMAP_HUB_ID" not in text
    assert "hub.local" not in text
    assert (tmp_path / ".env").read_text(encoding="utf-8") == root_before
    assert "DBMAP_ADMIN_TOKEN=" not in completed.stdout


def test_init_does_not_assign_local_01_identity_or_mqtt_defaults(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    completed = _run(INIT, tmp_path, "--target", "local-01", "192.0.2.10")
    assert completed.returncode == 0, completed.stderr
    text = (tmp_path / "deployments" / "local-01" / ".env").read_text(encoding="utf-8")
    assert "DBMAP_LAN_IP=192.0.2.10" in text
    assert "DBMAP_HUB_ID" not in text
    assert "DBMAP_PUBLIC_MQTT_HOST" not in text
    assert "hub.local" not in text


def test_init_refuses_to_overwrite_an_installation_file(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    destination = tmp_path / "deployments" / "local-02" / ".env"
    destination.parent.mkdir(parents=True)
    destination.write_text("DBMAP_LAN_IP=192.0.2.22\n", encoding="utf-8")
    before = destination.read_text(encoding="utf-8")
    completed = _run(INIT, tmp_path, "--target", "local-02", "192.0.2.23")
    assert completed.returncode == 1
    assert "refusing to overwrite" in completed.stderr
    assert "DBMAP_LAN_IP: present" in completed.stderr
    assert "DBMAP_ADMIN_TOKEN: missing" in completed.stderr
    assert "DBMAP_HUB_ID" in completed.stderr
    assert "does not match the address" in completed.stderr
    assert "192.0.2.22" not in completed.stderr
    assert "192.0.2.23" not in completed.stderr
    assert destination.read_text(encoding="utf-8") == before


def test_init_refuses_to_replace_the_root_enablement_file(tmp_path: Path) -> None:
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / "compose-targets.json").write_text(
        json.dumps(
            {
                "local-01": {
                    "role": "local",
                    "env_file": ".env",
                    "compose_file": "compose.yaml",
                    "hub_id_variable": "DBMAP_HUB_ID",
                }
            }
        ),
        encoding="utf-8",
    )
    flags = "LOCAL_01_ENABLED=true\n"
    (tmp_path / ".env").write_text(flags, encoding="utf-8")
    completed = _run(INIT, tmp_path, "--target", "local-01", "192.0.2.10")
    assert completed.returncode == 1
    assert "root enablement file" in completed.stderr
    assert (tmp_path / ".env").read_text(encoding="utf-8") == flags


def test_init_requires_an_explicit_target_when_several_are_enabled(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path, regional="true")
    destination = tmp_path / "deployments" / "local-01" / ".env"
    completed = _run(
        INIT,
        tmp_path,
        "192.0.2.10",
        extra_env={
            "INSTALLATION_ROLE": "local",
            "INSTALLATION_ENV_IS_ROOT": "false",
            "INSTALLATION_ENV_FILE": str(destination),
        },
    )
    assert completed.returncode == 1
    assert "Pass an explicit target" in completed.stderr
    assert "unbound variable" not in completed.stderr
    assert not destination.exists()


def test_certificate_generation_uses_the_installation_file_and_shared_ca(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    install = tmp_path / "deployments" / "local-02"
    install.mkdir(parents=True)
    (install / ".env").write_text(
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_INSTALL_DIR=deployments/local-02\n"
        "DBMAP_LOCAL_MQTT_HOST=local-02.example\n"
        "DBMAP_PUBLIC_MQTT_HOST=local-02.example\n",
        encoding="utf-8",
    )
    trust = tmp_path / "shared" / "trust"
    ca_dir = tmp_path / "shared" / "ca"
    trust.mkdir(parents=True)
    ca_dir.mkdir()
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-days", "1", "-nodes",
            "-keyout", str(ca_dir / "ca.key"), "-out", str(trust / "ca.crt"),
            "-subj", "/CN=dBmap-local-ca",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        ],
        check=True,
        capture_output=True,
    )
    key_before = (ca_dir / "ca.key").read_bytes()
    completed = _run(
        CERTS,
        tmp_path,
        "--target", "local-02",
        extra_env={"DBMAP_LAN_IP": "203.0.113.9"},
    )
    assert completed.returncode == 0, completed.stderr
    leaf = install / "shared" / "hub" / "certs" / "hub.crt"
    assert leaf.is_file()
    assert not (tmp_path / "shared" / "hub" / "certs" / "hub.crt").exists()
    assert not list(install.rglob("ca.key"))
    assert (ca_dir / "ca.key").read_bytes() == key_before
    assert (install / "shared" / "hub" / "certs" / "ca.crt").is_file()
    san = subprocess.run(
        ["openssl", "x509", "-in", str(leaf), "-noout", "-ext", "subjectAltName"],
        check=True, capture_output=True, text=True,
    ).stdout
    nginx = subprocess.run(
        ["openssl", "x509", "-in", str(install / "shared" / "nginx" / "certs" / "nginx.crt"), "-noout", "-ext", "subjectAltName"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert "192.0.2.20" in nginx
    assert "203.0.113.9" not in nginx
    assert "hub.local" not in nginx
    assert "DNS:nginx" in nginx
    assert "DNS:hub" in san
    assert "local-02.example" in nginx


def test_certificate_generation_uses_the_public_api_url_hostname(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    install = tmp_path / "deployments" / "local-02"
    install.mkdir(parents=True)
    (install / ".env").write_text(
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_INSTALL_DIR=deployments/local-02\n"
        "DBMAP_INSTALLATION_HOSTNAME=hub-b.local\n"
        "DBMAP_PUBLIC_API_HOST=hub.my-public-name.com.\n"
        "DBMAP_PUBLIC_API_URL=https://HUB.MY-PUBLIC-NAME.COM:8444/dbmap\n"
        "DBMAP_LOCAL_MQTT_HOST=192.0.2.20\n"
        "DBMAP_PUBLIC_MQTT_HOST=hub.my-public-name.com\n",
        encoding="utf-8",
    )
    trust = tmp_path / "shared" / "trust"
    ca_dir = tmp_path / "shared" / "ca"
    trust.mkdir(parents=True)
    ca_dir.mkdir()
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-days", "1", "-nodes",
            "-keyout", str(ca_dir / "ca.key"), "-out", str(trust / "ca.crt"),
            "-subj", "/CN=dBmap-local-ca",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        ],
        check=True,
        capture_output=True,
    )
    completed = _run(CERTS, tmp_path, "--target", "local-02")
    assert completed.returncode == 0, completed.stderr
    nginx = subprocess.run(
        ["openssl", "x509", "-in", str(install / "shared" / "nginx" / "certs" / "nginx.crt"), "-noout", "-ext", "subjectAltName"],
        check=True, capture_output=True, text=True,
    ).stdout
    broker = subprocess.run(
        ["openssl", "x509", "-in", str(install / "shared" / "mosquitto" / "certs" / "mosquitto.crt"), "-noout", "-ext", "subjectAltName"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert "DNS:nginx" in nginx
    assert "DNS:hub-b.local" in nginx
    assert "DNS:hub.my-public-name.com" in nginx
    assert "DNS:hub.my-public-name.com" in broker
    (install / ".env").write_text(
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_INSTALL_DIR=deployments/local-02\n"
        "DBMAP_PUBLIC_API_HOST=other.example\n"
        "DBMAP_LOCAL_MQTT_HOST=192.0.2.20\n"
        "DBMAP_PUBLIC_API_URL=https://hub.my-public-name.com:8444\n",
        encoding="utf-8",
    )
    rejected = _run(CERTS, tmp_path, "--target", "local-02")
    assert rejected.returncode != 0
    assert "must match" in rejected.stderr


def test_certificate_generation_stops_when_resolution_fails(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path, regional="true")
    completed = _run(
        CERTS,
        tmp_path,
        extra_env={"INSTALLATION_ROLE": "local", "INSTALLATION_NAME": "local-01"},
    )
    assert completed.returncode == 1
    assert "Pass an explicit target" in completed.stderr
    assert "unbound variable" not in completed.stderr
    assert not (tmp_path / "shared" / "ca" / "ca.key").exists()
    assert not (tmp_path / "deployments").exists()


def test_certificate_generation_reports_a_missing_environment_file(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    completed = _run(CERTS, tmp_path, "--target", "local-02")
    assert completed.returncode == 1
    assert "Environment file is missing" in completed.stderr
    assert not (tmp_path / "shared" / "ca" / "ca.key").exists()


def _fail2ban_env(tmp_path: Path) -> dict[str, str]:
    etc = tmp_path / "etc" / "fail2ban"
    jail_d = etc / "jail.d"
    jail_d.mkdir(parents=True)
    (jail_d / "defaults-debian.conf").write_text(
        "[sshd]\nenabled = true\nbackend = systemd\n"
        "journalmatch = _SYSTEMD_UNIT=ssh.service + _COMM=sshd\n",
        encoding="utf-8",
    )
    ssh = tmp_path / "ssh" / "sshd_config"
    ssh.parent.mkdir()
    ssh.write_text("#Port 22\n", encoding="utf-8")
    return {"DBMAP_FAIL2BAN_ETC": str(etc), "DBMAP_SSH_CONFIG": str(ssh)}


def test_fail2ban_without_arguments_prints_help(tmp_path: Path) -> None:
    completed = _run(FAIL2BAN, tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert "dry-run" in completed.stdout
    assert "enable" in completed.stdout
    assert "start" in completed.stdout
    assert "stop" in completed.stdout
    assert "Pass an explicit target" not in completed.stdout
    assert "Pass an explicit target" not in completed.stderr


def test_fail2ban_rejects_an_installation_target(tmp_path: Path) -> None:
    completed = _run(FAIL2BAN, tmp_path, "--target", "local-01")
    assert completed.returncode == 2
    assert "does not take a target" in completed.stderr


def test_fail2ban_dry_run_covers_enabled_installations(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path, local_02="false", regional="true")
    local = tmp_path / "deployments" / "local-01"
    local.mkdir(parents=True)
    (local / ".env").write_text(
        "DBMAP_HTTPS_PORT=8443\n"
        "DBMAP_MQTT_PUBLISH_PORT=8883\n"
        "DBMAP_INSTALL_DIR=deployments/local-01\n",
        encoding="utf-8",
    )
    (tmp_path / "deployments" / "local-02").mkdir(parents=True)
    (tmp_path / "deployments" / "local-02" / ".env").write_text(
        "DBMAP_HTTPS_PORT=8444\n"
        "DBMAP_MQTT_PUBLISH_PORT=8884\n"
        "DBMAP_INSTALL_DIR=deployments/local-02\n",
        encoding="utf-8",
    )
    (tmp_path / "regional").mkdir()
    (tmp_path / "regional" / ".env").write_text(
        "DBMAP_HTTPS_PORT=443\nDBMAP_HTTP_PORT=80\n",
        encoding="utf-8",
    )
    completed = _run(FAIL2BAN, tmp_path, "dry-run", extra_env=_fail2ban_env(tmp_path))
    assert completed.returncode == 0, completed.stderr
    assert f"local-01 https 8443 {local / 'shared' / 'nginx' / 'logs' / 'access.log'}" in completed.stdout
    assert f"local-01 mqtt 8883 {local / 'shared' / 'mosquitto' / 'logs' / 'mosquitto.log'}" in completed.stdout
    regional_log = tmp_path / "deployments" / "regional" / "shared" / "nginx" / "logs" / "access.log"
    assert f"regional https 443 {regional_log}" in completed.stdout
    assert f"regional http 80 {regional_log}" in completed.stdout
    assert "regional mqtt" not in completed.stdout
    assert "local-02" not in completed.stdout
    assert "8444" not in completed.stdout
    assert "8884" not in completed.stdout
    assert "ban ports: 80,443,8443,8883" in completed.stdout
    assert "ssh unchanged port 22" in completed.stdout
    assert not regional_log.exists()


def test_mdns_does_not_publish_without_an_installation_hostname(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    install = tmp_path / "deployments" / "local-02"
    install.mkdir(parents=True)
    (install / ".env").write_text("DBMAP_LAN_IP=192.0.2.20\n", encoding="utf-8")
    log = tmp_path / "avahi.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    avahi = bindir / "avahi-publish"
    avahi.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" > '{log}'\n", encoding="utf-8")
    avahi.chmod(0o755)
    completed = _run(
        MDNS,
        tmp_path,
        "--target", "local-02", "192.0.2.20",
        extra_env={"PATH": f"{bindir}:{os.environ['PATH']}"},
    )
    assert completed.returncode == 0, completed.stderr
    assert "not published" in completed.stderr
    assert not log.exists()


def test_mdns_reads_the_local_01_address_from_its_environment_file(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path)
    install = tmp_path / "deployments" / "local-01"
    install.mkdir(parents=True)
    (install / ".env").write_text(
        "DBMAP_LAN_IP=192.0.2.21\n"
        "DBMAP_INSTALLATION_HOSTNAME=hub.local\n",
        encoding="utf-8",
    )
    log = tmp_path / "avahi.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    avahi = bindir / "avahi-publish"
    avahi.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" > '{log}'\n", encoding="utf-8")
    avahi.chmod(0o755)
    completed = _run(
        MDNS,
        tmp_path,
        extra_env={"PATH": f"{bindir}:{os.environ['PATH']}", "DBMAP_LAN_IP": "203.0.113.9"},
    )
    assert completed.returncode == 0, completed.stderr
    assert log.read_text(encoding="utf-8").strip() == "-a -R hub.local 192.0.2.21"


def test_mdns_skips_when_disabled_and_publishes_the_configured_hostname(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path, local_02="false")
    install = tmp_path / "deployments" / "local-02"
    install.mkdir(parents=True)
    (install / ".env").write_text(
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_INSTALLATION_HOSTNAME=hub-b.local\n"
        "DBMAP_MDNS_ENABLED=false\n",
        encoding="utf-8",
    )
    log = tmp_path / "avahi.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    avahi = bindir / "avahi-publish"
    avahi.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" > '{log}'\n", encoding="utf-8")
    avahi.chmod(0o755)
    skipped = _run(
        MDNS,
        tmp_path,
        "--target", "local-02",
        extra_env={"PATH": f"{bindir}:{os.environ['PATH']}"},
    )
    assert skipped.returncode == 0, skipped.stderr
    assert "disabled" in skipped.stderr
    assert not log.exists()
    (install / ".env").write_text(
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_INSTALLATION_HOSTNAME=hub-b.local\n",
        encoding="utf-8",
    )
    published = _run(
        MDNS,
        tmp_path,
        "--target", "local-02",
        extra_env={"PATH": f"{bindir}:{os.environ['PATH']}"},
    )
    assert published.returncode == 0, published.stderr
    assert log.read_text(encoding="utf-8").strip() == "-a -R hub-b.local 192.0.2.20"


def test_duplicate_installation_hostnames_are_rejected_when_disabled(tmp_path: Path) -> None:
    _catalog(tmp_path)
    _flags(tmp_path, local_02="false")
    for name in ("local-01", "local-02"):
        install = tmp_path / "deployments" / name
        install.mkdir(parents=True)
        (install / ".env").write_text(
            "DBMAP_INSTALLATION_HOSTNAME=Hub.Local.\n",
            encoding="utf-8",
        )
    completed = _run(MDNS, tmp_path, "--target", "local-02")
    assert completed.returncode != 0
    assert "hub.local" in completed.stderr
    assert "local-02" in completed.stderr


def _bind_sources(service: dict) -> list[str]:
    sources: list[str] = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict) and volume.get("type") == "bind":
            sources.append(str(volume.get("source")))
    return sources


def test_local_02_compose_paths_stay_out_of_local_01_runtime(tmp_path: Path) -> None:
    env_file = tmp_path / "local-02.env"
    env_file.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\n"
        "COMPOSE_PROFILES=operations,firmware-build\n"
        "DBMAP_HUB_ID=hub-b\n"
        "SP_SECURITY_DOMAIN=hub-b\n"
        "DBMAP_INSTALL_DIR=deployments/local-02\n"
        "DBMAP_HTTPS_PORT=8444\n"
        "DBMAP_MQTT_PUBLISH_PORT=8884\n"
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_LOCAL_MQTT_HOST=192.0.2.20\n"
        "DBMAP_ADMIN_TOKEN=fixture-admin\n"
        "DBMAP_VIEWER_TOKEN=fixture-viewer\n"
        "DBMAP_MQTT_HUB_PASSWORD=fixture-mqtt\n"
        "DBMAP_DYNSEC_ADMIN_PASSWORD=fixture-dynsec\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            "docker", "compose",
            "--project-name", "dbmap-local-02",
            "--project-directory", str(REPO),
            "--env-file", str(env_file),
            "--file", str(REPO / "compose.yaml"),
            "config", "--format", "json",
        ],
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", ""),
            "DBMAP_DEPLOYMENT_PROJECT": "dbmap-local-02",
            "COMPOSE_PROFILES": "operations,firmware-build",
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    config = json.loads(completed.stdout)
    assert config["name"] == "dbmap-local-02"
    owned = (REPO / "deployments" / "local-02" / "shared").resolve()
    local_01_shared = (REPO / "shared").resolve()
    published: set[str] = set()
    images: set[str] = set()
    for service in config["services"].values():
        images.add(str(service.get("image") or ""))
        for port in service.get("ports") or []:
            if isinstance(port, dict) and port.get("published"):
                published.add(str(port["published"]))
        for source in _bind_sources(service):
            path = Path(source)
            assert not str(path).startswith(str(local_01_shared))
            if "shared" in path.parts:
                assert str(path).startswith(str(owned))
    for name, volume in config["volumes"].items():
        resolved = str(volume.get("name") or name)
        assert resolved.startswith("dbmap-local-02_")
        assert not resolved.startswith("dbmap-local-01_")
    assert "dbmap-local-02-web:local" in images
    assert "dbmap-web:local" not in images
    assert any(image.startswith("openpolicyagent/opa:") for image in images)
    assert "dbmap-local-02-mosquitto:local" in images
    assert {"8444", "8884"} <= published
    assert "8443" not in published
    assert "8883" not in published
    hub_env = config["services"]["hub"]["environment"]
    assert hub_env["DBMAP_HUB_ID"] == "hub-b"
    assert hub_env["DBMAP_HTTPS_PORT"] == "8444"
    assert hub_env["DBMAP_PUBLIC_API_URL"] == ""
    assert "DBMAP_PUBLIC_HUB_URL" not in hub_env
    operations_env = config["services"]["operations"]["environment"]
    assert operations_env["DBMAP_NGINX_PROBE_HOST"] == "nginx"
    assert operations_env["DBMAP_NGINX_PROBE_PORT"] == "8444"
    assert "DBMAP_NGINX_PROBE_NAME" not in operations_env
    assert "DBMAP_PUBLIC_HUB_URL" not in operations_env
    assert hub_env["SP_SECURITY_DOMAIN"] == "hub-b"
    assert config["services"]["hub"]["build"]["context"].endswith("/hub")
    assert config["services"]["opa"]["volumes"]
    policy = [
        item["source"]
        for item in config["services"]["opa"]["volumes"]
        if item.get("target") == "/policies"
    ]
    assert policy == [str((REPO / "policy").resolve())]
    for name, network in config["networks"].items():
        assert name in {"default", "firmware-private", "opa-private"}
        assert str(network.get("name", "")).startswith("dbmap-local-02_")


def test_live_fail2ban_dry_run_follows_enablement() -> None:
    """The host plan follows the checkout's enablement flags, not one operator choice."""
    import sys

    sys.path.insert(0, str(REPO / "scripts"))
    from lib.installation import parse_env_file

    if not (REPO / ".env").is_file():
        pytest.skip("this checkout has no root enablement file")
    completed = _run(FAIL2BAN, REPO, "dry-run")
    assert completed.returncode == 0, completed.stderr
    flags = parse_env_file(REPO / ".env")

    def enabled(name: str) -> bool:
        raw = flags.get(name, "true" if name == "LOCAL_01_ENABLED" else "false").strip().lower()
        return raw == "true"

    if enabled("LOCAL_01_ENABLED"):
        runtime = REPO / "deployments" / "local-01" / "shared"
        assert "local-01 https" in completed.stdout
        assert str(runtime / "nginx" / "logs" / "access.log") in completed.stdout
        assert str(runtime / "mosquitto" / "logs" / "mosquitto.log") in completed.stdout
    else:
        assert "local-01 " not in completed.stdout
    if enabled("LOCAL_02_ENABLED"):
        runtime = REPO / "deployments" / "local-02" / "shared"
        assert "local-02 https" in completed.stdout
        assert str(runtime / "nginx" / "logs" / "access.log") in completed.stdout
    else:
        assert "local-02 " not in completed.stdout
    if enabled("REGIONAL_ENABLED"):
        regional = parse_env_file(REPO / "deployments" / "regional" / ".env")
        https = regional.get("DBMAP_HTTPS_PORT", "8444") or "8444"
        http = regional.get("DBMAP_HTTP_PORT", "8080") or "8080"
        regional_log = REPO / "deployments" / "regional" / "shared" / "nginx" / "logs" / "access.log"
        assert f"regional https {https} {regional_log}" in completed.stdout
        assert f"regional http {http} {regional_log}" in completed.stdout
        assert "regional mqtt" not in completed.stdout
    else:
        assert "regional " not in completed.stdout
    assert "ssh unchanged" in completed.stdout


def _render_compose(
    tmp_path: Path,
    *,
    project: str,
    compose_file: Path,
    project_directory: Path,
    env_text: str,
    extra_env: dict[str, str] | None = None,
) -> dict:
    env_file = tmp_path / f"{project}.env"
    env_file.write_text(env_text, encoding="utf-8")
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "DBMAP_DEPLOYMENT_PROJECT": project,
    }
    environment.update(extra_env or {})
    completed = subprocess.run(
        [
            "docker", "compose",
            "--project-name", project,
            "--project-directory", str(project_directory),
            "--env-file", str(env_file),
            "--file", str(compose_file),
            "config", "--format", "json",
        ],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _local_env(project: str, https_port: str, mqtt_port: str) -> str:
    return (
        f"COMPOSE_PROJECT_NAME={project}\n"
        f"DBMAP_HUB_ID={project}\n"
        f"SP_SECURITY_DOMAIN={project}\n"
        f"DBMAP_HTTPS_PORT={https_port}\n"
        f"DBMAP_MQTT_PUBLISH_PORT={mqtt_port}\n"
        "DBMAP_LAN_IP=192.0.2.20\n"
        "DBMAP_LOCAL_MQTT_HOST=192.0.2.20\n"
        "DBMAP_ADMIN_TOKEN=fixture-admin\n"
        "DBMAP_VIEWER_TOKEN=fixture-viewer\n"
        "DBMAP_MQTT_HUB_PASSWORD=fixture-mqtt\n"
        "DBMAP_DYNSEC_ADMIN_PASSWORD=fixture-dynsec\n"
    )


@pytest.mark.parametrize(
    ("project", "https_port", "mqtt_port", "web_image"),
    [
        ("dbmap-local-01", "8443", "8883", "dbmap-local-01-web:local"),
        ("dbmap-local-02", "8444", "8884", "dbmap-local-02-web:local"),
        ("dbmap-local-03", "8445", "8885", "dbmap-local-03-web:local"),
    ],
)
def test_local_web_image_follows_the_compose_project(
    tmp_path: Path,
    project: str,
    https_port: str,
    mqtt_port: str,
    web_image: str,
) -> None:
    config = _render_compose(
        tmp_path,
        project=project,
        compose_file=REPO / "compose.yaml",
        project_directory=REPO,
        env_text=_local_env(project, https_port, mqtt_port),
    )
    assert config["services"]["web"]["image"] == web_image
    assert config["services"]["mosquitto"]["image"] == f"{project}-mosquitto:local"
    assert config["services"]["opa"]["image"].startswith("openpolicyagent/opa:")
    for service in config["services"].values():
        assert "DBMAP_WEB_IMAGE" not in (service.get("environment") or {})


def test_obsolete_web_image_override_is_absent() -> None:
    compose = (REPO / "compose.yaml").read_text(encoding="utf-8")
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    regional = (REPO / "regional" / "compose.yaml").read_text(encoding="utf-8")
    installation = (REPO / "scripts" / "lib" / "installation.py").read_text(encoding="utf-8")
    assert "DBMAP_WEB_IMAGE" not in compose
    assert "DBMAP_WEB_IMAGE" not in example
    assert "DBMAP_WEB_IMAGE" not in regional
    assert "DBMAP_WEB_IMAGE" not in installation
    assert "image: ${DBMAP_DEPLOYMENT_PROJECT}-web:local" in compose
    assert "dbmap-web:local" not in compose


def test_regional_image_names_stay_independent_of_local_web_tags(tmp_path: Path) -> None:
    config = _render_compose(
        tmp_path,
        project="dbmap-regional",
        compose_file=REPO / "regional" / "compose.yaml",
        project_directory=REPO / "regional",
        env_text=(
            "COMPOSE_PROJECT_NAME=dbmap-regional\n"
            "REGIONAL_BOOTSTRAP_ADMIN_USERNAME=admin\n"
            "REGIONAL_BOOTSTRAP_ADMIN_PASSWORD=fixture-admin\n"
            "REGIONAL_BOOTSTRAP_MEMBER_1_USERNAME=member-1\n"
            "REGIONAL_BOOTSTRAP_MEMBER_1_PASSWORD=fixture-member-1\n"
            "REGIONAL_BOOTSTRAP_MEMBER_2_USERNAME=member-2\n"
            "REGIONAL_BOOTSTRAP_MEMBER_2_PASSWORD=fixture-member-2\n"
        ),
    )
    regional_web = (REPO / "regional" / "compose.yaml").read_text(encoding="utf-8").split("  web:", 1)[1]
    regional_web = regional_web.split("\n  nginx:", 1)[0]
    assert "image:" not in regional_web
    assert "dbmap-web" not in regional_web
    assert config["name"] == "dbmap-regional"
    for name in ("web", "hub", "nginx", "opa"):
        service = config["services"][name]
        assert service.get("image") in {None, ""}
        assert service.get("build")
    images = [service.get("image") or "" for service in config["services"].values()]
    assert "dbmap-web:local" not in images
    assert not any(image.endswith("-web:local") for image in images)
    for service in config["services"].values():
        assert "DBMAP_WEB_IMAGE" not in (service.get("environment") or {})


@pytest.mark.parametrize("script", [INIT, CERTS, MDNS])
def test_tool_scripts_delegate_selection_to_the_shared_resolver(script: Path) -> None:
    text = script.read_text(encoding="utf-8")
    assert "scripts/lib/installation.py" in text
    assert "ROOT}/.env" not in text
    assert 'ROOT/.env' not in text


def test_fail2ban_uses_the_catalog_without_selecting_one_installation() -> None:
    text = FAIL2BAN.read_text(encoding="utf-8")
    planner = (REPO / "scripts" / "lib" / "fail2ban_host.py").read_text(encoding="utf-8")
    assert "scripts/lib/fail2ban_host.py" in text
    assert "load_catalog" in planner
    assert "does not take a target" in text
