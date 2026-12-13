"""Tracked Security files stay installation-neutral.

CI copies tests/sp_security/*.py into a neutral directory and runs them there.
That directory is not inside the checkout, so a fixed parent walk cannot find
these product files. These tests stay in the checkout and use the same parent
depth as the other deployment tests.
"""

import json
from pathlib import Path

from sensor_platform.security.config import load_security_config

ROOT = Path(__file__).resolve().parents[2]
NEUTRAL_COPIES = ROOT / "tests" / "sp_security"


def test_neutral_consumer_copies_do_not_address_the_checkout():
    for path in NEUTRAL_COPIES.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "deploy/" not in text
        assert "compose.yaml" not in text
        assert ".env.example" not in text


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
    assert [row.id for row in regional_loaded.config.credentials] == [
        "regional.bootstrap.admin",
        "regional.admin",
        "regional.viewer",
    ]

    monkeypatch.setenv("SP_SECURITY_DOMAIN", "hub-a")
    monkeypatch.setenv("SP_SECURITY_CONFIG", str(observations))
    monkeypatch.setenv("SP_SECURITY_SERVICE_ID", "observations")
    observations_loaded = load_security_config()
    assert observations_loaded.status == "ready"
    assert observations_loaded.config.domain == "hub-a"
    assert json.loads(observations.read_text(encoding="utf-8"))["domain"] == "local-01"


def test_tracked_local_security_files_are_installation_neutral():
    hub = json.loads((ROOT / "deploy/local/sp-security.json").read_text(encoding="utf-8"))
    observations = json.loads(
        (ROOT / "deploy/local/observations-security.json").read_text(encoding="utf-8")
    )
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
