"""Monotonic sequence shared by retained Device Monitor event sources."""

from sqlalchemy import text
from sqlalchemy.orm import Session


def allocate(db: Session) -> int:
    result = db.execute(
        text("UPDATE device_event_sequence SET value = value + 1 WHERE id = 1 RETURNING value")
    )
    value = result.scalar_one_or_none()
    result.close()
    if value is None:
        raise RuntimeError("device event sequence is not initialized")
    return int(value)
