import os
from tempfile import TemporaryDirectory

import paho.mqtt.client as mqtt
import pytest
from app import policy
from app.config import settings


def pytest_configure(config: pytest.Config) -> None:
    # Apply before test modules can import app.main and initialize transports.
    os.environ.pop("SP_SECURITY_DOMAIN", None)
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


@pytest.fixture(autouse=True)
def _retired_report_table_for_payload_tests(request, monkeypatch: pytest.MonkeyPatch) -> None:
    """Payload tests still store reports. Production init_db does not create that table."""
    name = request.node.module.__name__
    if not any(part in name for part in ("observation", "service", "mic_levels", "device_deletion", "device_diag")):
        return
    from app.models import Base, RetiredObservationBase

    original = Base.metadata.create_all

    def create_all(*args, **kwargs):
        original(*args, **kwargs)
        if kwargs.get("tables") is None:
            bind = kwargs.get("bind", args[0] if args else None)
            RetiredObservationBase.metadata.create_all(bind=bind)

    monkeypatch.setattr(Base.metadata, "create_all", create_all)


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
