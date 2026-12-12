"""Map a supplier weather code onto a small condition set.

Unknown codes stay unmapped. The original code is stored separately.
"""

from __future__ import annotations

_CONDITIONS = {
    0: "clear",
    1: "clear",
    2: "cloudy",
    3: "cloudy",
    45: "fog",
    48: "fog",
    51: "drizzle",
    53: "drizzle",
    55: "drizzle",
    56: "drizzle",
    57: "drizzle",
    61: "rain",
    63: "rain",
    65: "rain",
    66: "rain",
    67: "rain",
    71: "snow",
    73: "snow",
    75: "snow",
    77: "snow",
    80: "rain",
    81: "rain",
    82: "rain",
    85: "snow",
    86: "snow",
    95: "thunderstorm",
    96: "thunderstorm",
    97: "thunderstorm",
    99: "thunderstorm",
}


def normalize_condition(code: object) -> str | None:
    if isinstance(code, bool) or code is None:
        return None
    if isinstance(code, float) and code.is_integer():
        code = int(code)
    if type(code) is not int:
        return None
    return _CONDITIONS.get(code)
