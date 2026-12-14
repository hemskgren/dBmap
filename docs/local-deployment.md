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
10. [Remove and rebuild Local-02](#remove-and-rebuild-local-02)
11. [Ear simulator](#ear-simulator)
12. [Layout and tests](#layout-and-tests)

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

The root `.env` contains installation selection and shared tool configuration. Installation selection is the enablement flags. Shared tool configuration includes the Home Assistant settings used by `scripts/homeassistant.py`. Installation settings, including Hub tokens, live in the catalog file, `deployments/local-01/.env` for Local-01. Do **not** run `init-local-secrets.sh` when that file exists. The running Local-01 file has at least:

```dotenv
DBMAP_LAN_IP=<mini-PC-LAN-IP>
DBMAP_HTTPS_PORT=8443
DBMAP_PUBLIC_BASE_PATH=
DBMAP_HUB_ID=hub-a
DBMAP_ADMIN_TOKEN=<random-secret-1>
DBMAP_VIEWER_TOKEN=<random-secret-2>
DBMAP_MQTT_HUB_PASSWORD=<random-secret-3>
DBMAP_DYNSEC_ADMIN_PASSWORD=<random-secret-4>
DBMAP_PUBLIC_MQTT_HOST=hub.my-public-name.com
DBMAP_PUBLIC_MQTT_PORT=8883
DBMAP_LOCAL_MQTT_HOST=192.0.2.10
DBMAP_LOCAL_MQTT_PORT=8883
DBMAP_INSTALLATION_HOSTNAME=hub.local
DBMAP_PUBLIC_API_HOST=hub.my-public-name.com
DBMAP_PUBLIC_API_URL=https://hub.my-public-name.com:8443
```

Generate each secret with `openssl rand -hex 32`. Keep admin and viewer tokens different. The installation file is mode `600`. Observations starts with the default Compose project. `COMPOSE_PROFILES` in that installation file is only for the optional services, comma-separated — for example `firmware-build` when you also want the on-Hub ESP-IDF builder. A value of `analysis` or `observations` does not control Observations; clear it, or leave only `operations` and `firmware-build`.

`DBMAP_HUB_ID` is the Hub id shown in the UI. Local-01 uses `hub-a`. A new installation gets its own id. Recreate that installation's `hub` after changing it.

### If the installation file does not exist

```bash
./scripts/init-local-secrets.sh --target local-01 <mini-PC-LAN-IP>
```

That command writes the LAN address and secrets. It does not choose a Hub id, hostname, or MQTT host. Set those before the first start. Leave the public API and public MQTT values empty for a LAN-only installation. It refuses to write the root enablement file. When the installation file already exists, it leaves the file unchanged and lists missing key names. It does not print the values.

## Certificates and Compose

Deployment commands are in [Deployment](./deployment.md). Generate certificates by target. The script reads the installation file itself. Do not source it into the shell:

```bash
./scripts/gen-mqtt-certs.sh --target local-01
./scripts/dbmap-compose.sh local-01 up --build -d
```

For the separate offline CA workflow and operator training, see [Offline certificate authority tooling](./pki-offline.md).

The CA stays at `shared/trust/ca.crt` and `shared/ca/ca.key`. Leaves are written under that installation's runtime directory, `deployments/<name>/shared/<service>/certs/`, from `DBMAP_INSTALL_DIR`. Local-01 uses `deployments/local-01`. Local-02 uses `deployments/local-02`. The directory name is the Compose service name: `hub`, `web`, `observations`, `nginx`, `mosquitto`, `opa`, `operations`, and `firmware-builder`. Nginx publishes HTTPS on `DBMAP_HTTPS_PORT` (default `8443`); Mosquitto publishes `DBMAP_MQTT_PUBLISH_PORT` (default `8883`) on `DBMAP_LAN_IP` and keeps listening on `8883` inside the project network. Hub API, web, and OPA stay on the Compose network.

- Optional path prefix: `DBMAP_PUBLIC_BASE_PATH=/dbmap` (or empty for `/`).
- OPA is HTTPS-only on a private network; policy lives in `policy/` and reloads on change. Policy unit tests: `sh scripts/test-policy.sh`.
- Observations service: part of the default Compose project. Owns the `observations-data` volume, `/data/observations.db`, Local EAR report MQTT intake and report APIs, `/api/v1/events`, `/api/v1/weather`, `/api/v1/map-objects`, and its Security API at `/api/v1/security/observations`. Hub owns device identity, lifecycle, health, keepalive, and device APIs. Device details return device-reported counters and set `server_measured_source` to `observations`. The browser reads admission statistics from Observations. See [Observations service](./architecture/observations-service.md).
- Optional Operations service: Compose profile `operations`; it is the sole active owner of infrastructure monitoring and Docker runtime diagnostics. Put `operations` in `COMPOSE_PROFILES` in `.env`, then `./scripts/dbmap-compose.sh local-01 up -d --build hub nginx opa operations web mosquitto`. Operations requires OPA for authorization. If viewer requests receive `access denied by policy`, verify the mounted `policy/authz.rego` includes the `operations.*.read` actions and restart OPA with `./scripts/dbmap-compose.sh local-01 restart opa`. Hub does not depend on Operations and does not mount the Docker socket.
- Optional firmware builder: Compose profile `firmware-build` (not required for normal Hub use; heavy ESP-IDF image). Enable with `COMPOSE_PROFILES=firmware-build` in `.env`, then `./scripts/dbmap-compose.sh local-01 up -d firmware-builder nginx`.
- Trust `shared/trust/ca.crt` in browsers/OS clients that talk to the Hub; CLI tools use `--cacert shared/trust/ca.crt`.
- Optional mDNS: `./scripts/publish-hub-mdns.sh "$DBMAP_LAN_IP"`.

Local vs external device call-home pairs come from `.env` (`DBMAP_LOCAL_*` / `DBMAP_PUBLIC_*`), not the browser URL. After changing hosts or certs: re-run `gen-mqtt-certs.sh` in a subshell, rebuild firmware that embeds the CA, then `./scripts/dbmap-compose.sh local-01 up -d`.

### Two Local Hubs on one host

Common commands, profiles, volumes, and the limits of a second Local Hub are in [Deployment](./deployment.md). Each installation is its own environment file, leaf certificates, and Compose project. The CA is shared. Compose prefixes containers, networks, and volumes with the project name. Service DNS names stay `nginx`, `hub`, `mosquitto`, `web`, `opa`, `observations`, `operations`, and `firmware-builder`. `hub` keeps listening on container port `8443`. Mosquitto keeps listening on container port `8883`. Nginx listens on `DBMAP_HTTPS_PORT` both inside the project and on `DBMAP_LAN_IP`.

Verified from the Compose file, certificate script, provisioning response, Security config loader, and Operations container lookup:

- `COMPOSE_PROJECT_NAME` in that target's environment file selects the project. `scripts/dbmap-compose.sh` reads it from the file and passes `--project-name`. An exported shell value does not select a project. A missing project name stops the deployment. See [Deployment](./deployment.md).
- `DBMAP_MQTT_PUBLISH_PORT` is the host port mapped to container port `8883`. Device provisioning does not read that variable. `POST /api/v1/provision` returns `DBMAP_LOCAL_MQTT_HOST` and `DBMAP_LOCAL_MQTT_PORT` for `mqtt_profile=local`, and also when `mqtt_profile` is omitted and `DBMAP_PUBLIC_MQTT_HOST` is empty. An explicit public MQTT host is used when the profile is omitted. `mqtt_profile=external` uses that public host. Those advertised ports have to be the published host port. The public MQTT hostname does not have to match the public HTTPS hostname.
- `scripts/gen-mqtt-certs.sh` always puts `DNS:nginx`, `DNS:localhost`, `IP:127.0.0.1`, and `DBMAP_LAN_IP` on the Nginx certificate, and `DNS:mosquitto`, `IP:127.0.0.1`, and `DBMAP_LAN_IP` on the broker certificate. It adds `DBMAP_INSTALLATION_HOSTNAME`, the public API hostname, `DBMAP_LOCAL_MQTT_HOST`, and `DBMAP_PUBLIC_MQTT_HOST` when those values are set at generation time. The public API hostname comes from `DBMAP_PUBLIC_API_URL` when that URL is set, and from `DBMAP_PUBLIC_API_HOST` when the URL is empty. If both are set, their hostnames must match. A hostname that was not present then is not accepted by TLS. Operations probes the gateway as the internal name `nginx` on `DBMAP_HTTPS_PORT`. Leaf certificates are `<runtime>/web/certs/web.crt` (`DNS:web`), `<runtime>/hub/certs/hub.crt` (`DNS:hub` and `DNS:localhost`), and `<runtime>/observations/certs/observations.crt` (`DNS:observations` and `DNS:localhost`). `<runtime>` is that installation's `DBMAP_INSTALL_DIR` plus `/shared`. Nginx verifies those names with `proxy_ssl_name`. The Web image name is `${DBMAP_DEPLOYMENT_PROJECT}-web:local`. The broker account remains `hub-bootstrap`. A second run reuses `shared/trust/ca.crt` and `shared/ca/ca.key` and reissues the leaf certificates. It does not create `shared/hub-bootstrap`, `shared/dbmap-web`, `shared/analysis`, or `shared/observation`.
- The local device call-home URL is `https://DBMAP_LOCAL_MQTT_HOST:DBMAP_HTTPS_PORT` plus `DBMAP_PUBLIC_BASE_PATH`. It is not taken from the browser address. The external URL is `DBMAP_PUBLIC_API_URL` unchanged.
- SP Security `domain` comes from `SP_SECURITY_DOMAIN` when that variable is set. An empty or invalid value makes the configuration invalid and does not fall back to the JSON file. When the variable is absent, the domain remains the `domain` field in the mounted JSON file. It is not copied from `DBMAP_HUB_ID`. Local Compose requires `SP_SECURITY_DOMAIN` for Hub and Observations, and both services must receive the same value. Both tracked Local Security files use the installation-neutral domain `local-01`. The installation domain is `SP_SECURITY_DOMAIN`, not a committed JSON value. `SP_SECURITY_SERVICE_ID` must match a participant `service`. Both Hub compositions use `hub`. Observations uses `observations`. The domain stays the security boundary. A domain is stored in that service's own database. Local discovery lists both `hub` and `observations`. Observations lists only itself. Regional does not set the variable and keeps domain `regional` with only `hub`.
- Regional enrollment is `POST /api/v1/local-hubs` and rejects a repeated Hub ID. A later Regional call to that Local Hub reads `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN`, with the Hub ID uppercased and hyphens turned into underscores. The Hub ID must match `[a-z0-9]+(?:-[a-z0-9]+)*`. The token must be that Local Hub's `DBMAP_REGIONAL_TOKEN`. This is separate from the credential returned by enrollment. Regional verifies the Local certificate with the CA mounted at `/certs/ca.crt`.
- A standalone Local Hub leaves `DBMAP_REGIONAL_TOKEN` and `REGIONAL_HUB_TOKEN` unset. The optional Security rows stay `absent`. Device Web-install, USB chip lookup, and the Regional connection check need `DBMAP_REGIONAL_TOKEN` set to a value different from the administrator and viewer tokens, plus the matching `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN` in `deployments/regional/.env`. For Hub id `hub-a` those names are `HUB_A_API_URL` and `HUB_A_API_TOKEN`, and the Regional identity file names the matching credential `regional.outbound.<hub-id>`. Enrollment returns a different secret. Put that secret in `REGIONAL_HUB_TOKEN`. Compose exposes it to the Hub as `DBMAP_REGIONAL_HUB_TOKEN` for `local.regional-outbound`. Recreate the Hub and Regional containers after changing either value or its generation and epoch. Inbound callbacks record a source address only through the trusted Nginx ingress. Outbound sync records use without a source address.
- Operations lists containers with its own `com.docker.compose.project` label, or `DBMAP_COMPOSE_PROJECT` when that value is set. It does not select a project named `dbmap` as a fallback.
- The firmware builder and `firmware-catalog` volume are in the same Compose project as the Hub whose Nginx proxies to `firmware-builder`.

`scripts/hub_device_admin.py` uses the selected Local installation's Compose file, environment file, project directory, and `COMPOSE_PROJECT_NAME`. Device data wipe is not available on Regional. `scripts/maintenance/reset-deployment.sh` reads `COMPOSE_PROJECT_NAME` from the selected installation and passes `--project-name`. An exported shell value does not redirect either command.

Local-02 is that second installation. Its configured Local and External profiles, and the difference between verified LAN TLS and unverified router forwarding, are in [Deployment](./deployment.md#firmware-connectivity-profiles). It is not enrolled with Regional. Its callback names, if enrollment is later approved, would be `HUB_B_API_URL` and `HUB_B_API_TOKEN`.

Local-01 runs as project `dbmap-local-01`. Regional runs as `dbmap-regional`. Each installation keeps its Hub ID in its own environment file. The tracked Local Security JSON keeps the neutral domain `local-01`; the installation domain is `SP_SECURITY_DOMAIN`. Regional callback variables are `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN`. Changing a hostname that is not already on the certificate requires a new leaf. Do not rotate the CA to do that.

Compose mounts `./${DBMAP_INSTALL_DIR:-.}/shared/<service>/certs` for `hub`, `web`, `observations`, `nginx`, `mosquitto`, `opa`, `operations`, and `firmware-builder`. Do not run `gen-mqtt-certs.sh` against a running installation to add one certificate name. That script creates a new key for every service. Reissue only the affected leaf with its existing key. The Local-01 runtime layout, the current Hub image, and the Operations certificate constraint are in [Deployment](./deployment.md#local-01-runtime).

### Security & Access

The administrator view shows credential inventory, observed use, policy evidence and collection status. For trusted source attribution, set `SP_SECURITY_TRUSTED_PROXY_IPS` in the Local Compose environment to the exact Nginx socket peer on the Hub network. Usage can still be recorded without an attributed client IP when the setting is empty.

Local-to-Regional CLI activity requires the optional authenticated Unix socket bridge. Provision a private mount accessible to the Local Hub and the CLI, configure `SP_SECURITY_OUTBOUND_SOCKET` for both processes, and install the SP wheel in the CLI environment. See [SP Security operations](./security-operations.md) for the mount and credential requirements, retention, coverage gaps, and rollback guidance.

## Host fail2ban (HTTPS API and MQTT)

`scripts/fail2ban.sh` manages host jails for every installation enabled in the root `.env`. It does not take an installation target. Local installations contribute their HTTPS port, MQTT port, Nginx access log, and Mosquitto log. Regional contributes its HTTPS port, its HTTP port, and `deployments/regional/shared/nginx/logs/access.log`. Regional does not run Mosquitto, so it adds no MQTT log. Detection stays the Nginx `/api/` authentication failure and the Mosquitto authentication failure. The ban covers every published port in that set, including Regional HTTP. An installation is omitted while its enablement flag is false. After **10** failures in **10 minutes**, the client is banned for **1 hour** on those ports. Private LAN ranges are ignored. A future HTTP-01 challenge uses Regional HTTP and does not itself match those authentication rules. A client that is already banned for authentication failures cannot complete that challenge until the ban expires. Let's Encrypt validators are not banned by a normal challenge request. The HTTP listener stays published. `dry-run` prints the plan and does not need root. `install` writes the jails, tests them with `fail2ban-client --test`, and reloads fail2ban only when that test succeeds. It also installs a root timer that writes `/run/dbmap/fail2ban-status.json` every 60 seconds. `status` and `status --json` read that file and do not need root. They do not open `/var/run/fail2ban/fail2ban.sock`. That socket stays root-only because it accepts administrative commands. `enable` and `disable` persist those jails. `start` and `stop` last until fail2ban reloads. An existing `sshd` jail is left unchanged. Log paths follow each installation's runtime directory.

The timer runs `/usr/bin/python3 /usr/local/lib/dbmap/fail2ban_status.py`. `install` copies that program, `fail2ban_host.py`, and `installation.py` to `/usr/local/lib/dbmap/`, and writes `/etc/systemd/system/dbmap-fail2ban-status.service`, `/etc/systemd/system/dbmap-fail2ban-status.timer`, and `/etc/tmpfiles.d/dbmap-fail2ban-status.conf`. Those files are root-owned. The timer does not execute the checkout. Running `install` again replaces the same files. A successful `install`, `enable`, `disable`, `start`, or `stop` also writes a new snapshot immediately.

The snapshot records the systemd state of `fail2ban.service` separately from whether the control socket answered. `status` reports:

| State | Meaning | Exit |
| --- | --- | --- |
| ok | The snapshot is newer than 120 seconds and the socket answered | 0 |
| stale | The snapshot is older than 120 seconds; the last jails are still shown | 0 |
| unavailable | A fresh snapshot says the socket did not answer | 0 |
| missing | `/run/dbmap/fail2ban-status.json` is not there | 1 |
| invalid | The file is not a readable snapshot | 1 |

```bash
./scripts/fail2ban.sh dry-run
./scripts/fail2ban.sh status
./scripts/fail2ban.sh status --json
sudo ./scripts/fail2ban.sh install
```

Confirm the plan lists `deployments/local-01/shared/nginx/logs/access.log`, `deployments/local-01/shared/mosquitto/logs/mosquitto.log`, and `deployments/regional/shared/nginx/logs/access.log`, and that it reports `ssh unchanged`. After `install`, `status` shows the `sshd` jail and a current collection time. Do not edit `/etc/fail2ban/jail.d/defaults-debian.conf`, and do not stop or disable the fail2ban service. That service also runs the SSH jail. Do not change the mode of the Fail2ban socket.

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

The Hub CLI tools read the address from the selected installation file. Read-only commands use `DBMAP_VIEWER_TOKEN`. Commands that change the installation use `DBMAP_ADMIN_TOKEN`. Optional `--hub-host`, `--hub-port`, `--base-path`, and `--ca` override the connection. A command that the selected installation does not provide names that installation and stops before calling the API.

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

The command uses that Local installation's Compose file and `COMPOSE_PROJECT_NAME`. A Regional target is rejected. A `COMPOSE_PROJECT_NAME` value exported in the shell does not select a different installation.

```bash
uv run python scripts/hub_device_admin.py wipe-device-data --yes
rm -f shared/simulator/sim-ear-*.json
```

To clear **observations only** (keep nodes and simulator files), use `clear` / `prune` — see [Ear simulator](./simulator.md#clear-observations-keep-sim-ears).

To remove a whole Local or Regional Compose project, including its database, broker state, and firmware volumes, use [Reset one deployment](#reset-one-deployment). That is a different operation from `wipe-device-data`.

## Reset one deployment

`scripts/maintenance/reset-deployment.sh` stops one Compose project and removes its containers, networks, and named volumes. `local` selects Local-01 while that is the only enabled Local installation. `local-02` selects Local-02 even while `LOCAL_02_ENABLED=false`. `regional` selects Regional. The project name is `COMPOSE_PROJECT_NAME` in that installation's environment file. The script runs Compose in a clean environment and passes `--project-name`. `scripts/dbmap-compose.sh` rejects `down -v`; this maintenance script is the volume-deletion path. Read the printed project name before adding `--yes`.

Local removal includes the default project, so `observations-data` is removed with it, and the `operations` and `firmware-build` profiles, so `operations-data` and `firmware-artifacts` are removed even when `.env` does not enable them. Regional removal removes `regional-data` and `regional-firmware`.

The script leaves `.env`, certificates, policy, identity files, and `shared/simulator/sim-ear-*.json` in place. After a Local reset, delete the simulator files before creating new `SIM-EAR-*` nodes.

```bash
scripts/maintenance/reset-deployment.sh local
scripts/maintenance/reset-deployment.sh local --yes
scripts/maintenance/reset-deployment.sh regional --yes
```

Without `--yes` the script prints the project and does not change Docker. Do not set `COMPOSE_PROJECT_NAME` on the current `dbmap` or `regional` checkout until that project's volumes have been removed.

## Remove and rebuild Local-02

These steps apply only to Local-02. Leave Local-01, Regional, the shared CA, and the enablement flags unchanged. Run every command from the repository root. Use `scripts/dbmap-compose.sh`. Do not run `docker compose` directly, and do not export `COMPOSE_PROJECT_NAME`.

Local-02 is project `dbmap-local-02`. Its environment file is `deployments/local-02/.env`. `DBMAP_INSTALL_DIR=deployments/local-02`. The catalog entry is `local-02` in `deploy/compose-targets.json`. The Compose file is the repository `compose.yaml`. Read the Hub ID, security domain, hostname, LAN address, and published ports from that environment file. The examples below use Hub ID `hub-b`, hostname `hub2.local`, HTTPS `8444`, and MQTT `8884`. The usual services are `hub`, `web`, `nginx`, `opa`, `mosquitto`, and `observations`. Leave `COMPOSE_PROFILES` unset when Operations and the firmware builder are not part of this installation.

The CA is `shared/trust/ca.crt` and `shared/ca/ca.key`. Do not delete those files, and do not pass `--rotate-ca`. Leaves and logs are under `deployments/local-02/shared/`. Named volumes are `dbmap-local-02_bootstrap-data`, `dbmap-local-02_mosquitto-data`, `dbmap-local-02_mqtt-telemetry`, `dbmap-local-02_observations-data`, and `dbmap-local-02_firmware-catalog`. The Hub database is `bootstrap-data`. Broker passwords and Dynamic Security state are `mosquitto-data`.

While `LOCAL_02_ENABLED` is false, `scripts/fail2ban.sh` does not watch that installation's published ports. Removing or rebuilding Local-02 does not change the host jails. Do not run `fail2ban.sh disable`, `stop`, or `systemctl stop fail2ban`. Those actions affect Local-01, Regional, or SSH.

Before either procedure, record the current containers and confirm the other projects:

```bash
./scripts/dbmap-compose.sh local-02 ps
./scripts/dbmap-compose.sh local-01 ps
./scripts/dbmap-compose.sh regional ps
```

Copy the environment file to a private directory before changing it. It contains the tokens and MQTT passwords. Do not print it, commit it, or source it into the shell.

```bash
mkdir -m 0700 -p "$HOME/dbmap-backups"
cp -a deployments/local-02/.env "$HOME/dbmap-backups/local-02.env"
chmod 600 "$HOME/dbmap-backups/local-02.env"
```

### Removal with retained data

This stops Local-02 and removes its containers and project networks. It keeps the named volumes, `deployments/local-02/.env`, and `deployments/local-02/shared/`. Devices, the Hub database, broker state, and the current leaves remain. Do not run `gen-mqtt-certs.sh`. That script creates a new key for every service.

`down` is not `down -v`. The wrapper rejects volume deletion.

```bash
./scripts/dbmap-compose.sh local-02 down
```

The command summary must name project `dbmap-local-02` and environment `deployments/local-02/.env`. If it names another project, stop.

Bring the same installation back without rebuilding images:

```bash
./scripts/dbmap-compose.sh local-02 up -d --no-build
```

Preflight must pass, and the command must not report a network or volume replacement. The six services above must return to `healthy`. Local-01 and Regional container IDs must be unchanged.

### Complete clean installation

This deletes the Local-02 database, broker state, telemetry, observations, and firmware catalog. It also replaces every Local-02 leaf key. Devices must be provisioned again. Regional enrollment is not configured for this Hub; do not edit Regional files to compensate. A new administrator token, viewer token, or `DBMAP_REGIONAL_TOKEN` will not match anything that still has the previous value.

Do not use `docker system prune`, `docker volume prune`, `docker network prune`, or `docker compose down -v`. Do not delete `shared/ca`, `shared/trust`, `deployments/local-01`, `deployments/regional`, or another project's volumes. `deployments/local-02/activation-backup-*` is a previous certificate backup. Leave it unless you have decided to discard that rollback copy.

Preview the reset. It must print `dbmap-local-02` and must not change Docker:

```bash
./scripts/maintenance/reset-deployment.sh local-02
```

Only then remove the volumes:

```bash
./scripts/maintenance/reset-deployment.sh local-02 --yes
```

The script must report that the named volumes for `dbmap-local-02` are gone. Confirm Local-01 and Regional volumes are still present:

```bash
docker volume ls --format '{{.Name}}' | grep -E 'dbmap-local-01_|dbmap-local-02_|dbmap-regional_'
```

Remove the Local-02 leaves and logs. This does not remove the shared CA. Nginx and Mosquitto create log files as container users, so the operator cannot unlink those files:

```bash
sudo rm -rf deployments/local-02/shared
```

Keep the copied environment file as `deployments/local-02/.env` when the Hub ID, domain, hostname, ports, LAN address, and public route must stay the same. `init-local-secrets.sh` refuses to overwrite that file. Restore it from the private copy if it was removed:

```bash
cp -a "$HOME/dbmap-backups/local-02.env" deployments/local-02/.env
chmod 600 deployments/local-02/.env
```

To generate new secrets instead, delete only the Local-02 environment file and run the initializer with the same LAN address. Then set the installation identity in that file before generating certificates. Example values for this second Local Hub are:

```bash
rm -f deployments/local-02/.env
./scripts/init-local-secrets.sh --target local-02 <lan-ipv4>
```

```text
COMPOSE_PROJECT_NAME=dbmap-local-02
DBMAP_HUB_ID=hub-b
SP_SECURITY_DOMAIN=hub-b
DBMAP_INSTALL_DIR=deployments/local-02
DBMAP_INSTALLATION_HOSTNAME=hub2.local
DBMAP_HTTPS_PORT=8444
DBMAP_MQTT_PUBLISH_PORT=8884
DBMAP_LOCAL_MQTT_HOST=<same LAN address>
DBMAP_LOCAL_MQTT_PORT=8884
DBMAP_OBSERVATIONS_MQTT_ENABLED=true
```

Copy `DBMAP_PUBLIC_API_URL`, `DBMAP_PUBLIC_API_HOST`, `DBMAP_PUBLIC_MQTT_HOST`, and `DBMAP_PUBLIC_MQTT_PORT` from the private copy when the external route is still required. Leave them empty for a LAN-only installation. Leave `COMPOSE_PROFILES` unset. Leave `DBMAP_REGIONAL_TOKEN` and `REGIONAL_HUB_TOKEN` unset unless Regional enrollment has been approved separately. Keep the file mode `600`.

Generate leaves with the existing CA. Do not pass `--rotate-ca`. Run this only after the Local-02 containers are gone:

```bash
./scripts/gen-mqtt-certs.sh --target local-02
```

The script must say it is using the existing CA. It writes new keys under `deployments/local-02/shared/<service>/certs/`.

Before building, add a second tag to each image this project builds and addresses by name. The next build moves that tag. Hub, Web, and Mosquitto are those images. OPA is the shared public image `openpolicyagent/opa:1.21.1` and is not retagged.

```bash
docker tag dbmap-local-02-hub:latest dbmap-local-02-hub:previous
docker tag dbmap-local-02-web:local dbmap-local-02-web:previous
docker tag dbmap-local-02-mosquitto:local dbmap-local-02-mosquitto:previous
./scripts/dbmap-compose.sh local-02 up -d --build
```

The summary must name project `dbmap-local-02`. The build must create `dbmap-local-02-hub:latest` and `dbmap-local-02-web:local`, not a Local-01 tag. Preflight must pass without a volume or network replacement.

### Verification

All six Local-02 services must be `healthy`:

```bash
./scripts/dbmap-compose.sh local-02 ps
```

`GET /api/v1/hub/status` requires the administrator bearer token. A request without it returns HTTP 401. `hub_summary.py` reads the token from the installation file. Place `--target` before the command:

```bash
uv run python scripts/hub_summary.py --target local-02 list
```

The summary must show the Hub ID from `deployments/local-02/.env` and Mosquitto online. A clean installation has no registered devices. Do not put the administrator token on the command line.

Confirm the other installations are still healthy:

```bash
./scripts/dbmap-compose.sh local-01 ps
./scripts/dbmap-compose.sh regional ps
```

Confirm fail2ban still ignores Local-02 and still protects SSH:

```bash
./scripts/fail2ban.sh dry-run
./scripts/fail2ban.sh status
```

The plan must list Local-01 ports `8443` and `8883` and the Regional HTTPS and HTTP ports. It must not list `8444` or `8884`. It must report `ssh unchanged`. `status` reads the host snapshot and must show the `sshd` jail. It does not need root. A missing snapshot means the collector from `sudo ./scripts/fail2ban.sh install` has not run.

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
