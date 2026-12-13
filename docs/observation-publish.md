# Observation publishing CLI

Laptop / Hub-host tool that runs the existing Cross-EAR `analyze()` pipeline on a
**complete** Observations snapshot and optionally publishes an
**analysis-only** overlay to Map Objects for the map dataset selector.

Map Objects are temporary and expire at their configured TTL. `publish events` stores durable Events through the Observations Events API.

## Prerequisites

- Hub reachable over HTTPS with project `.env` (`DBMAP_LAN_IP`, `DBMAP_ADMIN_TOKEN`, CA).
- Observations service running (it starts with the default Compose project) for `publish map`.
- Ears (or SIM-EAR) must have already delivered Observation reports to Observations.

## Read-only analysis

```bash
uv run python scripts/observation_publish.py analyze
uv run python scripts/observation_publish.py analyze --detailed
uv run python scripts/hub_event_track.py brief
```

`analyze` is compact by default; `--detailed` retains the full diagnostic
report. Both commands use the same inclusive, timezone-required ISO datetime
format and filter report `event_time_utc` after fetching a complete Observations snapshot:

```bash
uv run python scripts/observation_publish.py analyze \
  --node-id EAR-001 --node-id EAR-002 \
  --since 2026-11-07T10:00:00+00:00 \
  --until 2026-11-07T12:00:00+00:00

uv run python scripts/hub_event_track.py brief \
  --node-id EAR-001 --observation-id 11111111-1111-4111-8111-111111111111 \
  --since 2026-11-07T10:00:00+00:00 \
  --until 2026-11-07T12:00:00+00:00
```

Time-filtered Event Track briefs require complete pagination. Filtering is
report-level: the selected window may contain partial observation lifecycles,
which can affect association and promotion. Output shows fetched/matched counts,
the retained event-time span, and reports excluded for missing or invalid event
times. Map analysis also refuses incomplete snapshots and summarizes lifecycle,
association, localization, site, and weather context without listing every
assembled observation or rejected association.

## Publish to the map

Publishes **one analysis-only** map object in namespace `map-demo`. Re-running
with the same `--dataset` atomically replaces the previous analysis layer.
Layers with another name, dataset, or namespace remain available.

```bash
./scripts/observation_publish.py publish map \
  --dataset live-site-a \
  --dataset-title "Live site A" \
  --ttl-seconds 3600
```

Publication stores the layer for the Map. On a Local installation with `SP_MAP_ENABLED=true`, the dataset selector can show that layer.

### Map semantics

| Marker | Coordinates |
| --- | --- |
| Observation | EAR **installation** lat/lon only (skipped if missing) |
| Event / Localization | Published `LocalizationResult` only |
| Ground-truth route | **Never** published by this tool |

Withheld or missing localizations do not get map coordinates. Confidence is
omitted unless a calibrated uncertainty model is present (today: never).

`allow_long_range_sim_ears` defaults to **false**. Use
`--allow-long-range-sim-ears` only for sparse SIM-EAR baselines.

## Safety notes

- Uses the Observations, Events, Map Objects, and device **HTTPS APIs** only. It does not open a database file.
- Incomplete snapshots block both `analyze` and `publish`.
- Dataset replacement is scoped by namespace, dataset, and layer; the tool never issues a
  namespace-wide clear.
- Observation retrieval stays on the observation source and Map Objects publication goes to the selected destination.


## Publish events

Publishes open candidates and promoted Events. The persistent Event id is assigned by the destination. Repeating the same analysis does not create another Event.

```bash
./scripts/observation_publish.py publish events --last 15m
./scripts/observation_publish.py publish events --last 2h
./scripts/observation_publish.py publish events \
  --since 2026-12-11T13:00:00Z \
  --until 2026-12-11T22:30:00Z
```

`--last` is resolved once, at the start of that execution, to absolute UTC bounds. It cannot be combined with `--since` or `--until`.

The scripted Helicopter East-West commands, including the UTC window that matches logical `event_time_utc` rather than the compressed wall clock, are in [Ear simulator](./simulator.md#scripted-verification-on-local).

## Targets

The default source is Local and uses the normal Hub configuration. Pass
`--target regional` before the command to select the Regional installation.
The address and `DBMAP_ADMIN_TOKEN` or `DBMAP_VIEWER_TOKEN` come from that
installation file. `--regional-url` overrides the address. `--regional-ca`
overrides the CA.

`publish map` and `publish events` both accept `--publish-target local` or
`--publish-target regional`. When it is omitted, the destination is the
analysis source.

```bash
./scripts/observation_publish.py --target local publish events \
  --publish-target regional --last 15m

./scripts/observation_publish.py --target local publish map \
  --publish-target regional --dataset live-site-a
```

The source connection fetches Observations, devices, and `GET /api/v1/hub/status`. The destination connection receives the Map Object replacement or the Events reads and writes. Each connection uses HTTPS and the installation CA (`--ca`, default `shared/trust/ca.crt`). Analysis uses `DBMAP_VIEWER_TOKEN`. Publication uses `DBMAP_ADMIN_TOKEN`. Both names are read from the selected installation file. `--regional-url` overrides only the Regional address.

`provenance.source_hub_id` on each published Event is the source installation id from that status response. Matching considers only stored Events with that same source installation, so one Local installation cannot update another's Event when a device id, Observation id, or analysis reference coincides. The Event UUID is created by the destination and is kept across membership growth and promotion. `device_id` remains the source installation's existing device id.

The Regional installation does not run Observations. `--publish-target regional` can write only when that installation already serves the Events or Map Objects route and accepts the Regional token.

## Publication limitations

Sequential manual publication is the supported execution model. The script reads matching Events and then sends POST or PUT. That sequence does not lock the destination, so two overlapping executions can both create an Event for the same analysis. There is no general reconciliation or processing engine.

A partial member overlap, a match against more than one Event, or an analysis reference that points at a different Event is a conflict. The script reports it and does not merge or create a duplicate for that result. A shorter window does not remove members or demote an Event. A later candidate result does not rewrite an Event that is already promoted.

An Event list snapshot fixes which stored rows are included. A later revision of an included Event stays visible, and an Event created after the snapshot starts is excluded.

## Weather references

Same-installation publication resolves one representative point per Event and asks the destination `GET /api/v1/weather?ensure=true` for each UTC hour the Event interval covers. The point is the published estimate when localization is published, otherwise the mean of contributing installation coordinates, otherwise `DBMAP_WEATHER_REGION_LATITUDE` and `DBMAP_WEATHER_REGION_LONGITUDE`. The destination stores the shared weather record and the Event reference. A later publication keeps an existing reference for that hour. A fetch failure still publishes the Event, with no reference for the hours that failed. A different `--publish-target` omits weather record ids. `GET /api/v1/weather?record_id=` reads one stored record and does not contact the supplier. Event Details uses that form. It does not send `ensure=true`.

Event intervals keep the sub-second precision of the member report times. `--since` and `--until` compare `event_time_utc` and are inclusive. A whole-second `--until` is that second with zero microseconds, so a report later in the same second is outside the bound. The comparison uses `event_time_utc`, not the time the report was received.

The Event analysis document keeps the association score unchanged and adds an Event-level summary of assessments the member Observations already reported, plus member intervals, report counts, lifecycle completeness, sequence gaps, association settings, and the localization diagnostics that belong to that Event. It does not copy raw Observation reports. Assessment is not an association input. A later publication of the same members can add this summary without changing the Event id, membership, or existing weather references. Repeating that same analysis is unchanged.

## Map presentation

`publish map` publishes a temporary analysis layer on its own. It does not require a stored Event, and it does not create or modify Events. When a marker already corresponds to a stored Event, the layer records that Event id and a short summary of its stored weather. Without that match, the layer omits the persistent Event id and the Map does not offer Event details for the marker. The analysis reference (`event-` or `cand-`) stays the transient id. The Map uses it only as the overlay identity.

The estimated position is a distinct marker. A dashed circle uses a larger geographic radius for weak localization and a smaller one for useful localization. Those radii are qualitative. They are not calibrated uncertainty, a confidence radius, or a detection range, and geometric sensitivity is not drawn as that radius. Dotted lines connect every Event member to the estimate. A localization contributor uses a stronger purple line. A member that did not contribute uses an orange line. Each device is drawn once. Events that share a device keep a separate line to each estimate. Other devices remain on the device layer.

The Map shows devices and the published analysis layer. Devices View fits device locations. An analysis layer fits each positioned Event, its quality ring, and the installation positions of that Event’s members. Show on Map uses the same content for the selected Event. Unrelated device locations do not expand that fit. The fit leaves about 15 percent of the view clear on each side. Event details can open an active layer with Show on Map when the Map is enabled. The action matches the persistent Event id and does not store a Map Object id on the Event. The Map does not keep a permanent Events layer and does not filter the view by time. Automatic refresh keeps the current viewport.

## Map Objects HTTP API

All routes below are under `/api/v1/map-objects` and owned by Observations.

| Method and suffix | Behavior |
|---|---|
| GET collection | Returns `{objects, count}` in newest creation order. Optional `namespace` filters the list. Use `include_content=false` for metadata discovery. |
| POST collection | Creates an object from `namespace`, JSON `content`, and optional `ttl_seconds`. |
| PUT collection | Takes the same request as creation. Requires nonblank `content.dataset` and `content.layer`. Atomically replaces matching objects in that namespace. Returns `{created, deleted_prior_ids}`. |
| GET /{object_id} | Returns a single unexpired object or HTTP 404. |
| PUT /{object_id} | Updates content, expiry, or both. Omitting TTL preserves the expiry. A supplied TTL starts from the update time. |
| DELETE /{object_id} | Removes a single object and returns `{deleted}`. |
| DELETE collection | Clears all objects, optionally limited by `namespace`, and returns `{deleted}`. |

The viewer can read. The administrator can read, write, and delete. Layer
replacement requires write and delete authorization. The namespace is a
grouping key. Object responses include ID, namespace, content, payload size,
creation and expiry timestamps, creator, remaining TTL, and discovery
metadata. Expired objects are purged on access. The default TTL is 3,600
seconds and the configured maximum defaults to 7,200 seconds. Excess payload
size returns HTTP 413, exhausted capacity returns HTTP 409, and invalid input
returns HTTP 422.

The table is `map_objects` in the existing Observations database. Existing
temporary objects are not copied into it. Configuration uses
`DBMAP_MAP_OBJECT_DEFAULT_TTL_S`, `DBMAP_MAP_OBJECT_MAX_TTL_S`,
`DBMAP_MAP_OBJECT_MAX_PAYLOAD_BYTES`, and `DBMAP_MAP_OBJECT_MAX_OBJECTS`.

## Viewing publications

On a Local installation with SP Map enabled, open Map from the signed-in Web
window. Devices opens by default. Choose a published dataset from the view
selector and use its layer checkboxes to control which layers are visible.
Zoom Fit frames the visible data on demand. The 60-second Auto refresh can be
paused independently of the Refresh button.

The marker badge reads `E: 1, O: 3 (37)`. A device popup shows that summary
once, with the 15-minute window, and does not repeat the badge. Devices that
share a position keep one pin; the badge totals those devices, and each
device keeps its own summary. An em dash indicates unavailable statistics.
`E` is the number of distinct persisted Events that include that device,
counted once per device from membership and not from localization
contribution. The Map reads `GET /api/v1/events` once per refresh with
`interval_from` and `interval_until` set to that same 15-minute window, so
an Event counts when its activity interval overlaps the window. Publication
and update timestamps are not used, and Map Object datasets and their TTL
are not used. An Event with no interval endpoint is omitted by that filter.
`O` keeps the Observation and report counts above. An em dash in either
place means that list was unavailable; a zero is a completed count. The
legend states the same abbreviations. Published acoustic levels are omitted
from map popups.

Regional Web uses the same client with its own device inventory. The Regional
installation does not run Observations, so it does not show Observation
counts or publication views.

The Web service accepts an optional `DBMAP_MAP_TILE_PROVIDER` JSON setting
for the basemap. Set it in the installation environment and recreate only
that installation's Web service to load a different provider without
rebuilding an image. Use the provider's required attribution and an
authorized tile URL. Example for a deployment serving its own licensed
raster tiles over the same origin:

```dotenv
DBMAP_MAP_TILE_PROVIDER='{"url":"/tiles/{z}/{x}/{y}.png","attribution":"Your required attribution","maxZoom":19}'
```

With the setting unset, the map uses the canonical OpenStreetMap raster
endpoint and its attribution. See the [OSM tile usage policy](https://operations.osmfoundation.org/policies/tiles/).
