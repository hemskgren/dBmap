"""Exercise the platform store with a non-acoustic consumer schema."""

from datetime import UTC, datetime, timedelta

import pytest
from sensor_platform.observation import ReportColumns, ReportStore
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session


class Base(DeclarativeBase):
    pass


class Report(ReportColumns, Base):
    pass


def test_observation_storage_for_independent_consumer(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fixture.db'}")
    Base.metadata.create_all(engine)
    store = ReportStore(Report)
    start = datetime(2026, 1, 1, tzinfo=UTC)

    def append(db, device, sequence, identity, minutes):
        stamp = start + timedelta(minutes=minutes)
        return store.append(
            db, node_id=device, sequence_number=sequence, observation_id=identity,
            event_time_utc=stamp, received_time_utc=stamp, payload_json='{"temperature":21}',
        )

    with Session(engine) as db:
        assert append(db, "sensor-a", 1, "episode", 0)
        assert not append(db, "sensor-a", 1, "episode", 0)
        with pytest.raises(ValueError, match="different observation_id"):
            append(db, "sensor-a", 1, "different", 0)
        assert append(db, "sensor-b", 1, "episode", 1)
        assert append(db, "sensor-a", 2, "episode", 1)
        db.commit()

    with Session(engine) as db:
        assert store.count(db) == 3
        assert store.count_unique(db) == 2
        assert store.count_unique(db, per_device=False) == 1
        first = store.page(db, order="oldest", page_size=1)
        assert first.total == 3
        assert first.items[0].payload_json == '{"temperature":21}'
        assert append(db, "sensor-b", 2, "another", 2)
        db.commit()
        second = store.page(db, page=2, page_size=1, order="oldest", snapshot_id=first.snapshot_id)
        assert second.total == 3
        assert second.items[0].node_id == "sensor-b"
        third = store.page(db, page=3, page_size=1, order="oldest", snapshot_id=first.snapshot_id)
        assert third.items[0].node_id == "sensor-a"
        assert store.page(db, snapshot_id=first.snapshot_id, page_size=500).items[0].id == third.items[0].id
        assert store.page(
            db, received_from=start + timedelta(minutes=1), received_before=start + timedelta(minutes=2),
        ).total == 2
        assert store.prune(db, received_before=start + timedelta(minutes=1)) == 1
        db.commit()
        assert store.count(db, node_id="sensor-a") == 1
        assert store.latest(db).replace(tzinfo=UTC) == start + timedelta(minutes=2)
