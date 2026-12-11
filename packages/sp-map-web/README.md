# SP Map Web

The browser module in `src/map.js` is the reusable Sensor Platform map.
Local and Regional serve the same stamped file. The host owns
authentication, navigation, and device retrieval. SP Map does not call a
Hub, keep a device registry, or interpret product measurements.

Publish the stamped `map.js` together with `vendor/leaflet/`. The Leaflet
files are the existing 1.9.4 distribution, unchanged, including `LICENSE`.
`UPSTREAM.txt` records that provenance. Do not upgrade Leaflet here.

## Revisions

`SP_MAP_WEB_REVISION` is the SHA-256 of `map.js` with both revision
declarations emptied. `SP_MAP_VENDOR_REVISION` is the SHA-256 of every file
under `vendor/leaflet/`, ordered by relative path. Identical inputs produce
identical revisions. Changing the module does not change the vendor
revision, and changing a vendor file does not change the module revision.

`stamp.py` writes both values into the served copy. The empty declarations
in `src/map.js` are the source form. A module revision alone does not prove
the Leaflet files are unchanged.

## Host contract

```js
createMapView({
  root,
  loadDevices,       // () => Promise<DeviceRecord[]>
  decorate,          // optional, one call per marker
  layers,            // optional [{ id, load }]
  views,             // optional [{ id, title, layerIds }]
  confirmEnabled,    // optional () => Promise<boolean>
  onDisabled,        // optional, after a later check fails
  tileUrl,           // optional; omit for OpenStreetMap, null to skip tiles
  refreshIntervalMs, // optional; default 60000
})
```

`loadDevices` returns the rendering records the host already fetched.
Required fields are `device_id`, `latitude`, `longitude`, `status`, and
`lifecycle_state`. `device_id` is an opaque string. SP Map does not parse
numbers, prefixes, or allocation ranges. Positions must be finite WGS84
values. `0` is valid. A missing, partial, or out-of-range position is
omitted. A lifecycle other than `active` is omitted; a missing lifecycle is
shown. `status === "online"` is online. Every other status is offline.

Devices that share six-decimal coordinates use one marker. The dark number
on that marker is the device count. SP Map does not count observations.

`decorate` is called once per marker, including a marker for one device:

```js
decorate({ devices, latitude, longitude, deviceCount, online })
// => { badge: "3 (37)", details: { "pump-a": "north riser" } }
```

`devices` contains every member at that position, so the host can aggregate
its own badge. The device count and the consumer badge occupy different
sides of the marker. `badge` and `details` are escaped text. The optional
`color` accepts a six-digit hex color and `glyph` accepts `dot`, `arc`,
`panel`, `plus`, or `unknown`. Omitted or invalid styling uses the neutral
pin and dot. This replaces a
per-device `decorate(device)` callback because a grouped marker has no
single device.

`layers[].load()` returns geographic objects `{ id, kind, label, ... }`.
`kind` is `marker`, `circle`, or `polyline`. Popup labels render as plain
text. A view lists extra layer ids to show with Devices. Devices stays visible
in every view and is the default. The host chooses the view data. SP Map does
not store layers.

Automatic refresh starts checked, at 60 seconds. Manual Refresh works while
it is off. Refresh keeps the center, zoom, selected view, and an open
popup whose marker is still present. It does not fit again. Fit is the
button. The timer is cleared when the map window closes.

## Served paths

Both Web images stamp this module to `sp-map.js` and copy
`vendor/leaflet/` to `map/vendor/leaflet/`. The existing dBmap map page
keeps those relative Leaflet URLs. It remains the product map until a
later integration stage and is not a second copy of the library.

`SP_MAP_ENABLED=true` is the only enabled value. Unset, `false`, and any
other value keep the Map button hidden and make `/map/` show a static
notice without starting Leaflet, tiles, timers, or device retrieval.
A map window served by this build re-reads that flag on refresh and stops
when it is no longer enabled. A window opened from an older build keeps
its own script until that window is closed.

### Basemap providers

Set `tileProvider` to an object containing a templated `url` with `{z}`,
`{x}`, and `{y}`, plain-text `attribution`, optional HTTPS
`attributionUrl`, and optional integer `maxZoom` (defaults to 19).
SP Map uses the canonical OpenStreetMap raster URL by default. Keep the
provider attribution visible and honor its usage and browser caching policies.
Host refreshes reuse the existing Leaflet basemap. Tile failures appear in
the map status while data overlays remain usable. Use a controlled tile
server or `tileUrl: null` for automated browser tests.
