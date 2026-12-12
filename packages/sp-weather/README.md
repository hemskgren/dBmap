# SP Weather

Generic weather retrieval, geographic sharing, and persistence for a sensor
application. The package does not interpret weather for acoustics, industry,
or transport. The consumer chooses a representative point and asks for weather
at that point.

## Geographic grid

Sharing uses an equirectangular grid on a sphere of radius 6371 km. One degree
of latitude is about 111.195 km. The default cell is 10 km. The smallest
supported cell is 5 km, configured in kilometres.

East-west cell width is  the configured length at the cell centre. Toward the
poles the longitude step in degrees grows. Compared with WGS84, the spherical
radius is off by about half a percent, roughly 50 m on a 10 km cell. That is
the projection approximation. It is not the weather supplier's accuracy.

The cell id begins with the cell size in metres (`10000` for 10 km). Changing
the configured size cannot reuse a record stored under another size. The rest
of the id is the latitude and longitude index. It does not include a Hub,
device, or Event id.

Records are reused for the same supplier, cell, and hourly validity interval.
The 15-minute freshness window decides whether to retrieve again. A new
retrieval inserts a row. It does not rewrite the previous row.

Supplier ids are stable and are not reassigned to another provider.

## Provider

The first adapter is Open-Meteo. Stored values keep the original WMO
`weather_code` and a normalized condition when that code is one of the
documented codes. An unknown code is stored without a normalized condition.
Data from Open-Meteo is CC BY 4.0 and the attribution travels with the supplier
row.
