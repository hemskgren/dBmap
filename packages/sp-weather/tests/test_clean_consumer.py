"""Weather storage for a non-acoustic consumer."""

from datetime import UTC, datetime, timedelta

from sensor_platform.weather import (
    WeatherRecordColumns,
    WeatherStore,
    WeatherSupplierColumns,
    cell_for,
    normalize_condition,
)
from sensor_platform.weather.provider import OpenMeteoAdapter, WeatherSample
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Session


class Base(DeclarativeBase):
    pass


class Supplier(WeatherSupplierColumns, Base):
    pass


class Record(WeatherRecordColumns, Base):
    pass


class FixedAdapter(OpenMeteoAdapter):
    def __init__(self) -> None:
        super().__init__(forecast_url="https://forecast.test", archive_url="https://archive.test")
        self.calls = 0

    def fetch(self, *, latitude, longitude, hour, source_mode):
        self.calls += 1
        return WeatherSample(
            supplier_code=61, condition="rain", temperature_c=4.0,
            relative_humidity_pct=80, wind_speed_ms=3, wind_direction_deg=180,
            wind_gusts_ms=5, pressure_hpa=1000, precipitation_mm=0.4,
        )


def test_grid_size_is_part_of_the_cell_identity() -> None:
    stockholm = cell_for(59.33, 18.07, 10)
    finer = cell_for(59.33, 18.07, 5)
    sodertalje = cell_for(59.20, 17.63, 10)
    assert stockholm.cell_id.startswith("10000:")
    assert finer.cell_id.startswith("5000:")
    assert stockholm.cell_id != finer.cell_id
    assert stockholm.cell_id != sodertalje.cell_id
    assert normalize_condition(0) == "clear"
    assert normalize_condition(61) == "rain"
    assert normalize_condition(999) is None


def test_same_cell_and_hour_is_reused_until_the_freshness_window_ends(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'weather.db'}")
    Base.metadata.create_all(engine)
    adapter = FixedAdapter()
    store = WeatherStore(
        Supplier, Record, adapter, cell_km=10, cache_ttl_s=900, live_max_age_hours=6,
    )
    moment = datetime(2026, 12, 12, 12, 10, tzinfo=UTC)
    with Session(engine) as db:
        first = store.resolve(db, latitude=59.33, longitude=18.07, at=moment, ensure=True, now=moment)
        db.commit()
        second = store.resolve(
            db, latitude=59.329, longitude=18.071, at=moment + timedelta(minutes=5),
            ensure=True, now=moment + timedelta(minutes=5),
        )
        assert second.record_id == first.record_id
        assert second.from_cache is True
        assert adapter.calls == 1
        later = moment + timedelta(minutes=20)
        third = store.resolve(
            db, latitude=59.33, longitude=18.07, at=later, ensure=True, now=later,
        )
        db.commit()
        assert third.record_id != first.record_id
        assert third.cell_id == first.cell_id
        assert db.scalar(select(func.count()).select_from(Record)) == 2
        distant = store.resolve(
            db, latitude=59.20, longitude=17.63, at=later, ensure=True, now=later,
        )
        db.commit()
        assert distant.cell_id != first.cell_id
        assert distant.record_id != third.record_id
