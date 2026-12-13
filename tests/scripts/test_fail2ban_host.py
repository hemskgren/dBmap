"""Host fail2ban planning for enabled installations."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from lib.fail2ban_host import (
    apply_files,
    collect_watches,
    parsed_logpaths,
    set_persistent,
)
from lib.installation import InstallationError


def _root(tmp_path: Path, *, regional: str = "true", local_02: str = "false") -> Path:
    root = tmp_path / "dBmap"
    for relative in (
        "deploy/fail2ban/filter.d",
        "deploy/fail2ban/jail.d",
        "deploy/logrotate",
    ):
        destination = root / relative
        destination.mkdir(parents=True)
        source = REPO / relative
        for path in source.iterdir():
            if path.is_file():
                shutil.copy(path, destination / path.name)
    (root / "deploy" / "compose-targets.json").write_text(
        """{
  "local-01": {"role": "local", "env_file": "deployments/local-01/.env", "compose_file": "compose.yaml", "hub_id_variable": "DBMAP_HUB_ID"},
  "local-02": {"role": "local", "env_file": "deployments/local-02/.env", "compose_file": "compose.yaml", "hub_id_variable": "DBMAP_HUB_ID"},
  "regional": {"role": "regional", "env_file": "deployments/regional/.env", "compose_file": "regional/compose.yaml", "hub_id_variable": "REGIONAL_HUB_ID"}
}
""",
        encoding="utf-8",
    )
    (root / ".env").write_text(
        "LOCAL_01_ENABLED=true\n"
        f"LOCAL_02_ENABLED={local_02}\n"
        f"REGIONAL_ENABLED={regional}\n",
        encoding="utf-8",
    )
    local = root / "deployments" / "local-01"
    local.mkdir(parents=True)
    (local / ".env").write_text(
        "DBMAP_HTTPS_PORT=8443\nDBMAP_MQTT_PUBLISH_PORT=8883\n"
        "DBMAP_INSTALL_DIR=deployments/local-01\n",
        encoding="utf-8",
    )
    (root / "deployments" / "regional").mkdir()
    (root / "deployments" / "regional" / ".env").write_text(
        "DBMAP_HTTPS_PORT=443\nDBMAP_HTTP_PORT=80\n",
        encoding="utf-8",
    )
    return root


def _etc(tmp_path: Path, *, ssh_enabled: bool) -> tuple[Path, Path, Path]:
    etc = tmp_path / "fail2ban"
    (etc / "jail.d").mkdir(parents=True)
    (etc / "jail.d" / "defaults-debian.conf").write_text(
        f"[sshd]\nenabled = {'true' if ssh_enabled else 'false'}\nbackend = systemd\n",
        encoding="utf-8",
    )
    ssh = tmp_path / "sshd_config"
    ssh.write_text("Port 22\n", encoding="utf-8")
    logrotate = tmp_path / "logrotate.d"
    return etc, ssh, logrotate


def test_disabled_local_is_omitted_and_regional_has_no_mqtt_log(tmp_path: Path) -> None:
    root = _root(tmp_path)
    watches = collect_watches(root)
    assert [(watch.installation, watch.kind, watch.port) for watch in watches] == [
        ("local-01", "https", "8443"),
        ("local-01", "mqtt", "8883"),
        ("regional", "https", "443"),
        ("regional", "http", "80"),
    ]
    assert all("local-02" not in str(watch.log_path) for watch in watches)
    assert all(watch.kind != "mqtt" or watch.installation != "regional" for watch in watches)


def test_missing_enabled_environment_does_not_write_jails(tmp_path: Path) -> None:
    root = _root(tmp_path, local_02="true")
    etc, ssh, logrotate = _etc(tmp_path, ssh_enabled=True)
    with pytest.raises(InstallationError, match="Environment file is missing"):
        apply_files(root, etc, logrotate, ssh)
    assert not (etc / "jail.d" / "dbmap-nginx.local").exists()


def test_install_preserves_disabled_jails_and_existing_ssh(tmp_path: Path) -> None:
    root = _root(tmp_path)
    etc, ssh, logrotate = _etc(tmp_path, ssh_enabled=True)
    (etc / "jail.d" / "dbmap-nginx.local").write_text("enabled = false\n", encoding="utf-8")
    (etc / "jail.d" / "dbmap-sshd.local").write_text("[sshd]\nenabled = true\n", encoding="utf-8")
    apply_files(root, etc, logrotate, ssh)
    nginx = (etc / "jail.d" / "dbmap-nginx.local").read_text(encoding="utf-8")
    mqtt = (etc / "jail.d" / "dbmap-mqtt.local").read_text(encoding="utf-8")
    assert "enabled = false" in nginx
    assert "enabled = true" in mqtt
    assert 'port="80,443,8443,8883"' in nginx
    assert not (etc / "jail.d" / "dbmap-sshd.local").exists()
    assert "enabled = true" in (etc / "jail.d" / "defaults-debian.conf").read_text(encoding="utf-8")
    rotated = (logrotate / "dbmap-hub").read_text(encoding="utf-8")
    assert "mosquitto/logs/*.log" in rotated
    assert "deployments/regional/shared/nginx/logs/*.log" in rotated
    names = set_persistent(etc, False)
    assert names == ["dbmap-nginx", "dbmap-mqtt"]
    assert "enabled = false" in (etc / "jail.d" / "dbmap-mqtt.local").read_text(encoding="utf-8")


def test_missing_ssh_jail_is_added_without_editing_distribution_files(tmp_path: Path) -> None:
    root = _root(tmp_path, regional="false")
    etc, ssh, logrotate = _etc(tmp_path, ssh_enabled=False)
    original = (etc / "jail.d" / "defaults-debian.conf").read_text(encoding="utf-8")
    apply_files(root, etc, logrotate, ssh)
    assert (etc / "jail.d" / "defaults-debian.conf").read_text(encoding="utf-8") == original
    added = (etc / "jail.d" / "dbmap-sshd.local").read_text(encoding="utf-8")
    assert "port = 22" in added
    assert "backend = systemd" in added
    assert not (etc / "jail.d" / "dbmap-mqtt.local").exists() or "8883" in (
        etc / "jail.d" / "dbmap-mqtt.local"
    ).read_text(encoding="utf-8")


def _fail2ban_client_accepts(etc: Path, work: Path) -> None:
    system = Path("/etc/fail2ban")
    config = work / "fail2ban-client-config"
    config.mkdir()
    for name in ("fail2ban.conf", "paths-debian.conf", "paths-common.conf"):
        source = system / name
        if source.is_file():
            (config / name).symlink_to(source)
    (config / "action.d").symlink_to(system / "action.d")
    filter_dir = config / "filter.d"
    filter_dir.mkdir()
    for path in (etc / "filter.d").iterdir():
        (filter_dir / path.name).symlink_to(path)
    jail_dir = config / "jail.d"
    jail_dir.mkdir()
    for path in (etc / "jail.d").iterdir():
        (jail_dir / path.name).symlink_to(path)
    (config / "jail.conf").write_text(
        "[INCLUDES]\nbefore = paths-debian.conf\n\n[DEFAULT]\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        ["fail2ban-client", "-c", str(config), "--test"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


def test_multiple_enabled_installations_share_one_logpath(tmp_path: Path) -> None:
    root = _root(tmp_path, local_02="true")
    local_02 = root / "deployments" / "local-02"
    local_02.mkdir()
    (local_02 / ".env").write_text(
        "DBMAP_HTTPS_PORT=8444\nDBMAP_MQTT_PUBLISH_PORT=8884\n"
        "DBMAP_INSTALL_DIR=deployments/local-02\n",
        encoding="utf-8",
    )
    etc, ssh, logrotate = _etc(tmp_path, ssh_enabled=True)
    ssh_before = (etc / "jail.d" / "defaults-debian.conf").read_text(encoding="utf-8")
    apply_files(root, etc, logrotate, ssh)
    assert (etc / "jail.d" / "defaults-debian.conf").read_text(encoding="utf-8") == ssh_before
    assert not (etc / "jail.d" / "dbmap-sshd.local").exists()
    nginx = parsed_logpaths(etc, "dbmap-nginx")
    mqtt = parsed_logpaths(etc, "dbmap-mqtt")
    assert nginx == [
        str(root / "deployments/local-01/shared/nginx/logs/access.log"),
        str(root / "deployments/local-02/shared/nginx/logs/access.log"),
        str(root / "deployments/regional/shared/nginx/logs/access.log"),
    ]
    assert mqtt == [
        str(root / "deployments/local-01/shared/mosquitto/logs/mosquitto.log"),
        str(root / "deployments/local-02/shared/mosquitto/logs/mosquitto.log"),
    ]
    _fail2ban_client_accepts(etc, tmp_path)
