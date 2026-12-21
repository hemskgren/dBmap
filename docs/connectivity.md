# Connectivity map

Current LOCAL_MEDIUM path from a laptop, an Output board, and an Ear client into the Compose stack. An arrow runs from the client that opens the connection to the server that accepts it. The port is the server's listening port.

The browser page and the Hub API are different containers. Nginx is the only HTTPS listener on the LAN. It forwards pages to `web`, Hub API routes to `hub`, and Observations API routes to `observations`. Hub SQLite is a file inside `hub` (`/data/bootstrap.db` on the `bootstrap-data` volume). There is no database port.

OPA is consulted on every protected API call, including opening one device. Operations uses Hub-owned diagnostic endpoints for Hub database details and supplementary service diagnostics; it does not mount or open Hub SQLite. Output boards and the Ear simulator publish MQTT to Mosquitto. Hub writes device health/keepalive state from its subscription; Observations independently receives Observation reports and writes its own SQLite database. MQTT ingestion does not pass through Nginx or OPA.

Message fields are in the [protocol reference](./protocol.md). Authorization actions are in [authorization](./authorization.md). The Hub HTTPS routes are in [hub-api.openapi.yaml](./hub-api.openapi.yaml).

## Listeners

| Process | Who can connect | Protocol | Port | Notes |
| --- | --- | --- | --- | --- |
| `nginx` | Laptop, Output, Ear simulator, CLI | HTTPS, TLS 1.2 and 1.3 | `${DBMAP_LAN_IP}:${DBMAP_HTTPS_PORT:-8443}` | Only published HTTPS port. Verifies each upstream certificate. |
| `web` | `nginx` on the Compose network | HTTPS | `443` | Static files. No API, database, or MQTT client. |
| `hub` | `nginx` on the Compose network | HTTPS | `8443` | API, SQLite, MQTT subscriber, command publisher, broker-user admin. |
| `opa` | `hub`, `observations`, and optional `operations` on `opa-private` | HTTPS | `8181` | No host port. Decision URL `POST /v1/data/dbmap/authz/allow`. |
| `mosquitto` | Devices, simulator, `hub`, `observations`, and the LAN | MQTT 3.1.1 over TLS | `${DBMAP_LAN_IP}:8883` | Username and password. Server certificate only; clients do not present a certificate. |
| `firmware-builder` | `nginx` on `firmware-private` | HTTPS | `8443` | Optional `firmware-build` profile. No host port. |
| `observations` | `nginx` and `mosquitto` on the Compose network | HTTPS, MQTT/TLS | `8443`, `8883` | Default Compose service. No host port. Serves Observation and Map Objects APIs, subscribes to Local report traffic when enabled, and owns its SQLite. |
| `operations` | `nginx` on the Compose network; OPA on `opa-private` | HTTPS | `8443` | Optional `operations` profile. No host port. Own SQLite. |
| SQLite | The `hub` process | File | none | `sqlite:////data/bootstrap.db` |
| Observations SQLite | The `observations` process | File | none | `sqlite:////data/observations.db` on `observations-data` |
| Operations SQLite | The `operations` process | File | none | `sqlite:////data/operations.db` on `operations-data` |
| Board USB serial | The laptop browser | Web Serial | 115200 baud | Identity, flash, and NVS provisioning. The Hub is not on this path. |
| NTP server | The Output board | SNTP, UDP | `123` | `NTP_SERVER` (platform builder env), default `se.pool.ntp.org` if unset. Set at firmware build time into `CONFIG_DBMAP_NTP_SERVER`. |

`opa-private` and `firmware-private` are internal Compose networks. OPA shares a network with `hub` and the `observations` service. The firmware builder shares `firmware-private` with Nginx and with `hub`, which uses it only for the builder health check. The observations service does not join `firmware-private` and does not mount Hub SQLite.

## Laptop opens one device

An administrator opens the UI, then one device. The viewer path is the same shape with `GET /api/v1/devices/` and the `devices.list_summary` action, plus `GET /api/v1/devices/{device_id}` for detailed status. Viewers can read device inventory and detail. Device mutations require separate authorization.

```mermaid
flowchart LR
  browser["Laptop browser"]
  nginx["nginx<br/>HTTPS :8443"]
  web["web<br/>HTTPS :443<br/>static files"]
  hub["hub<br/>HTTPS :8443"]
  opa["opa<br/>HTTPS :8181"]
  db[("SQLite file<br/>same container")]

  browser -->|"GET / and assets"| nginx
  nginx -->|"HTTPS"| web
  browser -->|"GET /api/v1/devices/id<br/>Bearer token"| nginx
  nginx -->|"HTTPS, SNI hub"| hub
  hub -->|"POST authz/allow<br/>action nodes.read_detail"| opa
  hub -->|"SQL in process"| db
```

| Step | Client | Server | What crosses |
| --- | --- | --- | --- |
| 1 | Browser | `nginx:8443` | `GET /` and static assets. |
| 2 | `nginx` | `web:443` | The same page request. The UI holds the bearer token in memory and calls the API itself. |
| 3 | Browser | `nginx:8443` | `GET /api/v1/devices/{device_id}` with `Authorization: Bearer`. |
| 4 | `nginx` | `hub:8443` | The same API request. |
| 5 | `hub` | local token check | Compares the bearer token with the admin or viewer secret. This step does not call OPA. |
| 6 | `hub` | `opa:8181` | `POST /v1/data/dbmap/authz/allow`. Missing or non-boolean decisions fail the request with HTTP 503. |
| 7 | `hub` | SQLite file | Reads the node, reported state, installation, and ownership. Online means a keepalive arrived within `DBMAP_DEVICE_ONLINE_WINDOW_S` (default 90 seconds). |

Operations service Details uses protected Hub-owned endpoints where required, with existing bearer-token and OPA authorization:

| Hub diagnostic | After the OPA decision |
| --- | --- |
| Hub API | Returns listener text. No further connection. |
| Database | In-process SQLite version, file size, and row counts. |
| Policy engine | Additional `GET https://opa:8181/health?plugins=true`. |
| MQTT broker | Returns `$SYS` metrics already collected on the Hub's existing MQTT session. No new connection. |
| Gateway, Web, and Firmware Builder | Not Hub status. Operations probes the gateway as `https://nginx:${DBMAP_HTTPS_PORT}` with TLS name `nginx`, and probes Web on its own service. Firmware Builder health is not a Hub component. |

Operations reads bounded container runtime metadata, on-demand container log tails, and the host-mounted Mosquitto log. Hub has neither a Docker socket nor a Mosquitto log mount. The Operations Web **Failed connections (last 3h)** control under MQTT uses `GET /api/v1/operations/services/mosquitto/connection-failures`, authorized by `operations.logs.read`. It retains the existing three-hour filter and response, including auth, TLS/CA, and protocol/socket failures while omitting clean disconnects. Attempts dropped by host fail2ban never reach Mosquitto and do not appear there.

CLI tools on the laptop (`curl`, `scripts/hub_summary.py`, `scripts/hub_admin.py`, `scripts/hub_event_track.py`) are the same HTTPS client as the browser: they call Nginx and stop there. They do not open MQTT.

## USB stays on the laptop

Registration, ESP Web Tools flashing, NVS provisioning, and ESPConnect use the browser's Web Serial port at 115200 baud. The cable runs from the laptop to the board. Nginx only serves the static flasher and ESPConnect files. The bearer token is not sent down the serial port. Wi-Fi settings and the one-time bootstrap token go to the board's NVS; MQTT credentials are not part of that USB write.

## Output and Ear call home

ESP-Output is the physical client. The Ear client that runs in this repository is `simulator/ear` on the laptop. A later Ear image would use the same two hops through `firmware/components/node_common`: one HTTPS provision, then MQTT. Topic roots differ: `esp-output/local/<node-id>/` and `esp-ear/local/<node-id>/`.

```mermaid
flowchart LR
  device["Output board<br/>or Ear simulator"]
  ntp["NTP server<br/>UDP :123"]
  nginx["nginx<br/>HTTPS :8443"]
  hub["hub"]
  db[("SQLite file")]
  mqtt["mosquitto<br/>MQTT/TLS :8883"]

  device -->|"SNTP"| ntp
  device -->|"POST /api/v1/provision<br/>once"| nginx
  nginx -->|"HTTPS"| hub
  hub -->|"SQL"| db
  hub -->|"MQTT 5 dynsec<br/>user admin"| mqtt
  device -->|"MQTT 3.1.1<br/>per-node user"| mqtt
  hub -->|"MQTT 3.1.1<br/>user hub-bootstrap"| mqtt
```

Provisioning happens once, after Wi-Fi, and again only if a replacement bootstrap token is issued. The diagram shows the container ports. Each installation publishes its own host ports. Local-01 publishes HTTPS `8443` and MQTT `8883`. Local-02 publishes HTTPS `8444` and MQTT `8884`. Both bind those ports on `192.0.2.10`. The configured Local and External profiles, the LAN TLS checks, and the unverified router path are in [Deployment](./deployment.md#firmware-connectivity-profiles).

| Step | Client | Server | What crosses |
| --- | --- | --- | --- |
| Clock | Output | NTP, UDP 123 | SNTP. Independent of the Hub. Command expiry logs use this clock. |
| Provision | Device or simulator | `nginx:8443` → `hub:8443` | `POST /api/v1/provision` with the one-time bootstrap token. OPA is not called. |
| Credential | `hub` | `mosquitto:8883` | Short-lived MQTT 5 session as `admin`, publishing `$CONTROL/dynamic-security/v1`, to create that node's username and topic ACL. The same admin session runs at Hub startup. |
| Store | `hub` | SQLite file | Consumes the bootstrap token and stores the MQTT username. The password is returned once and is not kept in SQLite. |
| Session | Device or simulator | `mosquitto:8883` | MQTT 3.1.1, TLS, keepalive 30 seconds, username = lowercase node id. |

Steady messages after that session is up:

| Publisher | Topic suffix | QoS | Subscriber | Where it is stored |
| --- | --- | --- | --- | --- |
| Output and Ear | `hello` | 1 | `hub` | `reported_state` |
| Output and Ear | `keepalive`, `health` | 0 | `hub` | `reported_state`. Keepalive refreshes online/offline. |
| Output | `status` | 1 published; Hub subscribes at 0 | `hub` | `reported_state` |
| Output | `ack` | 1 | none in the Hub | Broker delivers it only to a client that subscribed. The Hub listener does not. |
| Ear | `observation` | 1 | `observations` | `observations` SQLite report store, after validation. Retained messages and duplicate report identities are rejected. |
| `hub` | `command` | 1 | Output | Not stored as a command log. The board drives GPIO and publishes `ack` and `status`. |
| either side | `config` | — | ACL allows it | No sender implements it. |

`hub` also subscribes to Mosquitto `$SYS` counters on that same long-lived session (client id `hub-bootstrap`). Broker limits on this listener are a **16384-byte** MQTT packet cap (`max_packet_size` in `mqtt/mosquitto.conf`) and 100 connections. Keep the cap above Ear hello/health size: Reported State `audio.microphones[]` is roughly **1 KiB per live mic** plus envelope, so `mic_count=4` exceeds the old 4096-byte limit (broker resets the client; USB shows `Connection reset by peer` right after connect).

## Observation, write and read

The Observations service owns report ingestion and storage. The Hub remains
the owner of device identity and health/keepalive state.

```mermaid
flowchart LR
  ear["Ear simulator<br/>or future Ear"]
  mqtt["mosquitto<br/>MQTT/TLS :8883"]
  observations["observations"]
  db[("observations")]
  browser["Laptop browser<br/>or hub_event_track.py"]
  nginx["nginx<br/>HTTPS :8443"]
  opa["opa<br/>HTTPS :8181"]

  ear -->|"PUBLISH observation QoS 1"| mqtt
  mqtt -->|"deliver subscription"| observations
  observations -->|"INSERT report + admission counters"| db
  browser -->|"GET /api/v1/observations"| nginx
  nginx -->|"HTTPS"| observations
  observations -->|"POST observations.read"| opa
  observations -->|"SELECT"| db
```

Ingest checks that the topic is `esp-ear/local/<node-id>/observation` and
validates the protocol-version-1 payload. Optional `emission_kind` +
`measurements` (L0) are validated together when present; legacy payloads
without them remain accepted. Optional `termination_reason` (`natural` |
`invalid_hold` | `ota_reboot` | `report_rotation`) is allowed only on
`emission_kind: end` or `complete`. The MQTT callback does not call OPA;
browser/API reads do. The Observations tab and
`scripts/hub_event_track.py` read stored rows through the API. The script
prints pairwise Ear site distances from Hub installation rows; it does not
subscribe to MQTT and it does not create events or tracks.

The Devices → Details view uses two independent reads: the browser gets device
detail and device-reported counters from Hub, then reads
`/api/v1/observations/components/reports/{node_id}/admission` from Observations
through Nginx. This route is separately protected by the existing
`observations.read` OPA action for admin and viewer. Hub does not fetch or
compose those per-device admission counts. This is the Local cutover path;
when Hub is explicitly configured as report owner, Device Details instead
uses the Hub-owned `server_measured` values in the device detail response.
That owner selection is not an outage fallback: an Observations request error
is shown as unavailable and never replaced with Hub history.

The full device-report and browser-read paths are:

```mermaid
sequenceDiagram
  participant Browser
  participant Nginx
  participant Hub
  participant HubDB as Hub SQLite
  participant OPA
  participant Obs as Observations
  participant ObsDB as Observations SQLite
  participant MQTT as Mosquitto
  participant EAR

  EAR->>MQTT: PUBLISH health / keepalive
  MQTT-->>Hub: Deliver device diagnostics
  Hub->>HubDB: Persist device state and counter deltas
  EAR->>MQTT: PUBLISH observation
  MQTT-->>Obs: Deliver report
  Obs->>ObsDB: Store report and admission counts

  Browser->>Nginx: GET /api/v1/devices/{device_id}
  Nginx->>Hub: Forward device detail request
  Hub->>OPA: Authorize device read
  OPA-->>Hub: Allow
  Hub->>HubDB: Read device and device-reported counters
  Hub-->>Nginx: Device detail response
  Nginx-->>Browser: Device detail and device_reported

  Browser->>Nginx: GET /api/v1/observations/components/reports/{node_id}/admission
  Nginx->>Obs: Forward admission request
  Obs->>OPA: Authorize observations.read
  OPA-->>Obs: Allow
  Obs->>ObsDB: Read server_measured totals and buckets
  Obs-->>Nginx: Admission response
  Nginx-->>Browser: server_measured
```

These are independent browser requests: an Observations outage affects the
admission request only, not Hub device details. Hub has no active internal
Observations statistics request.

## Output command

```mermaid
flowchart LR
  browser["Laptop browser"]
  nginx["nginx<br/>HTTPS :8443"]
  hub["hub"]
  opa["opa<br/>HTTPS :8181"]
  mqtt["mosquitto<br/>MQTT/TLS :8883"]
  board["Output board"]

  browser -->|"POST /api/v1/nodes/id/commands"| nginx
  nginx -->|"HTTPS"| hub
  hub -->|"POST nodes.send_command"| opa
  hub -->|"PUBLISH command QoS 1"| mqtt
  mqtt -->|"deliver subscription"| board
  board -->|"PUBLISH status and ack"| mqtt
  mqtt -->|"status subscription"| hub
```

The command is published on the Hub's existing MQTT session. `status` comes back into `reported_state`. `ack` is published by the firmware and is not ingested.

## Optional firmware builder

With the `firmware-build` profile, `GET/POST /api/v1/firmware/targets` and `/api/v1/firmware/builds` go browser → `nginx:8443` → `firmware-builder:8443`. The builder forwards the caller’s bearer token over verified HTTPS to its Hub at `GET /api/v1/firmware/build-authorization`. The Hub authenticates the caller and evaluates the `firmware.build.manage` OPA action. The builder fails closed if authorization is unavailable. It accesses no Hub database or MQTT broker. Catalog list, upload, promote, and download stay on `hub` (`/api/v1/firmware/catalog...`), with ZIP bytes on the `firmware-catalog` volume and rows in SQLite. Those catalog calls follow the normal API path, including OPA.

## Functions that share a process

These already run as their own container: Nginx (TLS and routing), `web` (static UI), OPA (allow/deny), Mosquitto (sessions and ACLs), and the optional firmware builder (compilation).

`hub` is one process and one SQLite file doing the rest:

| Function | Trigger | Leaves the process? |
| --- | --- | --- |
| Bearer-token check | Every API call except provision | No |
| Policy client | Every protected API call | Yes, HTTPS to OPA |
| Identity, ownership, users, groups, desired and reported state, installation | API reads and writes; MQTT updates reported state | SQLite file only |
| Observation ingest | Ear MQTT `observation` | SQLite file only |
| Observation read | `GET /api/v1/observations` | OPA, then SQLite |
| Broker-user admin | Process start, and each `POST /api/v1/provision` | Yes, MQTT 5 to Mosquitto |
| Command publish | `POST /api/v1/nodes/{id}/commands` | OPA, then the existing MQTT session |
| Firmware catalog metadata and deployment-attempt audit | Catalog and Devices API | OPA, SQLite, and the catalog volume |
| Hub status counts | `GET /api/v1/hub/status` | OPA, then SQLite, the in-memory MQTT session flag, and short HTTPS checks of Nginx, Web, and the firmware builder |

The seam between "device data coming in" and "someone reading it" is already visible: ingest is MQTT → SQLite, and reading is HTTPS → OPA → SQLite. Both use the same process and the same file. Command publish uses that same MQTT session. USB, the static UI, policy decisions, the broker, and firmware compilation are already outside it.
