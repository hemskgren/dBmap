# Local Hub deployment

Run dBmap’s **local Hub** on an Intel mini-PC (`linux/amd64` Docker). Ears listen; Outputs can warn or switch in a place; the Hub is what those devices call home.

## Contents

1. [What it is for](#what-it-is-for)
2. [Current installation](#current-installation)
3. [Bring-up](#bring-up)
4. [Certificates and Compose](#certificates-and-compose)
5. [Host fail2ban](#host-fail2ban-https-api-and-mqtt)
6. [Using the Hub](#using-the-hub)
7. [Devices and firmware](#devices-and-firmware)
8. [Hub host tools](#hub-host-tools)
9. [Wipe Hub device data](#wipe-hub-device-data-destructive)
10. [Ear simulator](#ear-simulator)
11. [Layout and tests](#layout-and-tests)

Related: [Connectivity](./connectivity.md) · [Health and availability](./health-and-availability.md) · [Device registration](./device-registration-and-deployment.md) · [Wiring](./device-wiring-and-pinout.md) · [Protocol](./protocol.md) · [Hub API](./hub-api.openapi.yaml) · [Simulator](./simulator.md) · [SP Security operations](./security-operations.md) · [SECURITY.md](../SECURITY.md)

## What it is for

| Role | Intent |
| --- | --- |
| **Hub** | Identity, config, telemetry, and a small web console for a site. Devices provision over HTTPS, then use MQTT over TLS. |
| **Ear** | Sense sound at a location and report observations (and health) to the Hub. |
| **Output** | Act in a **limited geographic area**: for example turn a relay on for *N* seconds, and/or play a short **info / warning** clip on a speaker so people nearby can hear it. |
| **Map / observations UI** | See where active devices sit and what recently arrived — not a finished event/track product yet. |

Hardware in this repo today: ESP32-based Ear and Output firmware (shared `node_common` client). Hub profile: mini-PC with Docker Compose — not a Raspberry Pi Hub image.

## Current installation

The Local Compose project runs Mosquitto with TLS, Nginx with HTTPS, Hub, Observations, the web UI, and OPA. Operations and the firmware builder are optional profiles. Hub owns device identity, lifecycle, health, keepalive, configuration, and desired state. Observations owns EAR report intake on its own MQTT connection, report storage, admission statistics, Map Objects, persistent Events, and shared Weather records. The Regional Compose project runs a Regional Hub, web UI, OPA, and Nginx. It does not run Observations or a broker for device observation reports.

Ears and Outputs share the `node_common` client. Ears publish observation reports, health, and keepalive. Outputs expose relay and audio commands through the Hub. The laptop simulator can publish `SIM-EAR-*` reports. The web UI includes Devices, Observations, Events, groups, the firmware catalog, and device health. The Map is available when `SP_MAP_ENABLED=true`.

Per-device MQTT logins, a local CA, and admin and viewer bearer tokens are the current access controls. Optional host fail2ban is described below. Device flash encryption, mTLS for devices, and automated certificate rotation are not part of this installation.

## Bring-up

On the Hub host, pick a stable LAN IPv4 (DHCP reservation recommended). `hub.local` is the usual name (mDNS); Docker still binds published ports to `DBMAP_LAN_IP`, and that IP is in the TLS certificate for IP clients.

A completely new installation and a from-scratch development rebuild start with empty Compose volumes and load `deploy/local/sp-security.json` on the first Hub start. Replacing only the Hub database, or upgrading an existing database, is a different procedure. Follow [SP Security operations](./security-operations.md#installation-kinds). Do not use `down -v` on a deployment whose volumes you intend to keep.

### If `.env` already exists

Do **not** run `init-local-secrets.sh` (it will not overwrite). Ensure `.env` has at least:

```dotenv
DBMAP_LAN_IP=<mini-PC-LAN-IP>
DBMAP_HTTPS_PORT=8443
DBMAP_PUBLIC_BASE_PATH=
DBMAP_HUB_ID=local-01
DBMAP_ADMIN_TOKEN=<random-secret-1>
DBMAP_VIEWER_TOKEN=<random-secret-2>
DBMAP_MQTT_HUB_PASSWORD=<random-secret-3>
DBMAP_DYNSEC_ADMIN_PASSWORD=<random-secret-4>
DBMAP_PUBLIC_MQTT_HOST=hub.local
DBMAP_PUBLIC_MQTT_PORT=8883
DBMAP_LOCAL_MQTT_HOST=hub.local
DBMAP_LOCAL_MQTT_PORT=8883
DBMAP_PUBLIC_HUB_URL=
DBMAP_PUBLIC_HUB_HOST=
```

Generate each secret with `openssl rand -hex 32`. Keep admin and viewer tokens different. `chmod 600 .env`. Observations starts with the default Compose project. `COMPOSE_PROFILES` is only for the optional services, comma-separated — for example `firmware-build` when you also want the on-Hub ESP-IDF builder. An existing `.env` that still sets `COMPOSE_PROFILES=analysis` or `COMPOSE_PROFILES=observations` does not control this service; clear that value, or leave only `operations` and `firmware-build`.

`DBMAP_HUB_ID` is the Hub id shown in the UI (default `local-01`). Change it in `.env` and recreate `hub` if you run several Hubs later.

### If `.env` does not exist

```bash
./scripts/init-local-secrets.sh <mini-PC-LAN-IP>
```

## Certificates and Compose

Deployment commands are in [Deployment](./deployment.md). Generate certificates in a subshell so `.env` is not exported into the shell that later runs Compose:

```bash
(
  set -a
  . ./.env
  set +a
  ./scripts/gen-mqtt-certs.sh
)
./scripts/dbmap-compose.sh local-01 up --build -d
```

Material lands under `shared/` (public trust at `shared/trust/ca.crt`; CA key only on the host). Each Compose service gets its own leaf under `shared/<service>/certs/`. The directory name is the Compose service name: `hub`, `web`, `observations`, `nginx`, `mosquitto`, `opa`, `operations`, and `firmware-builder`. Nginx publishes HTTPS on `DBMAP_HTTPS_PORT` (default `8443`); Mosquitto publishes `DBMAP_MQTT_PUBLISH_PORT` (default `8883`) on `DBMAP_LAN_IP` and keeps listening on `8883` inside the project network. Hub API, web, and OPA stay on the Compose network.

- Optional path prefix: `DBMAP_PUBLIC_BASE_PATH=/dbmap` (or empty for `/`).
- OPA is HTTPS-only on a private network; policy lives in `policy/` and reloads on change. Policy unit tests: `sh scripts/test-policy.sh`.
- Observations service: part of the default Compose project. Owns the `observations-data` volume, `/data/observations.db`, Local EAR report MQTT intake and report APIs, `/api/v1/events`, `/api/v1/weather`, `/api/v1/map-objects`, and its Security API at `/api/v1/security/observations`. Hub owns device identity, lifecycle, health, keepalive, and device APIs. Device details return device-reported counters and set `server_measured_source` to `observations`. The browser reads admission statistics from Observations. See [Observations service](./architecture/observations-service.md).
- Optional Operations service: Compose profile `operations`; it is the sole active owner of infrastructure monitoring and Docker runtime diagnostics. Put `operations` in `COMPOSE_PROFILES` in `.env`, then `./scripts/dbmap-compose.sh local-01 up -d --build hub nginx opa operations web mosquitto`. Operations requires OPA for authorization. If viewer requests receive `access denied by policy`, verify the mounted `policy/authz.rego` includes the `operations.*.read` actions and restart OPA with `./scripts/dbmap-compose.sh local-01 restart opa`. Hub does not depend on Operations and does not mount the Docker socket.
- Optional firmware builder: Compose profile `firmware-build` (not required for normal Hub use; heavy ESP-IDF image). Enable with `COMPOSE_PROFILES=firmware-build` in `.env`, then `./scripts/dbmap-compose.sh local-01 up -d firmware-builder nginx`.
- Trust `shared/trust/ca.crt` in browsers/OS clients that talk to the Hub; CLI tools use `--cacert shared/trust/ca.crt`.
- Optional mDNS: `./scripts/publish-hub-mdns.sh "$DBMAP_LAN_IP"`.

Local vs external device call-home pairs come from `.env` (`DBMAP_LOCAL_*` / `DBMAP_PUBLIC_*`), not the browser URL. After changing hosts or certs: re-run `gen-mqtt-certs.sh` in a subshell, rebuild firmware that embeds the CA, then `./scripts/dbmap-compose.sh local-01 up -d`.

### Two Local Hubs on one host

Common commands, profiles, volumes, and the limits of a second Local Hub are in [Deployment](./deployment.md). Each installation is its own environment file, `shared/` certificates, and Compose project. Compose prefixes containers, networks, and volumes with the project name. Service DNS names stay `nginx`, `hub`, `mosquitto`, `web`, `opa`, `observations`, `operations`, and `firmware-builder`. `hub` keeps listening on container port `8443`. Mosquitto keeps listening on container port `8883`. Nginx listens on `DBMAP_HTTPS_PORT` both inside the project and on `DBMAP_LAN_IP`.

Verified from the Compose file, certificate script, provisioning response, Security config loader, and Operations container lookup:

- `COMPOSE_PROJECT_NAME` in that target's environment file selects the project. `scripts/dbmap-compose.sh` reads it from the file and passes `--project-name`. An exported shell value does not select a project. A missing project name stops the deployment. See [Deployment](./deployment.md).
- `DBMAP_MQTT_PUBLISH_PORT` is the host port mapped to container port `8883`. Device provisioning does not read that variable. `POST /api/v1/provision` returns `DBMAP_LOCAL_MQTT_HOST` and `DBMAP_LOCAL_MQTT_PORT` for `mqtt_profile=local`, otherwise `DBMAP_PUBLIC_MQTT_HOST` and `DBMAP_PUBLIC_MQTT_PORT`. Those advertised ports have to be the published host port.
- `scripts/gen-mqtt-certs.sh` always puts `DNS:hub.local`, `DNS:localhost`, `IP:127.0.0.1`, and `DBMAP_LAN_IP` on the Nginx certificate, and `DNS:mosquitto`, `IP:127.0.0.1`, and `DBMAP_LAN_IP` on the broker certificate. It adds `DBMAP_PUBLIC_HUB_HOST`, `DBMAP_LOCAL_MQTT_HOST`, and `DBMAP_PUBLIC_MQTT_HOST` only when those variables are set at generation time. A hostname that was not present then is not accepted by TLS. Operations probes Nginx as `hub.local` unless `DBMAP_NGINX_PROBE_NAME` is changed, and the generated certificate includes `hub.local`. Leaf certificates are `shared/web/certs/web.crt` (`DNS:web`), `shared/hub/certs/hub.crt` (`DNS:hub` and `DNS:localhost`), and `shared/observations/certs/observations.crt` (`DNS:observations` and `DNS:localhost`). Nginx verifies those names with `proxy_ssl_name`. The Web image name remains `dbmap-web:local`. The broker account remains `hub-bootstrap`. A second run reuses `shared/trust/ca.crt` and `shared/ca/ca.key` and reissues the leaf certificates. It does not create `shared/hub-bootstrap`, `shared/dbmap-web`, `shared/analysis`, or `shared/observation`.
- The device call-home URL is `https://DBMAP_LOCAL_MQTT_HOST:DBMAP_HTTPS_PORT`. It is not taken from the browser address.
- SP Security `domain` comes from `SP_SECURITY_DOMAIN` when that variable is set. An empty or invalid value makes the configuration invalid and does not fall back to the JSON file. When the variable is absent, the domain remains the `domain` field in the mounted JSON file. It is not copied from `DBMAP_HUB_ID`. Local Compose requires `SP_SECURITY_DOMAIN` for Hub and Observations, and both services must receive the same value. Both tracked Local Security files use the installation-neutral domain `local-01`. The installation domain is `SP_SECURITY_DOMAIN`, not a committed JSON value. `SP_SECURITY_SERVICE_ID` must match a participant `service`. Both Hub compositions use `hub`. Observations uses `observations`. The domain stays the security boundary. A domain is stored in that service's own database. Local discovery lists both `hub` and `observations`. Observations lists only itself. Regional does not set the variable and keeps domain `regional` with only `hub`.
- Regional enrollment is `POST /api/v1/local-hubs` and rejects a repeated Hub ID. A later Regional call to that Local Hub reads `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN`, with the Hub ID uppercased and hyphens turned into underscores. The Hub ID must match `[a-z0-9]+(?:-[a-z0-9]+)*`. The token must be that Local Hub's `DBMAP_REGIONAL_TOKEN`. This is separate from the credential returned by enrollment. Regional verifies the Local certificate with the CA mounted at `/certs/ca.crt`.
- A standalone Local Hub leaves `DBMAP_REGIONAL_TOKEN` and `REGIONAL_HUB_TOKEN` unset. The optional Security rows stay `absent`. Device Web-install, USB chip lookup, and the Regional connection check need `DBMAP_REGIONAL_TOKEN` set to a value different from the administrator and viewer tokens, plus the matching `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN` in `regional/.env`. For Hub id `se-sth-01` those names are `SE_STH_01_API_URL` and `SE_STH_01_API_TOKEN`, and the Regional identity file names credential `regional.outbound.se-sth-01`. Enrollment returns a different secret. Put that secret in `REGIONAL_HUB_TOKEN`. Compose exposes it to the Hub as `DBMAP_REGIONAL_HUB_TOKEN` for `local.regional-outbound`. Recreate the Hub and Regional containers after changing either value or its generation and epoch. Inbound callbacks record a source address only through the trusted Nginx ingress. Outbound sync records use without a source address.
- Operations lists containers with its own `com.docker.compose.project` label, or `DBMAP_COMPOSE_PROJECT` when that value is set. It does not select a project named `dbmap` as a fallback.
- The firmware builder and `firmware-catalog` volume are in the same Compose project as the Hub whose Nginx proxies to `firmware-builder`.

`scripts/hub_device_admin.py` and `scripts/maintenance/reset-deployment.sh` read `COMPOSE_PROJECT_NAME` from the selected checkout file and pass `--project-name`. An exported shell value does not redirect either command.

The following block is an example of a second Local Hub that needs another published port. It is not the next installation of this checkout.

```dotenv
# Example only: ~/hubs/se-sth-02/.env
COMPOSE_PROJECT_NAME=dbmap-local-02
DBMAP_HUB_ID=se-sth-02
DBMAP_LAN_IP=192.0.2.10
DBMAP_HTTPS_PORT=8444
DBMAP_MQTT_PUBLISH_PORT=8884
DBMAP_LOCAL_MQTT_HOST=se-sth-02.local
DBMAP_LOCAL_MQTT_PORT=8884
DBMAP_PUBLIC_MQTT_HOST=se-sth-02.local
DBMAP_PUBLIC_MQTT_PORT=8884
```

Generate that checkout's certificates after those host variables are set, and give it distinct admin, viewer, MQTT, DynSec, and `DBMAP_REGIONAL_TOKEN` values. In Regional, the matching callback variables are `SE_STH_02_API_URL` and `SE_STH_02_API_TOKEN`.

### Next installation of this checkout

These values are the intended configuration after the current `dbmap` and `regional` volumes have been removed. They are not applied by the reset. Set them manually before the next start. Do not start that installation from the reset procedure.

| Field | Intended value |
| --- | --- |
| Local `COMPOSE_PROJECT_NAME` | `dbmap-local-01` |
| `DBMAP_HUB_ID` | `se-sth-01` |
| `SP_SECURITY_DOMAIN` | `se-sth-01` |
| Tracked Local Security JSON `domain` | `local-01` |
| Regional `COMPOSE_PROJECT_NAME` | `dbmap-regional` |
| `REGIONAL_HUB_ID` and `DBMAP_REGIONAL_HUB_ID` | Keep the current UUID `68ad9767-08bf-45b6-b491-a3b40477a058` |
| `DBMAP_LAN_IP` | Keep `192.168.96.198` |
| `DBMAP_HTTPS_PORT` | Keep `8443` |
| `DBMAP_MQTT_PUBLISH_PORT`, `DBMAP_LOCAL_MQTT_PORT`, `DBMAP_PUBLIC_MQTT_PORT` | Keep `8883` |
| `REGIONAL_BIND_IP` | Keep `192.168.96.198` |
| `REGIONAL_HTTP_PORT`, `REGIONAL_HTTPS_PORT` | Keep `80` and `443` |

`se-sth-01` is already a valid Hub ID and Security domain. Changing `DBMAP_LOCAL_MQTT_HOST` or `DBMAP_PUBLIC_MQTT_HOST` to a new DNS name requires a new certificate. The current names `hub.local` and `dbmap.ddns.net` are already on the existing certificate and can stay with the retained ports. Regional callback variables for this Hub ID are `SE_STH_01_API_URL` and `SE_STH_01_API_TOKEN`.

### Prepare the existing shared directories

The current checkout still has leaf certificates in the previous directories. This repository change does not move or delete them, and it does not regenerate them.

Compose now mounts:

| Service | Host directory | Files loaded in the container |
| --- | --- | --- |
| `hub` | `shared/hub/certs` | `/certs/hub.crt`, `/certs/hub.key`, `/certs/ca.crt` |
| `web` | `shared/web/certs` | `/certs/web.crt`, `/certs/web.key`, `/certs/ca.crt` |
| `observations` | `shared/observations/certs` | `/certs/observations.crt`, `/certs/observations.key`, `/certs/ca.crt` |
| `nginx` | `shared/nginx/certs` | `/certs/nginx.crt`, `/certs/nginx.key` |
| `mosquitto` | `shared/mosquitto/certs` | broker certificate and CA |
| `opa` | `shared/opa/certs` | `/certs/opa.crt`, `/certs/opa.key`, `/certs/ca.crt` |
| `operations` | `shared/operations/certs` | `/certs/operations.crt`, `/certs/operations.key`, `/certs/ca.crt` |
| `firmware-builder` | `shared/firmware-builder/certs` | builder certificate and CA |

Before the next start:

1. Leave `shared/trust/ca.crt`, `shared/ca/ca.key`, and `shared/ca/ca.srl` in place. Do not pass `--rotate-ca`.
2. Record the CA fingerprint with `openssl x509 -in shared/trust/ca.crt -noout -fingerprint -sha256`.
3. Load the existing environment and run the generator once:

```bash
(
  set -a
  . ./.env
  set +a
  ./scripts/gen-mqtt-certs.sh
)
```

4. Confirm the CA fingerprint is unchanged. The command reissues every service leaf, including Nginx and Mosquitto, and writes the new Hub, Web, and observations leaves into the directories in the table. It leaves the previous directories on disk.
5. Start the stack only after those new files exist. Nginx checks `DNS:hub`, `DNS:web`, and `DNS:observations`.

After that generation and a successful TLS check, these directories are unused and can be removed:

- `shared/hub-bootstrap/`
- `shared/dbmap-web/`
- `shared/analysis/`

They hold the previous leaf certificates and private keys. Removing them does not remove the CA. Leave them in place until the new leaves are verified.

### Security & Access

The administrator view shows credential inventory, observed use, policy evidence and collection status. For trusted source attribution, set `SP_SECURITY_TRUSTED_PROXY_IPS` in the Local Compose environment to the exact Nginx socket peer on the Hub network. Usage can still be recorded without an attributed client IP when the setting is empty.

Local-to-Regional CLI activity requires the optional authenticated Unix socket bridge. Provision a private mount accessible to the Local Hub and the CLI, configure `SP_SECURITY_OUTBOUND_SOCKET` for both processes, and install the SP wheel in the CLI environment. See [SP Security operations](./security-operations.md) for the mount and credential requirements, retention, coverage gaps, and rollback guidance.

## Host fail2ban (HTTPS API and MQTT)

Optional host jails: after **10** bad API logins or MQTT auth failures in **10 minutes**, ban the IP for **1 hour** on **both** HTTPS and MQTT. Private LAN ranges are ignored. Install and operate with `sudo ./scripts/install-fail2ban-nginx.sh` (check/unban/stop commands are printed by the script). See also Nginx access log `shared/nginx/logs/access.log` and Mosquitto `shared/mosquitto/logs/mosquitto.log`.

API gateway failures return JSON `{"detail":"Hub temporarily unavailable"}`; the browser UI keeps a separate HTML page.

## Using the Hub

Open `https://hub.local:${DBMAP_HTTPS_PORT:-8443}${DBMAP_PUBLIC_BASE_PATH:-}/` with the admin or viewer token.

- **Hub** tab: Hub identity and device call-home addresses.
- **Operations** tab (when enabled): infrastructure monitoring, service Details, and container Logs. See [Operations](./operations.md).
- **Devices** / **Groups** / **Observations** / firmware and USB tools: day-to-day site ops.
- **Map**: opens from the signed-in Hub window; needs installation coordinates on devices.

Viewer is read-mostly; admin can register devices and change lifecycle. The browser is not the security boundary — the API checks the token.

To permanently remove one Local Hub device, open **Devices → Show device** as an
administrator. Select **Deactivate device** first, then **Delete device** and
confirm. Deletion removes the device credentials, installation, monitoring
history, and observation statistics. Recorded observations retain the original
device ID. The same MAC can register again under a new ID.

Installation coordinates (WGS84) are Hub-side metadata, not firmware-reported:

```bash
curl -sS --cacert shared/trust/ca.crt \
  -H "Authorization: Bearer ${DBMAP_ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -X PUT \
  -d '{"latitude":59.91,"longitude":10.75,"orientation_deg":180}' \
  "https://${DBMAP_LAN_IP}:${DBMAP_HTTPS_PORT:-8443}${DBMAP_PUBLIC_BASE_PATH:-}/api/v1/nodes/<node-id>/installation"
```

## Devices and firmware

Registration, USB configure, flash, and catalog flows: [Register and deploy a device](./device-registration-and-deployment.md). Pins: [Device wiring and pinout](./device-wiring-and-pinout.md). Live EAR UART logs (multi-device tty selection): [EAR USB console](./ear-usb-console.md).

**Output commands (implemented)** — prefer the Hub API (admin token). Intent: short local action (relay and/or speaker), not site-wide automation yet.

| Action | Purpose |
| --- | --- |
| `RELAY_1_ON` + `duration_s` | Energize relay for 1–3600 s |
| `RELAY_1_OFF` | Clear relay |
| `AUDIO_PLAY_HTTPS` + `url` | Play warning/info MP3 over HTTPS to the speaker amp |
| `AUDIO_PLAY_FILE` + `path` | Play a file from device LittleFS `/media` |
| `AUDIO_STOP` | Stop playback |

```bash
curl -sS --cacert shared/trust/ca.crt \
  -H "Authorization: Bearer ${DBMAP_ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -X POST \
  -d '{"action":"RELAY_1_ON","duration_s":5}' \
  "https://${DBMAP_LAN_IP}:${DBMAP_HTTPS_PORT:-8443}${DBMAP_PUBLIC_BASE_PATH:-}/api/v1/nodes/<node-id>/commands"
```

Desired firmware / catalog promote: use the Firmware tab or API (`firmware-selection` with a registered release). Candidate-only test flash needs `"allow_candidate":true`.

Older lab boards that used plaintext MQTT need erase + reflash onto the current HTTPS/TLS path (`idf.py erase-flash`, then normal flash with a new bootstrap token).

## Hub host tools

All `scripts/hub_*.py` tools read Hub address and `DBMAP_ADMIN_TOKEN` from `.env` (optional `--hub-host`, `--hub-port`, `--base-path`, `--ca`).

```bash
uv run python scripts/hub_summary.py list          # Hub overview / component snapshot (not Operations history)
uv run python scripts/hub_admin.py list            # Nodes (summary table)
uv run python scripts/hub_admin.py list --detail   # Summary + reported state + Hub installation
uv run python scripts/map_demo_helicopter.py upload  # Temporary Helicopter map layers (Map Objects on the observations service)
uv run python scripts/map_demo_helicopter.py clear   # Remove map-demo map objects
uv run python scripts/observation_publish.py analyze  # Compact complete-snapshot analysis (see docs/observation-publish.md)
uv run python scripts/observation_publish.py analyze --detailed  # Full diagnostics
uv run python scripts/observation_publish.py publish map --dataset live-site-a  # Analysis-only map overlay (ephemeral Map Objects)
uv run python scripts/hub_event_track.py summary   # Operational overview (per-device activity)
uv run python scripts/hub_event_track.py brief     # Analytical findings (default investigation view)
uv run python scripts/hub_event_track.py brief --since 2026-11-07T10:00:00Z --until 2026-11-07T12:00:00Z  # Inclusive report event-time window
uv run python scripts/hub_event_track.py list      # Full diagnostic observation/site report (not a tracker)
uv run python scripts/ear_audio_compare.py list    # Ear mic levels (dBFS)
uv run python scripts/ear_test_runner.py list      # Physical EAR period-test jobs (see docs/ear-test-runner.md)
uv run scripts/homeassistant.py ping               # HA API reachability (see docs/homeassistant-audio.md)
uv run scripts/homeassistant.py status             # HA API + configured media-player probe (read-only)
uv run scripts/homeassistant.py audio volume       # HA media-player volume / play / pause / resume / stop
uv run python scripts/observations_admin.py observations prune # Drop old observation rows (API; default >4h)
```

Weather is owned by Observations. `GET /api/v1/weather` snaps coordinates to a configurable kilometre grid (default 10 km, minimum 5 km) using an equirectangular approximation on a sphere of radius 6371 km. One degree of latitude is about 111.195 km. East-west, that same length is measured at the cell centre, so the longitude step grows toward the poles: near 60°N a 10 km cell covers about twice as many degrees of longitude as it does at the equator. A 10 km cell differs from a WGS84 meridian by roughly 50 m, about 0.5 percent, which is the projection approximation and not the supplier's accuracy. The cell identity includes the configured size in metres, so changing the grid does not reuse older records. Defaults use the SIM-Ear geographic centre (`DBMAP_WEATHER_REGION_LATITUDE` / `DBMAP_WEATHER_REGION_LONGITUDE`). Cache freshness defaults to 15 minutes (`DBMAP_WEATHER_CACHE_TTL_S`) and is separate from the hourly validity interval. Disable with `DBMAP_WEATHER_ENABLED=false`. Attribution: Weather data by Open-Meteo.com, CC BY 4.0.

`hub_event_track.py watch` polls observation lifecycles. It does not create Events or Tracks, and it does not group by simulator ground-truth hints. Health field meanings: [Health and availability](./health-and-availability.md).

## Map

`SP_MAP_ENABLED=true` shows the Map button and serves `/map/`. The Compose default is `false`, which hides the button and does not start the map. The current map reads the paginated Device API. A Map opened from the signed-in Web window can return to that window for Event details. A direct Event link still requires the normal sign-in. Close a map window left open by an older build before expecting this page. No device or Operations data cleanup is required to use the paginated Devices tab.

## Wipe Hub device data (destructive)

`wipe-device-data` removes device rows from the selected checkout's Hub database. It is not limited to `SIM-EAR-*`. It removes every registered node (`EAR-*`, `OUT-*`, and `SIM-EAR-*`) and the related rows.

**Deletes from the Hub database:** nodes, node credentials, installation metadata, desired and reported state, bootstrap tokens, registration and deployment rows, device ownership, and device monitor and diagnostic samples. If that database still contains an `observations` table from an older file, those rows are deleted too.

**Does not delete:** reports, Events, Weather records, Map Objects, or admission statistics in `observations.db`.

**Keeps:** `.env`, TLS material, the firmware catalog volume, and Mosquitto DynSec. Devices must be provisioned again before they can connect. Simulator credential files `shared/simulator/sim-ear-*.json` are host files and are not deleted. Remove them when the nodes they name are gone, or the simulator will keep presenting credentials the Hub no longer has.

The command reads this checkout's `COMPOSE_PROJECT_NAME` and passes that project to Compose. A `COMPOSE_PROJECT_NAME` value exported in the shell does not select a different checkout.

```bash
uv run python scripts/hub_device_admin.py wipe-device-data --yes
rm -f shared/simulator/sim-ear-*.json
```

To clear **observations only** (keep nodes and simulator files), use `clear` / `prune` — see [Ear simulator](./simulator.md#clear-observations-keep-sim-ears).

To remove a whole Local or Regional Compose project, including its database, broker state, and firmware volumes, use [Reset one deployment](#reset-one-deployment). That is a different operation from `wipe-device-data`.

## Reset one deployment

`scripts/maintenance/reset-deployment.sh` stops one Compose project and removes its containers, networks, and named volumes. `local` selects this checkout. `regional` selects `regional/`. The project name is `COMPOSE_PROJECT_NAME` in that directory's `.env`. The script runs Compose in a clean environment and passes `--project-name`. `scripts/dbmap-compose.sh` rejects `down -v`; this maintenance script is the volume-deletion path.

Local removal includes the default project, so `observations-data` is removed with it, and the `operations` and `firmware-build` profiles, so `operations-data` and `firmware-artifacts` are removed even when `.env` does not enable them. Regional removal removes `regional-data` and `regional-firmware`.

The script leaves `.env`, certificates, policy, identity files, and `shared/simulator/sim-ear-*.json` in place. After a Local reset, delete the simulator files before creating new `SIM-EAR-*` nodes.

```bash
scripts/maintenance/reset-deployment.sh local
scripts/maintenance/reset-deployment.sh local --yes
scripts/maintenance/reset-deployment.sh regional --yes
```

Without `--yes` the script prints the project and does not change Docker. Do not set `COMPOSE_PROJECT_NAME` on the current `dbmap` or `regional` checkout until that project's volumes have been removed.

## Ear simulator

Laptop Ears under `simulator/ear/` (`SIM-EAR-*`). **How to run:** [Ear simulator](./simulator.md).
Start with Ear A:

```bash
./scripts/sim-ear-observation add
```

## Layout and tests

```text
hub                   Hub API and device lifecycle
packages/             Shared packages loaded by the services that depend on them
operations/            Optional infrastructure monitoring / diagnostics API
observations/         Report intake, Events, Weather, and Map Objects
mqtt                   Mosquitto + Dynamic Security
nginx/                 HTTPS gateway and API routing
web                    Hub UI (+ /map and optional Operations views)
policy/                OPA authorization policy
firmware/              Ear / Output + shared client
firmware-builder/      Optional ESP-IDF builder profile
simulator/ear          Laptop Ear simulators
scripts/               Hub, Operations, and analysis CLIs (`lib/` = shared helpers)
docs/                  This guide and related docs
compose.yaml           Local Hub stack
```

Observations stores reports, Events, Weather, and Map Objects. Hub stores device lifecycle. `hub_event_track.py` summarizes observation lifecycles and does not create Events or Tracks. Operations is an optional profile. There is no separate Devices container.

```bash
# Repo root: lint scripts/, simulator/, tests/, and other first-party Python
uv sync --group dev
uv run ruff check

cd hub
uv sync --extra dev
uv run ruff check app
uv run pytest tests ../tests

cd ../analysis
uv sync --extra dev
uv run ruff check app
uv run pytest tests
```

Hub image uses Python 3.14; package metadata still allows 3.11+.
