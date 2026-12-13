"""Regional security generation from enabled Local Hub IDs."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from lib.installation import InstallationError
from lib.regional_security import ensure_regional_security, proposed_configuration

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "deploy" / "regional" / "sp-security.json"


def _catalog(root: Path) -> None:
    (root / "deploy" / "regional").mkdir(parents=True)
    (root / "deploy" / "regional" / "sp-security.json").write_text(
        TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (root / "deploy" / "compose-targets.json").write_text(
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
                    "env_file": "deployments/regional/.env",
                    "compose_file": "regional/compose.yaml",
                    "hub_id_variable": "REGIONAL_HUB_ID",
                },
            }
        ),
        encoding="utf-8",
    )


def _env(path: Path, hub_id: str, token: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"DBMAP_HUB_ID={hub_id}\nDBMAP_ADMIN_TOKEN={token}\n",
        encoding="utf-8",
    )


def _flags(root: Path, *, local_01: str = "true", local_02: str = "false") -> None:
    (root / ".env").write_text(
        f"LOCAL_01_ENABLED={local_01}\nLOCAL_02_ENABLED={local_02}\nREGIONAL_ENABLED=true\n",
        encoding="utf-8",
    )


def _credential_ids(path: Path) -> list[str]:
    body = json.loads(path.read_text(encoding="utf-8"))
    return [row["id"] for row in body["credentials"]]


def test_fresh_installation_creates_the_security_file(tmp_path, capsys):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root, local_02="false")
    _env(root / "deployments" / "local-01" / ".env", "hub-a", token="local-admin-secret")
    destination = root / "deployments" / "regional" / "sp-security.json"
    ensure_regional_security(root)
    assert destination.is_file()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert _credential_ids(destination) == [
        "regional.bootstrap.admin",
        "regional.admin",
        "regional.viewer",
        "regional.outbound.hub-a",
    ]
    body = json.loads(destination.read_text(encoding="utf-8"))
    outbound = next(row for row in body["credentials"] if row["id"] == "regional.outbound.hub-a")
    assert outbound["principal_id"] == "hub-a"
    assert outbound["epoch"] == "hub-a-api-1"
    assert outbound["secret_env"] == "HUB_A_API_TOKEN"
    assert outbound["optional"] is True
    assert "local-admin-secret" not in destination.read_text(encoding="utf-8")
    assert "Created deployments/regional/sp-security.json" in capsys.readouterr().out


def test_enabled_local_01_omits_disabled_local_02(tmp_path):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root, local_01="true", local_02="false")
    _env(root / "deployments" / "local-01" / ".env", "hub-west-01")
    _env(root / "deployments" / "local-02" / ".env", "hub-east-02", token="disabled-local-secret")
    ensure_regional_security(root)
    text = (root / "deployments" / "regional" / "sp-security.json").read_text(encoding="utf-8")
    assert "regional.outbound.hub-west-01" in text
    assert "hub-east-02" not in text
    assert "disabled-local-secret" not in text


def test_both_local_installations_are_included_in_catalog_order(tmp_path):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root, local_01="true", local_02="true")
    _env(root / "deployments" / "local-01" / ".env", "hub-a")
    _env(root / "deployments" / "local-02" / ".env", "hub-b")
    ensure_regional_security(root)
    assert _credential_ids(root / "deployments" / "regional" / "sp-security.json") == [
        "regional.bootstrap.admin",
        "regional.admin",
        "regional.viewer",
        "regional.outbound.hub-a",
        "regional.outbound.hub-b",
    ]


def test_missing_installation_configuration_does_not_create_the_file(tmp_path):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root, local_01="true", local_02="true")
    _env(root / "deployments" / "local-01" / ".env", "hub-a")
    destination = root / "deployments" / "regional" / "sp-security.json"
    with pytest.raises(InstallationError, match="Environment file is missing"):
        ensure_regional_security(root)
    assert not destination.exists()

    _env(root / "deployments" / "local-02" / ".env", "")
    with pytest.raises(InstallationError, match="DBMAP_HUB_ID"):
        ensure_regional_security(root)
    assert not destination.exists()

    _env(root / "deployments" / "local-02" / ".env", "Hub-B")
    with pytest.raises(InstallationError, match="cannot be used as an outbound credential"):
        ensure_regional_security(root)
    assert not destination.exists()

    (root / "deploy" / "regional" / "sp-security.json").unlink()
    _env(root / "deployments" / "local-02" / ".env", "hub-b")
    with pytest.raises(InstallationError, match="Generic security configuration is missing"):
        ensure_regional_security(root)
    assert not destination.exists()


def test_existing_invalid_inputs_leave_the_file_unchanged(tmp_path):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root)
    _env(root / "deployments" / "local-01" / ".env", "hub-a")
    destination = root / "deployments" / "regional" / "sp-security.json"
    destination.parent.mkdir(parents=True)
    destination.write_text('{"kept":true}\n', encoding="utf-8")
    (root / "deployments" / "local-01" / ".env").write_text("DBMAP_HUB_ID=\n", encoding="utf-8")
    with pytest.raises(InstallationError, match="DBMAP_HUB_ID"):
        ensure_regional_security(root)
    assert destination.read_text(encoding="utf-8") == '{"kept":true}\n'


def test_identical_configuration_is_not_overwritten(tmp_path, capsys):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root)
    _env(root / "deployments" / "local-01" / ".env", "hub-a", token="local-admin-secret")
    ensure_regional_security(root)
    capsys.readouterr()
    destination = root / "deployments" / "regional" / "sp-security.json"
    reformatted = json.dumps(json.loads(destination.read_text(encoding="utf-8")), indent=4, sort_keys=True)
    destination.write_text(reformatted + "\n", encoding="utf-8")
    before = destination.read_bytes()
    ensure_regional_security(root)
    assert destination.read_bytes() == before
    captured = capsys.readouterr()
    assert "matches the generated configuration" in captured.out
    assert "local-admin-secret" not in captured.out
    assert "local-admin-secret" not in captured.err


def test_differing_configuration_reports_additions_and_removals_without_overwrite(tmp_path, capsys):
    root = tmp_path / "dBmap"
    _catalog(root)
    _flags(root, local_01="true", local_02="true")
    _env(root / "deployments" / "local-01" / ".env", "hub-a", token="local-admin-secret")
    _env(root / "deployments" / "local-02" / ".env", "hub-b", token="second-admin-secret")
    proposed = proposed_configuration(root)
    existing = json.loads(json.dumps(proposed))
    outbound = next(row for row in existing["credentials"] if row["id"] == "regional.outbound.hub-a")
    outbound["epoch"] = "hub-a-api-2"
    outbound["planted_secret"] = "planted-credential-secret"
    existing["credentials"].append(
        {
            "id": "regional.outbound.hub-old",
            "principal_id": "hub-old",
            "generation": 1,
            "epoch": "hub-old-api-1",
            "secret_env": "HUB_OLD_API_TOKEN",
            "purpose": "peer API client",
            "method": "bearer",
            "direction": "outbound",
            "optional": True,
        }
    )
    existing["credentials"] = [
        row for row in existing["credentials"] if row["id"] != "regional.outbound.hub-b"
    ]
    destination = root / "deployments" / "regional" / "sp-security.json"
    destination.parent.mkdir(parents=True)
    destination.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    before = destination.read_bytes()
    ensure_regional_security(root)
    assert destination.read_bytes() == before
    captured = capsys.readouterr()
    assert "was not changed" in captured.out
    assert "added regional.outbound.hub-b" in captured.out
    assert "removed regional.outbound.hub-old" in captured.out
    assert "regional.outbound.hub-a epoch:" in captured.out
    assert "hub-a-api-2" in captured.out
    assert "hub-a-api-1" in captured.out
    assert "planted_secret differs" in captured.out
    assert "planted-credential-secret" not in captured.out
    assert "local-admin-secret" not in captured.out
    assert "second-admin-secret" not in captured.out
