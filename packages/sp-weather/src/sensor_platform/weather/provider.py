"""Open-Meteo adapter. One supplier, no failover."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .conditions import normalize_condition

HOURLY_VARS = (
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "surface_pressure",
    "precipitation",
    "weather_code",
)

OPEN_METEO_ID = "open-meteo"
OPEN_METEO_NAME = "Open-Meteo"
OPEN_METEO_ATTRIBUTION = "Weather data by Open-Meteo.com"
OPEN_METEO_LICENSE = "https://creativecommons.org/licenses/by/4.0/"


class WeatherProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class WeatherSample:
    supplier_code: int | None
    condition: str | None
    temperature_c: float | None
    relative_humidity_pct: float | None
    wind_speed_ms: float | None
    wind_direction_deg: float | None
    wind_gusts_ms: float | None
    pressure_hpa: float | None
    precipitation_mm: float | None


def _hour_value(times: list[Any], values: list[Any] | None, hour: datetime) -> Any:
    if not values:
        return None
    target = hour.strftime("%Y-%m-%dT%H:00")
    for index, stamp in enumerate(times):
        if isinstance(stamp, str) and stamp.startswith(target) and index < len(values):
            return values[index]
    return None


class OpenMeteoAdapter:
    def __init__(
        self,
        *,
        forecast_url: str,
        archive_url: str,
        timeout_s: float = 8.0,
        urlopen: Callable[..., Any] | None = None,
    ) -> None:
        self.forecast_url = forecast_url
        self.archive_url = archive_url
        self.timeout_s = timeout_s
        self._urlopen = urlopen or urllib.request.urlopen

    def fetch(
        self, *, latitude: float, longitude: float, hour: datetime, source_mode: str,
    ) -> WeatherSample:
        day = hour.date().isoformat()
        base = self.forecast_url if source_mode == "live" else self.archive_url
        query = urllib.parse.urlencode({
            "latitude": f"{latitude:.6f}",
            "longitude": f"{longitude:.6f}",
            "hourly": ",".join(HOURLY_VARS),
            "wind_speed_unit": "ms",
            "timezone": "UTC",
            "start_date": day,
            "end_date": day,
        })
        request = urllib.request.Request(f"{base}?{query}", method="GET")
        try:
            with self._urlopen(request, timeout=self.timeout_s) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            raise WeatherProviderError(f"Open-Meteo request failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise WeatherProviderError("Open-Meteo returned a non-object payload")
        hourly = payload.get("hourly")
        times = hourly.get("time") if isinstance(hourly, dict) else None
        if not isinstance(times, list) or not times:
            raise WeatherProviderError("Open-Meteo response missing hourly times")
        temperature = _hour_value(times, hourly.get("temperature_2m"), hour)
        if temperature is None:
            raise WeatherProviderError(f"Open-Meteo has no hourly sample for {hour.isoformat()}")
        code = _hour_value(times, hourly.get("weather_code"), hour)
        if isinstance(code, float) and code.is_integer():
            code = int(code)
        supplier_code = code if type(code) is int else None
        return WeatherSample(
            supplier_code=supplier_code,
            condition=normalize_condition(supplier_code),
            temperature_c=temperature,
            relative_humidity_pct=_hour_value(times, hourly.get("relative_humidity_2m"), hour),
            wind_speed_ms=_hour_value(times, hourly.get("wind_speed_10m"), hour),
            wind_direction_deg=_hour_value(times, hourly.get("wind_direction_10m"), hour),
            wind_gusts_ms=_hour_value(times, hourly.get("wind_gusts_10m"), hour),
            pressure_hpa=_hour_value(times, hourly.get("surface_pressure"), hour),
            precipitation_mm=_hour_value(times, hourly.get("precipitation"), hour),
        )
