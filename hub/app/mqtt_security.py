"""Local Hub broker policy on top of the Sensor Platform dynsec client.

Product topic ACLs and the Hub broker account stay here. The control-topic
client, role updates, and read-back live in ``sensor_platform.security.mqtt``.
"""

from typing import Any

from sensor_platform.security.mqtt import (
    BrokerControl,
    MqttSecurityError,
    access_matches,
    control_command,
    ensure_client,
    ensure_role,
    remove_client_and_role,
    restore_client_access,
    set_client_active,
)

from app.config import settings
from app.topics import topic_root

__all__ = [
    "MqttSecurityError",
    "broker_lifecycle_matches",
    "ensure_broker_security",
    "ensure_node_security",
    "remove_node_security",
    "restore_node_security",
    "set_node_security_active",
]


def _broker() -> BrokerControl:
    return BrokerControl(
        host=settings.mqtt_host,
        port=settings.mqtt_port,
        ca_file=settings.mqtt_ca_file,
        username=settings.mqtt_admin_username,
        password=settings.mqtt_admin_password,
    )


def _command(command: dict[str, Any]) -> dict[str, Any]:
    return control_command(_broker(), command)


def _node_acls(node_type: str, node_id: str) -> list[dict[str, Any]]:
    root = topic_root(node_type, node_id)
    acls = [
        {"acltype": "publishClientSend", "topic": f"{root}/{name}", "allow": True}
        for name in ("hello", "keepalive", "health", "status", "ack")
    ]
    acls.extend(
        [
            {
                "acltype": "publishClientReceive",
                "topic": f"{root}/{name}",
                "allow": True,
            }
            for name in ("command", "config")
        ]
    )
    acls.extend(
        [
            {"acltype": acltype, "topic": f"{root}/{name}", "allow": True}
            for name in ("command", "config")
            for acltype in ("subscribeLiteral", "unsubscribeLiteral")
        ]
    )
    if node_type == "ear":
        acls.append(
            {
                "acltype": "publishClientSend",
                "topic": f"{root}/observation",
                "allow": True,
            }
        )
    return acls


def _role_name(node_id: str) -> str:
    return f"node-{node_id.lower()}"


def ensure_broker_security() -> None:
    _command(
        {
            "command": "setDefaultACLAccess",
            "acls": [
                {"acltype": "publishClientSend", "allow": False},
                {"acltype": "publishClientReceive", "allow": False},
                {"acltype": "subscribe", "allow": False},
                {"acltype": "unsubscribe", "allow": False},
            ],
        }
    )

    hub_acls: list[dict[str, Any]] = []
    for kind in ("esp-output", "esp-ear"):
        root = f"{kind}/local/#"
        hub_acls.extend(
            [
                {"acltype": "subscribePattern", "topic": root, "allow": True},
                {"acltype": "publishClientReceive", "topic": root, "allow": True},
                {
                    "acltype": "publishClientSend",
                    "topic": f"{kind}/local/+/command",
                    "allow": True,
                },
            ]
        )
    for topic in (
        "$SYS/broker/clients/connected",
        "$SYS/broker/clients/total",
        "$SYS/broker/bytes/received",
        "$SYS/broker/bytes/sent",
        "$SYS/broker/uptime",
        "$SYS/broker/version",
    ):
        hub_acls.extend(
            [
                {"acltype": "subscribeLiteral", "topic": topic, "allow": True},
                {"acltype": "publishClientReceive", "topic": topic, "allow": True},
            ]
        )
    ensure_role(_command, "dbmap-hub", hub_acls)
    ensure_client(_command, settings.mqtt_username, settings.mqtt_password, "dbmap-hub")
    if settings.observations_mqtt_password:
        ensure_observations_reader(_command, settings.observations_mqtt_password)


    democlient = _command({"command": "deleteClient", "username": "democlient"})
    if democlient.get("error") not in (None, "Client not found"):
        raise MqttSecurityError("could not remove the default Mosquitto demo client")
    default_user = _command({"command": "deleteClient", "username": "user"})
    if default_user.get("error") not in (None, "Client not found"):
        raise MqttSecurityError("could not remove the default Mosquitto user")


def ensure_observations_reader(command, password: str) -> None:
    topic = "esp-ear/local/+/observation"
    role = "dbmap-observations"
    acls = [
        {"acltype": rule, "topic": topic, "allow": True}
        for rule in ("subscribePattern", "publishClientReceive")
    ]
    ensure_role(command, role, acls)
    ensure_client(command, "observations", password, role)


def prepare_node_security(node_id: str, reference: str) -> dict | None:
    from app.mqtt_telemetry import active_broker

    channel = active_broker()
    if channel is None:
        return None
    try:
        return channel.prepare_client(_command, username=node_id.lower(), new_reference=reference)
    except RuntimeError as exc:
        raise MqttSecurityError("could not prepare broker credential") from exc


def ensure_node_security(
    node_type: str, node_id: str, password: str, *, intent: dict | None = None,
) -> None:
    role = _role_name(node_id)
    ensure_role(_command, role, _node_acls(node_type, node_id))
    from app.mqtt_telemetry import active_broker

    channel = active_broker()
    if channel is None or intent is None:
        ensure_client(_command, node_id.lower(), password, role)
        return
    try:
        outcome = channel.apply_prepared_client(
            _command, intent=intent, password=password, roles=[{"rolename": role, "priority": 1}],
        )
    except RuntimeError as exc:
        raise MqttSecurityError("could not configure broker client") from exc
    if outcome != "installed":
        raise MqttSecurityError("could not confirm the broker client")


def set_node_security_active(node_type: str, node_id: str, active: bool) -> None:
    username = node_id.lower()
    set_client_active(
        _command,
        username=username,
        rolename=_role_name(node_id),
        acls=_node_acls(node_type, node_id) if active else [],
        active=active,
    )


def broker_lifecycle_matches(
    node_type: str, node_id: str, *, active: bool
) -> bool | None:
    username = node_id.lower()
    return access_matches(
        _command,
        username=username,
        rolename=_role_name(node_id),
        expected_acls=_node_acls(node_type, node_id) if active else [],
        active=active,
    )


def restore_node_security(node_type: str, node_id: str, *, active: bool) -> bool:
    username = node_id.lower()
    return restore_client_access(
        _command,
        username=username,
        rolename=_role_name(node_id),
        acls=_node_acls(node_type, node_id) if active else [],
        active=active,
    )


def remove_node_security(node_id: str) -> None:
    remove_client_and_role(_command, node_id.lower(), _role_name(node_id))
