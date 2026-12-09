"""SP_SECURITY_DOMAIN overrides the JSON domain without a product-specific loader.

These tests use temporary files so they still pass after CI copies this module
into a directory that is not the product checkout.
"""

import json
from pathlib import Path

from sensor_platform.security.config import load_security_config
from sensor_platform.security.host import SecurityHost
from sqlalchemy import create_engine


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
