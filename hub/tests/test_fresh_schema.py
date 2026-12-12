"""A new Hub database does not recreate retired Observation or weather storage."""

from app.models import Base, DeviceObservationBucket, DeviceObservationStats


def test_fresh_metadata_omits_retired_observation_storage() -> None:
    names = set(Base.metadata.tables)
    assert "observations" not in names
    assert "regional_environmental_contexts" not in names
    stats = set(DeviceObservationStats.__table__.columns.keys())
    buckets = set(DeviceObservationBucket.__table__.columns.keys())
    for column in ("received", "accepted", "rejected", "duplicates", "hub_updated_at", "has_hub"):
        assert column not in stats
        assert column not in buckets
