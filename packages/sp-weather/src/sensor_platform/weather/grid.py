"""Kilometre grid for sharing weather without a geographic library.

The projection is equirectangular on a sphere of radius 6371 km. One degree of
latitude is ``2 * pi * 6371 / 360``, about 111.195 km. A configured cell is
that many kilometres north-south. East-west, the same length is measured at
the cell centre, so longitude spacing widens toward the poles.

WGS84's meridional radius of curvature is about 6335 km to 6400 km. Against
the 6371 km sphere that is roughly half a percent, about 50 m on a 10 km cell.
The configured cell size is a cache identity, not a statement of supplier accuracy.

The cell id starts with the size in metres. A 10 km record is never reused as
a 5 km record.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

EARTH_RADIUS_KM = 6371.0
METRES_PER_DEGREE_LAT = 2 * math.pi * EARTH_RADIUS_KM * 1000 / 360
MIN_CELL_KM = 5.0
DEFAULT_CELL_KM = 10.0


@dataclass(frozen=True)
class WeatherCell:
    cell_id: str
    cell_km: float
    latitude: float
    longitude: float


def cell_for(latitude: float, longitude: float, cell_km: float) -> WeatherCell:
    """Return the deterministic cell and the centre sent to the provider."""
    if not math.isfinite(latitude) or not -90.0 <= latitude <= 90.0:
        raise ValueError("latitude must be between -90 and 90")
    if not math.isfinite(longitude) or not -180.0 <= longitude <= 180.0:
        raise ValueError("longitude must be between -180 and 180")
    if not math.isfinite(cell_km) or cell_km < MIN_CELL_KM:
        raise ValueError(f"weather cell size must be at least {MIN_CELL_KM:g} km")
    size_m = round(cell_km * 1000)
    metres = float(size_m)
    dlat = metres / METRES_PER_DEGREE_LAT
    lat_index = math.floor(latitude / dlat)
    lat_south = lat_index * dlat
    if lat_south >= 90.0:
        lat_index -= 1
        lat_south = lat_index * dlat
    lat_mid = min(90.0, lat_south + dlat / 2)
    cosine = math.cos(math.radians(lat_mid))
    lon = ((longitude + 180.0) % 360.0) - 180.0
    if abs(cosine) < 1e-4:
        lon_index = 0
        lon_mid = 0.0
    else:
        dlon = metres / (METRES_PER_DEGREE_LAT * abs(cosine))
        lon_index = math.floor((lon + 180.0) / dlon)
        lon_mid = -180.0 + (lon_index + 0.5) * dlon
        if lon_mid >= 180.0:
            lon_mid -= 360.0
    return WeatherCell(
        cell_id=f"{size_m}:{lat_index}:{lon_index}",
        cell_km=size_m / 1000,
        latitude=lat_mid,
        longitude=lon_mid,
    )
