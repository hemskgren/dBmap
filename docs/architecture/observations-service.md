# Observations service

**Status.** Local Observations owns EAR report intake, report storage, admission statistics, Map Objects, persistent Events, and shared Weather records. The Regional installation does not run Observations.

**Decisions.** [ADR 0001](../adr/0001-sensor-platform-architecture.md) and [ADR 0004](../adr/0004-sensor-platform-server-architecture.md).

## Current boundary

The Local Observations process is an independent service. It has its own database, `SecurityHost`, usage collector, and API. Its database file is `/data/observations.db` on the `observations-data` volume. When `DBMAP_OBSERVATIONS_MQTT_ENABLED=true`, it subscribes to Local EAR Observation reports and owns report admission, storage, and reads. Map Objects are available at `/api/v1/map-objects`. Persistent Events are available at `/api/v1/events` in the same database. Its Security API is `/api/v1/security/observations`.

Hub owns device identity, installation metadata, lifecycle, device health/keepalive MQTT, and device APIs. The Local `/api/v1/observations` list and count routes go directly to Observations through Nginx. Hub does not subscribe to observation reports.

Device details set `observation_statistics.server_measured_source` to `observations` and return device-reported counters only. The browser reads admission from Observations. If that request is unavailable, the UI reports it as unavailable and does not substitute values stored in an older Hub database.

The Regional installation does not run Observations.

## Local implementation — independent MQTT consumers

Hub does not forward observation reports to Observations.

In a Local deployment, Hub and Observations are independent MQTT clients of the same broker.

| Owner | Responsibility |
| --- | --- |
| Local Hub | Device identity and registry, installation metadata, ping, heartbeat, health, availability, configuration, desired state, and device-management MQTT. |
| Local Observations | Its own MQTT connection and observation-topic subscriptions, direct reception, validation, deduplication, authoritative observation storage and retention, admission statistics, Map Objects, persistent Events, shared Weather records, and its own SecurityHost, usage collector, and MQTT security instrumentation. |

A Hub outage must not stop Observations from receiving and storing reports while the broker and the other required infrastructure stay available. An Observations outage must not stop Hub device management.

Hub stays the only owner of the device registry and installation metadata. Observations does not copy that registry. It does not call Hub while validating a report. It matches the normalized payload device ID to the delivered topic. Hub reconciles broker permissions against persisted lifecycle when Hub is running. While Hub is unavailable, the broker continues to enforce the permissions it already has.

Local Hub and Observations do not ingest, store, and process the same report traffic in parallel when observation MQTT intake is enabled on Observations.

## Deployment configurations

The same Observations service can run with device MQTT intake enabled or disabled. The Local deployment enables it. The Regional installation does not run the service.

| Capability | Local deployment | Regional deployment |
| --- | --- | --- |
| Observations process | Running | Not running |
| MQTT connection | Enabled | None |
| Direct device observation reception | Enabled | No |
| Independent database | Yes | No Observations database |
| Independent SecurityHost | Yes | No Observations SecurityHost |

A Regional Hub does not need an MQTT broker in order to receive device observation reports, because that installation does not run Observations. Local reports are not copied to Regional automatically. There is no cross-installation correlation service.

## Persistent Events

Observations stores Events in `observations.db` and serves them at `/api/v1/events`. An Event state is `candidate` or `promoted`. A promoted Event cannot return to `candidate`.

Events are created and updated by manual analysis and publication. `scripts/observation_publish.py publish events` reads a complete observation snapshot, runs the existing analysis, and writes the result through the Events API. Receiving a report does not create or update an Event. There is no automatic pipeline from stored Observations to Events.

Publication may store weather references for the Event. Each reference is a row in this service that points at a shared Weather record. The weather measurement is not a field inside the Event analysis document.

A report may carry `identity.track_id`. Observations stores that value with the report. It does not mint a track, store a Track entity, or process Tracks. There is no Track API.

## Database files

Hub uses `/data/bootstrap.db`. Observations uses `/data/observations.db` on the `observations-data` volume. Operations uses `/data/operations.db` on its own volume. Moving report ownership does not rename the Hub database.

A newly created Hub database does not include the observations report table, the retired weather table `regional_environmental_contexts`, or the retired admission columns `received`, `accepted`, `rejected`, `duplicates`, `hub_updated_at`, and `has_hub`. An existing Hub database may still contain those tables and columns. Hub does not drop them and does not read them as admission statistics. When Hub writes device-reported counters into an older table, it fills obsolete NOT NULL columns so the write can succeed. Those filled values are not admission measurements.

## Local report intake

Hub controls registration and lifecycle. Its broker account provisions a
read-only Observations credential with subscription and delivery permission
for `esp-ear/local/+/observation`. A device credential grants publication
only to its own literal topic when it is an active Ear. Deactivation
removes its ACL and disables the broker client, closing existing sessions.
Hub startup reconciles the broker permissions against persisted lifecycle.

Observations receives traffic through the existing broker over authenticated
TLS and matches the normalized payload device ID to the delivered topic.
Reports delivered before deactivation were admitted by the broker at the
time of publication. Device administration requires a working Hub; the
existing broker permissions continue to govern publication while Hub is
unavailable.

Local report ownership uses a distinct `DBMAP_OBSERVATIONS_MQTT_PASSWORD`
and `DBMAP_OBSERVATIONS_MQTT_ENABLED=true`. The Local Compose configuration
uses that flag to keep the Hub observation-report subscription disabled.
Public list and count routes go directly to Observations. For Devices
details, the browser reads device-reported counters from Hub and admission
totals from `GET /api/v1/observations/components/reports/{node_id}/admission`
directly through Nginx. Hub does not make that per-device request. Admission
counters remain independent of report retention. Clear and prune operate on
the Observations report store and do not clear admission counters.

## Admission statistics API

The protected component endpoint is exposed to Local Web through Nginx:

```text
GET /api/v1/observations/components/reports/{node_id}/admission
```

It uses the `observations.read` OPA action, so both local admin and
viewer bearer tokens may read it. Its response includes nullable lifetime
`server_measured` totals and `aggregations[].buckets[].server_measured` counts.
The hourly and daily windows are 48 and 30 UTC buckets. A null totals group
means no admissions have been recorded. An unavailable service is an HTTP
error and is presented as unavailable, never as zero or as values retained
in an older Hub database.

For Devices details, the browser makes this request independently from the
Hub device-detail request. Hub supplies only device-reported counters in its
active `observation_statistics` response, and `server_measured_source` is
`observations`. Hub does not compose per-device admission from Observations,
and Hub does not ingest observation MQTT. Compatibility with an older Hub
database file is described under Database files.

## Weather

Observations serves `GET /api/v1/weather`. The grid is equirectangular on a
sphere of radius 6371 km, about 111.195 km per degree of latitude. The default
cell is 10 km and the minimum is 5 km. East-west width is that length at the
cell centre, so longitude spacing widens toward the poles. Near 60°N a 10 km
cell covers about twice as many degrees of longitude as the same cell at the
equator. The cell id is `{size_metres}:{lat_index}:{lon_index}`, so a
configuration change cannot reuse records written for another size. Against
WGS84 the projection is about 0.5 percent, roughly 50 m on a 10 km cell. That
is the projection approximation, not supplier accuracy. Stored coordinates are
the cell centre sent to Open-Meteo. A new fetch inserts a row. Fifteen-minute
freshness is separate from the hourly validity interval. Suppliers are stable
identities and are not reassigned. Attribution is Weather data by
Open-Meteo.com, CC BY 4.0. Event weather references point at these shared
records, as described under Persistent Events.
