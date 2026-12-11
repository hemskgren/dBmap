"""Generic Mosquitto dynamic-security client.

Connection settings and product topic ACLs stay with the host. This module
owns the control-topic exchange, role and client updates, and read-back.
"""

from __future__ import annotations

import json
import ssl
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import paho.mqtt.client as mqtt
from paho.mqtt import MQTTException

CONTROL_TOPIC = "$CONTROL/dynamic-security/v1"
RESPONSE_TOPIC = "$CONTROL/dynamic-security/v1/response"

Command = Callable[[dict[str, Any]], dict[str, Any]]


class MqttSecurityError(RuntimeError):
    pass


@dataclass(frozen=True)
class BrokerControl:
    host: str
    port: int
    ca_file: str
    username: str
    password: str


def control_command(broker: BrokerControl, command: dict[str, Any]) -> dict[str, Any]:
    """Send one dynsec command and return its correlated response."""
    connected = threading.Event()
    subscribed = threading.Event()
    response_ready = threading.Event()
    state: dict[str, Any] = {"response": None, "correlation": uuid.uuid4().hex}

    def on_connect(client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            state["error"] = f"broker connect rejected: {reason_code}"
            connected.set()
            return
        connected.set()

    def on_subscribe(client, userdata, mid, reason_code_list, properties) -> None:
        if any(code.is_failure for code in reason_code_list):
            state["error"] = (
                f"broker denied dynamic-security response subscription: {reason_code_list}"
            )
        subscribed.set()

    def on_message(client, userdata, message) -> None:
        try:
            payload = json.loads(message.payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        for result in payload.get("responses", []):
            if result.get("correlationData") == state["correlation"]:
                state["response"] = result
                response_ready.set()
                return

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"sp-control-{uuid.uuid4().hex[:12]}",
        protocol=mqtt.MQTTv5,
    )
    client.username_pw_set(broker.username, broker.password)
    client.tls_set(ca_certs=broker.ca_file, cert_reqs=ssl.CERT_REQUIRED)
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message

    try:
        client.connect(broker.host, broker.port, keepalive=15)
        client.loop_start()
        if not connected.wait(8):
            raise MqttSecurityError(
                "timed out connecting to the MQTT security control API"
            )
        if "error" in state:
            raise MqttSecurityError(state["error"])
        result, _ = client.subscribe(RESPONSE_TOPIC, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS or not subscribed.wait(8):
            raise MqttSecurityError(
                "failed to subscribe to the MQTT security control response"
            )
        if "error" in state:
            raise MqttSecurityError(state["error"])

        command["correlationData"] = state["correlation"]
        info = client.publish(CONTROL_TOPIC, json.dumps({"commands": [command]}), qos=1)
        info.wait_for_publish(timeout=8)
        if not info.is_published():
            raise MqttSecurityError(
                "timed out publishing an MQTT security control request"
            )
        if not response_ready.wait(8):
            raise MqttSecurityError(
                f"timed out waiting for MQTT security command {command['command']}"
            )
        response = state["response"]
        if response.get("error"):
            return response
        return response
    except MqttSecurityError:
        raise
    except (OSError, ValueError, MQTTException) as exc:
        raise MqttSecurityError("MQTT security control request failed") from exc
    finally:
        if client.is_connected():
            client.disconnect()
        client.loop_stop()


def ensure_role(command: Command, rolename: str, acls: list[dict[str, Any]]) -> None:
    result = command({"command": "getRole", "rolename": rolename})
    if result.get("error") == "Role not found":
        result = command({"command": "createRole", "rolename": rolename, "acls": acls})
        if result.get("error"):
            raise MqttSecurityError(f"could not create broker role {rolename}")
    elif result.get("error"):
        raise MqttSecurityError(f"could not inspect broker role {rolename}")
    else:
        result = command({"command": "modifyRole", "rolename": rolename, "acls": acls})
        if result.get("error"):
            raise MqttSecurityError(f"could not update broker role {rolename}")


def ensure_client(command: Command, username: str, password: str, rolename: str) -> None:
    result = command({"command": "getClient", "username": username})
    if result.get("error") == "Client not found":
        result = command(
            {
                "command": "createClient",
                "username": username,
                "password": password,
                "roles": [{"rolename": rolename, "priority": 1}],
            }
        )
    elif result.get("error"):
        raise MqttSecurityError(f"could not inspect broker client {username}")
    else:
        result = command(
            {
                "command": "modifyClient",
                "username": username,
                "password": password,
                "roles": [{"rolename": rolename, "priority": 1}],
            }
        )
    if result.get("error"):
        raise MqttSecurityError(f"could not configure broker client {username}")


def set_client_active(
    command: Command,
    *,
    username: str,
    rolename: str,
    acls: list[dict[str, Any]],
    active: bool,
) -> None:
    ensure_role(command, rolename, acls)
    result = command(
        {
            "command": "enableClient" if active else "disableClient",
            "username": username,
        }
    )
    if result.get("error") not in (None, "Client not found"):
        raise MqttSecurityError("could not change broker client authentication")


def acl_identity(acls: list[dict[str, Any]]) -> set[tuple[str, str, bool]]:
    return {
        (str(item["acltype"]), str(item["topic"]), bool(item["allow"]))
        for item in acls
    }


def access_matches(
    command: Command,
    *,
    username: str,
    rolename: str,
    expected_acls: list[dict[str, Any]],
    active: bool,
) -> bool | None:
    """Return whether broker ACLs and client access match the requested posture.

    ``True`` and ``False`` are confirmed observations. ``None`` means the broker
    response was missing or unusable, so the caller must not claim success.
    """
    client = command({"command": "getClient", "username": username})
    role = command({"command": "getRole", "rolename": rolename})
    errors = {client.get("error"), role.get("error")} - {None}
    if errors:
        if errors <= {"Client not found", "Role not found"}:
            return False
        return None
    client_body = client.get("data", {}).get("client") if isinstance(client.get("data"), dict) else None
    role_body = role.get("data", {}).get("role") if isinstance(role.get("data"), dict) else None
    if not isinstance(client_body, dict) or not isinstance(role_body, dict):
        return None
    acls = role_body.get("acls")
    if not isinstance(acls, list) or any(not isinstance(item, dict) for item in acls):
        return None
    if any("acltype" not in item or "topic" not in item for item in acls):
        return None
    disabled = bool(client_body.get("disabled", False))
    access_ok = (not disabled) if active else disabled
    return access_ok and acl_identity(acls) == acl_identity(expected_acls)


def restore_client_access(
    command: Command,
    *,
    username: str,
    rolename: str,
    acls: list[dict[str, Any]],
    active: bool,
) -> bool:
    """Restore broker access and return True only when a read-back confirms it."""
    set_client_active(
        command,
        username=username,
        rolename=rolename,
        acls=acls,
        active=active,
    )
    return (
        access_matches(
            command,
            username=username,
            rolename=rolename,
            expected_acls=acls,
            active=active,
        )
        is True
    )


def remove_client_and_role(command: Command, username: str, rolename: str) -> None:
    for request, missing in (
        ({"command": "deleteClient", "username": username}, "Client not found"),
        ({"command": "deleteRole", "rolename": rolename}, "Role not found"),
    ):
        result = command(request)
        if result.get("error") not in (None, missing):
            raise MqttSecurityError("could not remove device broker credentials")
