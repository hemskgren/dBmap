"""Dynsec control client and read-back. No product topics."""

import pytest
from sensor_platform.security.mqtt import (
    BrokerControl,
    MqttSecurityError,
    access_matches,
    control_command,
    restore_client_access,
)


def test_connect_failure_is_reported_as_security_error(monkeypatch) -> None:
    class _Client:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def username_pw_set(self, *_args, **_kwargs) -> None:
            return None

        def tls_set(self, *_args, **_kwargs) -> None:
            return None

        def connect(self, *_args, **_kwargs) -> None:
            raise OSError("Temporary failure in name resolution")

        def is_connected(self) -> bool:
            return False

        def loop_stop(self) -> None:
            return None

    monkeypatch.setattr(
        "sensor_platform.security.mqtt.mqtt.Client",
        _Client,
    )
    with pytest.raises(MqttSecurityError, match="security control request failed"):
        control_command(
            BrokerControl("broker.example", 8883, "ca.pem", "admin", "secret"),
            {"command": "getClient", "username": "device-1"},
        )


def test_read_back_requires_a_usable_client_and_role() -> None:
    expected = [{"acltype": "publishClientSend", "topic": "device/1/hello", "allow": True}]
    state = {
        "disabled": True,
        "acls": [],
        "client_error": None,
        "role_error": None,
        "client_data": True,
    }

    def command(body):
        if body["command"] == "getClient":
            if state["client_error"]:
                return {"command": "getClient", "error": state["client_error"]}
            if not state["client_data"]:
                return {"command": "getClient"}
            return {
                "command": "getClient",
                "data": {"client": {"username": body["username"], "disabled": state["disabled"]}},
            }
        if body["command"] == "getRole":
            if state["role_error"]:
                return {"command": "getRole", "error": state["role_error"]}
            return {
                "command": "getRole",
                "data": {"role": {"rolename": body["rolename"], "acls": state["acls"]}},
            }
        if body["command"] == "modifyRole":
            state["acls"] = body["acls"]
            return {"command": "modifyRole"}
        if body["command"] == "enableClient":
            state["disabled"] = False
            return {"command": "enableClient"}
        if body["command"] == "getRole" and body.get("error"):
            return body
        return {"command": body["command"]}

    assert (
        access_matches(
            command,
            username="device-1",
            rolename="device-1",
            expected_acls=expected,
            active=True,
        )
        is False
    )
    assert (
        restore_client_access(
            command,
            username="device-1",
            rolename="device-1",
            acls=expected,
            active=True,
        )
        is True
    )
    state["client_data"] = False
    assert (
        access_matches(
            command,
            username="device-1",
            rolename="device-1",
            expected_acls=expected,
            active=True,
        )
        is None
    )
    state["client_data"] = True
    state["client_error"] = "broker unavailable"
    assert (
        access_matches(
            command,
            username="device-1",
            rolename="device-1",
            expected_acls=expected,
            active=True,
        )
        is None
    )
