import os
from tempfile import TemporaryDirectory

import paho.mqtt.client as mqtt
import pytest
from app import policy
from app.config import settings


def pytest_configure(config: pytest.Config) -> None:
    # Apply before test modules can import app.main and initialize transports.
    # The process database is this temporary file. Importing the engine here
    # binds it before any test module can retarget settings.database_url.
    # The operator's deployment security file is not part of the unit process.
    os.environ.pop("SP_SECURITY_DOMAIN", None)
    os.environ.pop("SP_SECURITY_CONFIG", None)
    patch = pytest.MonkeyPatch()
    directory = TemporaryDirectory(prefix="dbmap-hub-unit-")
    config.add_cleanup(directory.cleanup)
    config.add_cleanup(patch.undo)
    patch.setattr(settings, "database_url", f"sqlite:///{directory.name}/bootstrap.db")
    patch.setattr(settings, "mqtt_enabled", False)
    patch.setattr(settings, "mqtt_password", "")
    patch.setattr(settings, "mqtt_admin_password", "")

    def reject_live_mqtt(*_args, **_kwargs):
        raise AssertionError("Hub unit tests cannot connect to an MQTT broker")

    for method in ("connect", "connect_async", "reconnect"):
        patch.setattr(mqtt.Client, method, reject_live_mqtt)

    import app.db  # noqa: F401  # bind the engine to the temporary database


@pytest.fixture(autouse=True)
def _restore_local_hub_monitor():
    """Package monitor tests share this process binding. Hub tests keep the Hub host."""
    from app import device_monitor

    device_monitor.bind_local_hub()
    yield


def _test_policy(input_data: dict) -> bool:
    subject = input_data.get("subject", {})
    if not subject.get("authenticated"):
        return False
    if subject.get("role") == "admin":
        return True
    if subject.get("role") == "regional_service":
        return subject.get("id") == "regional-service" and (
            input_data.get("action"), input_data.get("resource", {}).get("type")
        ) in {
            ("regional.integration.read", "regional_integration"),
            ("nodes.lookup_chip", "nodes"),
            ("nodes.create", "nodes"),
            ("nodes.update_lifecycle", "nodes"),
            ("nodes.update_installation", "nodes"),
            ("identities.import_regional", "users"),
        }
    return subject.get("role") == "viewer" and input_data.get("action") in {
        "session.read",
        "devices.list_summary",
        "nodes.read_detail",
        "nodes.lookup_chip",
        "users.read",
        "groups.read",
        "firmware.catalog.read",
        "hub.status.read",
        "observations.read",
    }


@pytest.fixture(autouse=True)
def use_test_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    # API unit tests exercise request enforcement; Rego behavior has its own OPA tests.
    monkeypatch.setattr(policy, "evaluate", _test_policy)


@pytest.fixture(autouse=True)
def disable_device_monitor_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep unit tests deterministic; monitor cycles are exercised explicitly.
    from app import main

    monkeypatch.setattr(main, "start_device_monitor_thread", lambda: None)
