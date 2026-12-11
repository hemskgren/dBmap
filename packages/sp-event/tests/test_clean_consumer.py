"""Exercise Event storage with a non-acoustic consumer schema."""

from datetime import UTC, datetime, timedelta

import pytest
from sensor_platform.event import (
    EventColumns,
    EventMemberColumns,
    EventRevision,
    EventStore,
    MemberRef,
    RevisionRejected,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session


class Base(DeclarativeBase):
    pass


class Event(EventColumns, Base):
    pass


class Member(EventMemberColumns, Base):
    pass


def _revision(state, members, **kwargs):
    return EventRevision(
        state=state,
        members=tuple(MemberRef(device, observation) for device, observation in members),
        interval_start_utc=kwargs.get("start"),
        interval_end_utc=kwargs.get("end"),
        analysis_ref=kwargs.get("ref"),
        analysis=kwargs.get("analysis", {"reading": "warm"}),
        promoted_at=kwargs.get("promoted_at"),
    )


def test_event_identity_survives_growth_and_repeat_publication(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fixture.db'}")
    Base.metadata.create_all(engine)
    store = EventStore(Event, Member)
    start = datetime(2026, 5, 1, tzinfo=UTC)
    later = start + timedelta(minutes=5)

    with Session(engine) as db:
        created = store.create(db, _revision(
            "candidate", [("thermometer", "cycle")], start=start, end=later, ref="run-1",
        ))
        db.commit()
        event_id = created.event_id

    with Session(engine) as db:
        repeat = store.apply(db, event_id, _revision(
            "candidate", [("thermometer", "cycle")], start=start, end=later, ref="run-1",
        ))
        assert repeat.outcome == "unchanged"
        assert repeat.event.event_id == event_id
        grown = store.apply(db, event_id, _revision(
            "candidate",
            [("thermometer", "cycle"), ("thermometer", "follow-up")],
            start=start, end=later + timedelta(minutes=1), ref="run-2",
            analysis={"reading": "warmer"},
        ))
        assert grown.outcome == "updated"
        assert grown.event.event_id == event_id
        assert len(grown.event.members) == 2
        promoted = store.apply(db, event_id, _revision(
            "promoted",
            [("thermometer", "cycle"), ("thermometer", "follow-up")],
            start=start, end=later, ref="run-3", analysis={"reading": "held"},
        ))
        assert promoted.outcome == "updated"
        assert promoted.previous_state == "candidate"
        assert promoted.event.event_id == event_id
        assert promoted.event.state == "promoted"
        assert promoted.event.promoted_at is not None
        with pytest.raises(RevisionRejected, match="demotion"):
            store.apply(db, event_id, _revision(
                "candidate",
                [("thermometer", "cycle"), ("thermometer", "follow-up")],
                start=start, end=later,
            ))
        with pytest.raises(RevisionRejected, match="membership_shrink"):
            store.apply(db, event_id, _revision(
                "promoted", [("thermometer", "cycle")], start=start, end=later,
            ))
        db.commit()

    with Session(engine) as db:
        stored = store.get(db, event_id)
        assert stored is not None
        assert stored.state == "promoted"
        assert {member.observation_id for member in stored.members} == {"cycle", "follow-up"}
        assert stored.analysis == {"reading": "held"}
        page = store.page(db, device_id="thermometer", observation_id="cycle")
        assert page.total == 1
        assert page.items[0].event_id == event_id
        assert "payload" not in stored.analysis
