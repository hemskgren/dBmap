"""Independent, receive-only MQTT session for dBmap reports."""

import logging
from contextlib import contextmanager
from datetime import UTC, datetime

import paho.mqtt.client as mqtt

from app.config import settings
from app.db import SessionLocal
from app.reports import OBSERVATION_TOPIC, accept_report, admissions, topic_node
from app.sp_security import security

log = logging.getLogger(__name__)


def _connected(client, userdata, flags, reason, properties) -> None:
    if reason.is_failure:
        log.error("Observation broker connection rejected: %s", reason)
        return
    client.subscribe(OBSERVATION_TOPIC, qos=1)


def _subscribed(client, userdata, mid, reasons, properties) -> None:
    if any(reason.is_failure for reason in reasons):
        log.error("Observation subscription rejected: %s", reasons)
    else:
        security.submit_use(settings.mqtt_username, settings.mqtt_password)
        log.info("Observation report subscription active")


def _received(client, userdata, message) -> None:
    now = datetime.now(UTC)
    try:
        # Keep persistence inside the callback, before the MQTT library acknowledges delivery.
        with SessionLocal.begin() as db:
            node_id = topic_node(message.topic)
            try:
                accepted = accept_report(
                    db, topic=message.topic, payload=message.payload, retained=message.retain, received_at=now,
                )
                outcome = "accepted" if accepted else "duplicates"
            except ValueError as exc:
                outcome = "rejected"
                log.warning("Rejected Observation report from %s (%s)", node_id, type(exc).__name__)
            admissions.record(db, node_id, outcome, now)
    except ValueError:
        log.warning("Rejected Observation report from invalid topic")
    except Exception:
        log.exception("Failed to store Observation report")


@contextmanager
def report_subscriber():
    if not settings.mqtt_enabled:
        yield
        return
    if not settings.mqtt_password:
        raise RuntimeError("Observations MQTT requires a dedicated broker credential")
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=settings.mqtt_username, protocol=mqtt.MQTTv5,
    )
    client.username_pw_set(settings.mqtt_username, settings.mqtt_password)
    client.tls_set(ca_certs=settings.mqtt_ca_file)
    client.on_connect = _connected
    client.on_subscribe = _subscribed
    client.on_message = _received
    client.connect_async(settings.mqtt_host, settings.mqtt_port, keepalive=30)
    client.loop_start()
    try:
        yield
    finally:
        client.disconnect()
        client.loop_stop()
