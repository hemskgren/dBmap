"""dBmap report acceptance on top of Sensor Platform storage."""

import json
from datetime import UTC, datetime

from sensor_platform.observation import ReportStore
from sensor_platform.observation.counters import AdmissionStore
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import (
    Observation,
    ObservationAdmissionBucket,
    ObservationAdmissionTotals,
)
from app.report_schema import ObservationBody, ObservationView

OBSERVATION_TOPIC = "esp-ear/local/+/observation"
store = ReportStore(Observation)
admissions = AdmissionStore(ObservationAdmissionTotals, ObservationAdmissionBucket)


def topic_node(topic: str) -> str:
    family, scope, slug, message = (topic.split("/") + [""] * 4)[:4]
    if (family, scope, message) != ("esp-ear", "local", "observation") or topic != (
        f"esp-ear/local/{slug}/observation"
    ) or not slug or slug != slug.lower() or "+" in slug or "#" in slug:
        raise ValueError("invalid Observation topic")
    return slug.upper()


def accept_report(
    db: Session, *, topic: str, payload: bytes, retained: bool, received_at: datetime,
) -> bool:
    """Accept an event delivered through the authenticated broker subscription.

    Hub provisions a registered Ear's literal publish ACL and removes it
    during deactivation. The broker binds the authenticated publisher to the
    topic. Validate the independent identity asserted by the payload here.
    """
    node_id = topic_node(topic)
    if retained:
        raise ValueError("retained Observation report")
    body = ObservationBody.model_validate_json(payload)
    if body.identity.node_id.upper() != node_id:
        raise ValueError("observation node_id does not match topic")
    body.identity.node_id = node_id
    exclude = None
    if "acoustic_start_utc" not in body.context.model_fields_set:
        exclude = {"context": {"acoustic_start_utc"}}
    return store.append(
        db, node_id=node_id, sequence_number=body.identity.sequence_number,
        observation_id=str(body.identity.observation_id), event_time_utc=body.context.event_time_utc,
        received_time_utc=received_at, payload_json=body.model_dump_json(by_alias=True, exclude=exclude),
    )


def delete_reports(
    db: Session, *, node_id: str | None, observation_id: str | None,
    received_before: datetime | None,
) -> tuple[int, int]:
    """Delete report rows only. Admission, events, weather, and security stay."""
    statement = delete(Observation)
    if node_id is not None:
        statement = statement.where(
            Observation.node_id == node_id, Observation.observation_id == observation_id,
        )
    if received_before is not None:
        statement = statement.where(Observation.received_time_utc < received_before)
    deleted = int(db.execute(statement).rowcount or 0)
    db.commit()
    remaining = store.count(db, node_id=node_id, observation_id=observation_id)
    return deleted, remaining


def public_report(row: Observation) -> ObservationView:
    timestamp = row.received_time_utc
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return ObservationView(**json.loads(row.payload_json), received_time_utc=timestamp)
