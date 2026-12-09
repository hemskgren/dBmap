"""SP_SECURITY_DOMAIN overrides the JSON domain without a product-specific loader."""

import json
from pathlib import Path

from sensor_platform.security.config import load_security_config
from sensor_platform.security.host import SecurityHost
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[2]


def write_config(path: Path, domain: str = "local-01") -> None:
    path.write_text(json.dumps({
        "schema_version": 1,
        "domain": domain,
        "participants": [
            {"service": "hub", "base_path": "/api/v1/security"},
            {"service": "observations", "base_path": "/api/v1/security/observations"},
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
    }))


def test_json_domain_remains_when_the_override_is_absent(tmp_path, monkeypatch):
    path = tmp_path / "security.json"
    write_config(path)
    monkeypatch.delenv("SP_SECURITY_DOMAIN", raising=False)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    loaded = load_security_config()
    assert loaded.status == "ready"
    assert loaded.config.domain == "local-01"


def test_valid_override_becomes_the_runtime_domain(tmp_path, monkeypatch):
    path = tmp_path / "security.json"
    write_config(path)
    monkeypatch.setenv("SP_SECURITY_DOMAIN", "se-sth-01")
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "synthetic-administrator")
    loaded = load_security_config()
    assert loaded.config.domain == "se-sth-01"
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'hub.db'}"))
    with host.run():
        identity = host.public_identity()
        assert identity["domain"] == "se-sth-01"
        assert identity["configuration_status"] == "ready"
        assert identity["service_id"] == "hub"
        assert identity["participants"] == [
            {"service": "hub", "base_path": "/api/v1/security"},
            {"service": "observations", "base_path": "/api/v1/security/observations"},
        ]
        assert host.binding_states["local.admin"] == "initialized"
        assert host.api_prefix() == "/api/v1/security"


def test_empty_override_is_invalid_and_does_not_use_the_json_domain(tmp_path, monkeypatch):
    path = tmp_path / "security.json"
    write_config(path, domain="local-01")
    monkeypatch.setenv("SP_SECURITY_DOMAIN", "")
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    loaded = load_security_config()
    assert loaded.status == "invalid"
    assert loaded.config is None
    assert "SP_SECURITY_DOMAIN" in loaded.detail
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'empty.db'}"))
    with host.run():
        assert host.public_identity()["domain"] is None
        assert host.public_identity()["configuration_status"] == "invalid"


def test_invalid_override_is_invalid_and_does_not_use_the_json_domain(tmp_path, monkeypatch):
    path = tmp_path / "security.json"
    write_config(path)
    monkeypatch.setenv("SP_SECURITY_DOMAIN", "SE STH")
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    loaded = load_security_config()
    assert loaded.status == "invalid"
    assert loaded.config is None
    host = SecurityHost(create_engine(f"sqlite:///{tmp_path / 'invalid.db'}"))
    with host.run():
        assert host.public_identity()["domain"] is None


def test_two_installations_share_one_file_and_resolve_different_domains(tmp_path, monkeypatch):
    path = tmp_path / "security.json"
    write_config(path)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(path))
    monkeypatch.setenv("DBMAP_ADMIN_TOKEN", "synthetic-administrator")
    domains = {}
    for service, domain, database in (
        ("hub", "se-sth-01", "first.db"),
        ("observations", "se-sth-02", "second.db"),
    ):
        monkeypatch.setenv("SP_SECURITY_DOMAIN", domain)
        monkeypatch.setenv("SP_SECURITY_SERVICE_ID", service)
        host = SecurityHost(create_engine(f"sqlite:///{tmp_path / database}"))
        with host.run():
            domains[service] = host.public_identity()["domain"]
            assert host.binding_states["local.admin"] == "initialized"
    assert domains == {"hub": "se-sth-01", "observations": "se-sth-02"}


def test_local_tracked_files_resolve_one_domain_and_regional_keeps_its_json(monkeypatch):
    observations = ROOT / "deploy/local/observations-security.json"
    regional = ROOT / "deploy/regional/sp-security.json"
    monkeypatch.delenv("SP_SECURITY_DOMAIN", raising=False)
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(regional))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "hub")
    regional_loaded = load_security_config()
    assert regional_loaded.status == "ready"
    assert regional_loaded.config.domain == "regional"
    assert [row.service for row in regional_loaded.config.participants] == ["hub"]

    monkeypatch.setenv("SP_SECURITY_DOMAIN", "se-sth-01")
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(observations))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "observations")
    observations_loaded = load_security_config()
    assert observations_loaded.config.domain == "se-sth-01"
    assert json.loads(observations.read_text())["domain"] == "local-01"


def test_tracked_local_security_files_are_installation_neutral():
    hub = json.loads((ROOT / "deploy/local/sp-security.json").read_text(encoding="utf-8"))
    observations = json.loads((ROOT / "deploy/local/observations-security.json").read_text(encoding="utf-8"))
    assert hub["domain"] == "local-01"
    assert observations["domain"] == "local-01"
    assert {row["service"] for row in hub["participants"]} == {"hub", "observations"}
    assert {row["service"] for row in observations["participants"]} == {"observations"}
    for body in (hub, observations):
        for credential in body["credentials"]:
            assert set(credential) >= {"id", "secret_env"}
            assert "secret" not in credential


def test_local_compose_requires_the_domain_variable():
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    required = "SP_SECURITY_DOMAIN: ${SP_SECURITY_DOMAIN:?Set SP_SECURITY_DOMAIN in .env}"
    assert compose.count(required) == 2
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "SP_SECURITY_DOMAIN=" in example
    regional = (ROOT / "regional/compose.yaml").read_text(encoding="utf-8")
    assert "SP_SECURITY_DOMAIN" not in regional
