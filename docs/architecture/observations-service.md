# Observations service

**Status.** Local report ownership has been cut over to Observations. This document records the current Local boundary and the independent Regional configuration; it does not activate Regional Observations.

**Decisions.** [ADR 0001](../adr/0001-sensor-platform-architecture.md) and [ADR 0004](../adr/0004-sensor-platform-server-architecture.md).

## Current boundary

The Local Observations process is an independent service. It has its own database, `SecurityHost`, usage collector, and API. Its database file is `/data/observations.db` on the `observations-data` volume. When `DBMAP_OBSERVATIONS_MQTT_ENABLED=true`, it also subscribes to Local EAR Observation reports and owns report admission, storage, and reads. Map Objects are available at `/api/v1/map-objects`. Persistent Events are available at `/api/v1/events` in the same database. Its Security API is `/api/v1/security/observations`.

Hub owns device identity, installation metadata, lifecycle, device health/keepalive MQTT, and device APIs. The Local `/api/v1/observations` list/count routes go directly to Observations through Nginx.

Device details identify the configured admission owner with
`observation_statistics.server_measured_source`. In Hub-owned mode, the Hub
detail response exposes its own retained counts as `server_measured` and the
browser does not request Observations for admission. After the Local cutover,
the source is `observations`; the browser requests the admission endpoint
directly. If that request is unavailable, the UI reports it as unavailable and
does not substitute Hub history.

Regional does not run Observations.

## Local implementation — independent MQTT consumers

Hub does not forward observation reports to Observations.

In a Local deployment, Hub and Observations are independent MQTT clients of the same broker.

| Owner | Responsibility |
| --- | --- |
| Local Hub | Device identity and registry, installation metadata, ping, heartbeat, health, availability, configuration, desired state, and device-management MQTT. |
| Local Observations | Its own MQTT connection and observation-topic subscriptions, direct reception, validation, deduplication, authoritative observation storage and retention, later Candidate, Event, and Track processing, and its own SecurityHost, usage collector, and MQTT security instrumentation. |

A Hub outage must not stop Observations from receiving and storing reports while the broker and the other required infrastructure stay available. An Observations outage must not stop Hub device management.

Hub stays the only owner of the device registry and installation metadata. Observations does not copy that registry. How a report is validated while Hub is unavailable is an O3 design. That design must not call Hub synchronously for every report.

The ownership cutover is implemented: Hub and Observations do not ingest,
store, and process the same report traffic in parallel when the Local ownership
flag is enabled.

## Two transport options

One Observations implementation supports both compositions. The transport is configuration.

| Capability | Local | Regional |
| --- | --- | --- |
| MQTT connection | Enabled | Disabled |
| Direct device observation reception | Enabled | Disabled |
| Policy-controlled inter-service data exchange | Supported | Supported |
| Independent database | Yes | Yes |
| Independent SecurityHost | Yes | Yes |
| Common implementation | Yes | Yes |

Regional does not require an MQTT broker, an MQTT connection, or MQTT runtime code. It does not automatically receive every Local raw report. Exchange uses an explicit authorized contract, with selective sharing, provenance, an independent security domain, and cross-Local correlation. O1 does not add that exchange. O6 is the Regional activation, still without MQTT.

## Work sequence

| Step | Scope |
| --- | --- |
| O1 | SP Security integration and the permanent Observations foundation. Accepted in source. |
| O2 | Map architecture, reusable layers, and Devices as the default view, preserving the current appearance. |
| O3 | Local MQTT reception, observation storage ownership, validation, deduplication, and retention, including the ownership cutover. |
| O4 | Candidate, Event, and Track persistence and processing. |
| O5 | Remove the obsolete observation responsibilities and coupling left in Hub, and own shared Weather records in Observations. Completed and accepted in PR #158 (`fe8b67e`, merge `5764b33`). |
| O6 | Activate Regional Observations without MQTT. Not started. |

O5 is complete. It keeps Weather in this Observations service. `GET /api/v1/weather` snaps a point onto the configured equirectangular grid and stores reusable `sp-weather` records in `observations.db`. Event weather references are rows in this service, not fields inside the Event analysis document. O6 is not part of that change and is not started. O1 does not implement O2 or O3.

## SP improvement — optional MQTT in Security

`sp-security` 0.1.0, the package accepted by PR #148, requires `paho-mqtt`. A transport-independent service therefore installs an MQTT library it does not import. That conflicts with transport independence and with the Clean Consumer rule: the product must not carry a private copy of Security just to avoid MQTT.

The package should offer two ways to install the same core:

- The Security core, with no MQTT import and no MQTT dependency.
- The same core plus optional MQTT support and instrumentation.

An optional extra such as `sp-security[mqtt]` is one possible shape. It is not a required package layout. The core must be usable without importing MQTT modules.

| Consumer | MQTT support |
| --- | --- |
| Local Hub | Enabled |
| Local Observations | Enabled |
| Regional Hub | Disabled |
| Regional Observations | Disabled |

This is a separate SP change. It is a prerequisite that must be finished before O3, or approved explicitly as part of starting O3. O1 does not change the SP Security dependencies, MQTT modules, or instrumentation.

Generic transport, reception, identity, security, deduplication, persistence, retention, and provenance stay candidates for later SP reuse. dBmap observation schemas, acoustic algorithms, scoring, localization, Candidate promotion, Event correlation, and Track processing stay product functionality. No new SP package is created for this target.

## Database names for the planned clean deployment

Use service-based SQLite filenames consistently in Local and Regional
installations: `hub.db` for Hub, `observations.db` for Observations, and
`operations.db` for Operations. Existing installations retain
`bootstrap.db` until the clean deployment. Moving report ownership does
not require a Hub database rename.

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

For the Local cutover, configure a distinct
`DBMAP_OBSERVATIONS_MQTT_PASSWORD` and enable
`DBMAP_OBSERVATIONS_MQTT_ENABLED=true`. The Local Compose configuration
uses the same flag to suppress the legacy Hub report listener. Public list
and count routes go directly to Observations. For Devices details, the browser
reads device-reported counters from Hub and admission totals from
`GET /api/v1/observations/components/reports/{node_id}/admission` directly
through Nginx; Hub does not make that per-device request. Admission counters
remain independent of report retention. Clear and prune operate on the
Observations report store and do not clear admission counters.

## Admission statistics API

The existing protected component endpoint is exposed to Local Web through
Nginx:

```text
GET /api/v1/observations/components/reports/{node_id}/admission
```

It uses the existing `observations.read` OPA action, so both local admin and
viewer bearer tokens may read it. Its response includes nullable lifetime
`server_measured` totals and `aggregations[].buckets[].server_measured` counts.
The hourly and daily windows are 48 and 30 UTC buckets. A null totals group
means no admissions have been recorded; an unavailable service is an HTTP
error and is presented as unavailable, never as zero or as historical Hub
measurements.

For Devices details, the browser makes this request independently from the
Hub device-detail request. Hub supplies only device-reported counters in its
active `observation_statistics` response, and `server_measured_source` is
`observations`. The retired Hub-to-Observations per-device composition is not
used. Hub no longer ingests observation MQTT. Fresh Hub metadata does not
create the report table or the retired weather table. Physical leftovers stay
on disk until O6.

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
Open-Meteo.com, CC BY 4.0.
