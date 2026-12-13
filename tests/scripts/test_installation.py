"""Installation selection rules and the current deployment catalog."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib.hub_cli import HubCliError, load_project_env
from lib.installation import (
    InstallationError,
    explicit_cli_target,
    parse_env_file,
    resolve_installation,
)


def _write_catalog(root: Path) -> None:
    catalog = {
        "local-01": {
            "role": "local",
            "env_file": ".env",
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
    (root / "deploy" / "compose-targets.json").write_text(json.dumps(catalog), encoding="utf-8")


def _root(tmp_path: Path, *, flags: str = "") -> Path:
    root = tmp_path / "dBmap"
    (root / "deploy").mkdir(parents=True)
    (root / "regional").mkdir()
    (root / "deployments" / "local-02").mkdir(parents=True)
    (root / "compose.yaml").write_text("name: test\n", encoding="utf-8")
    (root / "regional" / "compose.yaml").write_text("name: test\n", encoding="utf-8")
    (root / ".env").write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-01\nDBMAP_HUB_ID=hub-a\n"
        "DBMAP_LAN_IP=192.0.2.10\nDBMAP_ADMIN_TOKEN=local-admin-token-value\n"
        f"{flags}",
        encoding="utf-8",
    )
    (root / "regional" / ".env").write_text(
        "COMPOSE_PROJECT_NAME=dbmap-regional\nREGIONAL_HUB_ID=regional-hub\n"
        "REGIONAL_MARKER=from-regional\n",
        encoding="utf-8",
    )
    (root / "deployments" / "local-02" / ".env").write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-b\n"
        "DBMAP_LAN_IP=192.0.2.20\n",
        encoding="utf-8",
    )
    _write_catalog(root)
    return root


def test_explicit_target_option_ignores_publish_target() -> None:
    assert explicit_cli_target(["--publish-target", "regional", "--target", "local-02"]) == "local-02"
    assert explicit_cli_target(["--target=local-01"]) == "local-01"
    assert explicit_cli_target(["--publish-target", "regional"]) is None


def test_no_enabled_installation_is_an_error(tmp_path: Path) -> None:
    root = _root(tmp_path, flags="LOCAL_01_ENABLED=false\n")
    with pytest.raises(InstallationError, match="No installation is enabled"):
        resolve_installation(root, interactive=False)


def test_one_enabled_installation_is_selected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    selected = resolve_installation(root, interactive=False)
    assert selected.name == "local-01"
    assert selected.env_file == (root / ".env").resolve()
    assert selected.compose_file == (root / "compose.yaml").resolve()


def test_multiple_enabled_installations_require_a_target_without_a_terminal(tmp_path: Path) -> None:
    root = _root(tmp_path, flags="REGIONAL_ENABLED=true\n")
    with pytest.raises(InstallationError, match="Pass an explicit target"):
        resolve_installation(root, interactive=False)


def test_multiple_enabled_installations_prompt_on_a_terminal(tmp_path: Path) -> None:
    root = _root(tmp_path, flags="REGIONAL_ENABLED=true\n")
    prompted: list[str] = []

    def choose(_prompt: str) -> str:
        prompted.append(_prompt)
        return "2"

    selected = resolve_installation(root, interactive=True, input_func=choose)
    assert prompted == ["Select an installation: "]
    assert selected.name == "regional"


def test_explicit_canonical_target_selects_a_disabled_installation(tmp_path: Path) -> None:
    root = _root(tmp_path)
    calls: list[str] = []
    selected = resolve_installation(
        root,
        explicit="local-02",
        interactive=True,
        input_func=lambda _prompt: calls.append("prompt") or "1",
    )
    assert calls == []
    assert selected.name == "local-02"
    assert selected.enabled is False


def test_unknown_target_names_the_catalog(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(InstallationError, match="Unknown deployment target 'no-such-hub'"):
        resolve_installation(root, explicit="no-such-hub", interactive=False)


def test_local_alias_requires_local_01_to_be_the_only_enabled_local(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assert resolve_installation(root, explicit="local", interactive=False).name == "local-01"

    enabled_second = _root(tmp_path / "both", flags="LOCAL_02_ENABLED=true\n")
    with pytest.raises(InstallationError, match="only enabled Local"):
        resolve_installation(enabled_second, explicit="local", interactive=False)

    only_second = _root(
        tmp_path / "second",
        flags="LOCAL_01_ENABLED=false\nLOCAL_02_ENABLED=true\n",
    )
    with pytest.raises(InstallationError, match="only enabled Local"):
        resolve_installation(only_second, explicit="local", interactive=False)


def test_invalid_enablement_flag_is_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path, flags="LOCAL_01_ENABLED=maybe\n")
    with pytest.raises(InstallationError, match="LOCAL_01_ENABLED must be true or false"):
        resolve_installation(root, interactive=False)


def test_load_project_env_reads_the_explicit_installation(tmp_path: Path, monkeypatch) -> None:
    root = _root(tmp_path, flags="REGIONAL_ENABLED=true\n")
    monkeypatch.delenv("REGIONAL_MARKER", raising=False)
    monkeypatch.delenv("DBMAP_ADMIN_TOKEN", raising=False)
    load_project_env(root, argv=["--publish-target", "local-01", "--target", "regional"])
    assert os.environ["REGIONAL_MARKER"] == "from-regional"
    assert "DBMAP_ADMIN_TOKEN" not in os.environ


def test_load_project_env_reports_a_missing_explicit_environment(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "deployments" / "local-02" / ".env").unlink()
    with pytest.raises(HubCliError, match="Environment file is missing"):
        load_project_env(root, target="local-02")


def test_lan_only_installation_resolves_without_public_endpoints(tmp_path: Path) -> None:
    root = _root(tmp_path, flags="LOCAL_02_ENABLED=true\n")
    selected = resolve_installation(root, "local-02", interactive=False)
    values = parse_env_file(selected.env_file)
    assert values.get("DBMAP_PUBLIC_API_URL", "") == ""
    assert values.get("DBMAP_PUBLIC_MQTT_HOST", "") == ""
    assert values["DBMAP_HUB_ID"] == "hub-b"
    assert selected.name == "local-02"


def test_duplicate_project_hub_hostname_and_port_are_rejected(tmp_path: Path) -> None:
    root = _root(tmp_path)
    local_02 = root / "deployments" / "local-02" / ".env"
    local_02.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-01\nDBMAP_HUB_ID=hub-b\nDBMAP_LAN_IP=192.0.2.20\n",
        encoding="utf-8",
    )
    with pytest.raises(InstallationError, match="COMPOSE_PROJECT_NAME"):
        resolve_installation(root, "local-02", interactive=False)

    local_02.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-a\nDBMAP_LAN_IP=192.0.2.20\n",
        encoding="utf-8",
    )
    with pytest.raises(InstallationError, match="DBMAP_HUB_ID"):
        resolve_installation(root, "local-02", interactive=False)

    local_02.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-b\n"
        "DBMAP_INSTALLATION_HOSTNAME=hub.local\nDBMAP_LAN_IP=192.0.2.20\n",
        encoding="utf-8",
    )
    (root / ".env").write_text(
        (root / ".env").read_text(encoding="utf-8") + "DBMAP_INSTALLATION_HOSTNAME=hub.local\n",
        encoding="utf-8",
    )
    with pytest.raises(InstallationError, match="DBMAP_INSTALLATION_HOSTNAME"):
        resolve_installation(root, "local-02", interactive=False)

    local_02.write_text(
        "COMPOSE_PROJECT_NAME=dbmap-local-02\nDBMAP_HUB_ID=hub-b\n"
        "DBMAP_INSTALLATION_HOSTNAME=hub-b.local\nDBMAP_LAN_IP=192.0.2.10\n"
        "DBMAP_HTTPS_PORT=8443\n",
        encoding="utf-8",
    )
    with pytest.raises(InstallationError, match="published port"):
        resolve_installation(root, "local-02", interactive=False)
