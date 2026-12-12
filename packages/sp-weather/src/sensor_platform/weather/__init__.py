"""Reusable weather retrieval, normalization, and persistence.

The grid is a sharing bucket. It is not the supplier's spatial accuracy.
"""

from .conditions import normalize_condition
from .grid import DEFAULT_CELL_KM, MIN_CELL_KM, WeatherCell, cell_for
from .model import WeatherRecordColumns, WeatherSupplierColumns
from .provider import OpenMeteoAdapter, WeatherSample
from .store import WeatherSnapshot, WeatherStore, ensure_supplier

__all__ = [
    "DEFAULT_CELL_KM",
    "MIN_CELL_KM",
    "OpenMeteoAdapter",
    "WeatherCell",
    "WeatherRecordColumns",
    "WeatherSample",
    "WeatherSnapshot",
    "WeatherStore",
    "WeatherSupplierColumns",
    "cell_for",
    "ensure_supplier",
    "normalize_condition",
]
