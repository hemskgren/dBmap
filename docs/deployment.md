# Deployment

Use `scripts/dbmap-compose.sh` for every Compose operation that creates, updates, or inspects a dBmap installation. The target is required. The script selects the Compose project, Compose file, and environment file from the repository, independent of the current directory.

Changing directory does not select a deployment. Variables already exported in the shell, including `COMPOSE_PROJECT_NAME`, `COMPOSE_PROFILES`, `COMPOSE_FILE`, and `DBMAP_*`, are not passed to Docker.

Do not `source .env` before a deployment command. Certificate generation can read the environment file inside its own command when a variable is required; deployment does not need those variables in the parent shell.

## Identity

| Target | Role | Environment file | Compose file | Project and Hub ID |
| --- | --- | --- | --- | --- |
| `local-01` | local | `deployments/local-01/.env` | `compose.yaml` | `COMPOSE_PROJECT_NAME`, `DBMAP_HUB_ID` |
| `local-02` | local | `deployments/local-02/.env` | `compose.yaml` | `COMPOSE_PROJECT_NAME`, `DBMAP_HUB_ID` |
| `regional` | regional | `deployments/regional/.env` | `regional/compose.yaml` | `COMPOSE_PROJECT_NAME`, `REGIONAL_HUB_ID` |

The repository-root `.env` holds installation selection and shared tool configuration. Installation selection is `LOCAL_01_ENABLED`, `LOCAL_02_ENABLED`, and `REGIONAL_ENABLED`. Enabled means the target may be selected automatically. It does not mean the containers are running. An explicit target is accepted even when its flag is false. Shared tool configuration in that file includes Home Assistant audio control. It is independent of which installations are enabled. Hub credentials stay in the installation environment file.

`deploy/compose-targets.json` maps a target name to those files and to the Hub ID variable. The project name and Hub ID remain in the environment file. Add another target there when a new environment file exists. Application code does not need a change. Both Local targets use the same Compose file. Local-01 sets `DBMAP_INSTALL_DIR=deployments/local-01`, and Local-02 sets `DBMAP_INSTALL_DIR=deployments/local-02`. Each installation's leaves and service logs stay under that directory. Both use the CA in `shared/trust` and `shared/ca`.

Ownership of a running installation comes from Compose's own labels: `com.docker.compose.project`, `com.docker.compose.service`, `com.docker.compose.project.config_files`, and the project label on its volumes and networks. The Compose files do not add `io.dbmap.deployment.*` labels. Those labels change the Compose configuration hash. On an existing project, Docker Compose then tries to recreate networks and volumes, and a targeted `up` stops the other containers attached to that network.

A deployment may update a project whose containers already use the same Compose file and Hub ID. A different Compose file, role, instance, project, or Hub ID stops the deployment before Docker is asked to build or replace containers. Before `up`, the wrapper also reads Compose's dry-run plan. It refuses the deployment when that plan would remove or recreate a network or volume, or stop a container for a service that was not named in the command.

## Commands

```bash
./scripts/dbmap-compose.sh local-01 check
./scripts/dbmap-compose.sh regional check
./scripts/dbmap-compose.sh regional --dry-run up -d --build hub web
./scripts/dbmap-compose.sh regional up -d --build hub web
./scripts/dbmap-compose.sh local-01 ps
./scripts/dbmap-compose.sh local-01 logs -f hub
```

`check` prints the deployment summary and does not change Docker. `--dry-run` runs preflight and Compose's own dry-run. It does not create or replace containers, networks, or volumes. A `--build` dry-run can still execute the image build in Compose's dry-run mode. A failed preflight exits non-zero and does not run the mutating Compose command. `ps` and `logs` remain available when a deployment mismatch needs investigation. `down -v`, `down --volumes`, and `volume rm` are rejected. Volume removal stays in `scripts/maintenance/reset-deployment.sh`.

A mutating command prints the target, role, project, Hub ID, file paths, and service names. It does not print tokens or passwords. Arguments such as `--project-name`, `--env-file`, `--file`, and `--profile` are rejected so the command line cannot replace the validated identity.

## Initial installation

1. Create the environment file from `.env.example` or `regional/.env.example`. Set `COMPOSE_PROJECT_NAME` before the first start. Local-01 uses `dbmap-local-01`. Regional uses `dbmap-regional`.
2. Generate certificates with the existing certificate scripts. Pass the values those scripts require without leaving `COMPOSE_*` exported for a later command.
3. Run `./scripts/dbmap-compose.sh <target> check`.
4. Run `./scripts/dbmap-compose.sh <target> up -d --build`.

## Operator commands

Run these from any directory. Replace `local-01` with `regional` or another catalog target.

| Action | Command |
| --- | --- |
| Validate identity and ownership | `./scripts/dbmap-compose.sh local-01 check` |
| Preview an update | `./scripts/dbmap-compose.sh local-01 --dry-run up -d --build hub` |
| Build and start, or update named services | `./scripts/dbmap-compose.sh local-01 up -d --build hub` |
| Status | `./scripts/dbmap-compose.sh local-01 ps` |
| Logs | `./scripts/dbmap-compose.sh local-01 logs -f hub` |
| Stop one service | `./scripts/dbmap-compose.sh local-01 stop hub` |
| Start one service | `./scripts/dbmap-compose.sh local-01 start hub` |
| Restart one service | `./scripts/dbmap-compose.sh local-01 restart hub` |
| Stop the project and keep volumes | `./scripts/dbmap-compose.sh local-01 down` |
| Shell in a running service | `./scripts/dbmap-compose.sh local-01 exec hub sh` |

`stop`, `start`, `restart`, `exec`, `run`, and `cp` are passed through after preflight. Only `up` also runs the dry-run plan. The wrapper rejects `--project-name`, `--file`, `--env-file`, and `--profile`, so those flags cannot replace the target. `config` is rejected because it prints environment values. Use `check` instead.

## Preflight and dry-run protection

Preflight runs before `up` and the other mutating commands. It checks the requested target and role, the project name and Hub ID from that target's environment file, the Compose file path, existing containers for that project, volume and network ownership, published ports, and `dbmap-*` images already used by another project. The same project's own published ports are not conflicts. Missing custom labels are normal. A different Compose file, project, role, or Hub ID aborts before Docker is asked to build or replace containers.

`up` then asks Compose for a dry-run plan. The wrapper aborts before the real `up` when that plan would remove or recreate a network or volume, or stop or recreate a service that was not named on the command line. Naming `hub` may start its Compose dependencies when they are stopped. It must not recreate them. If Mosquitto or OPA would be recreated, name them explicitly or leave their service definition unchanged.

## Fresh installation

Local:

1. Copy `.env.example` to `deployments/local-01/.env`, or run `./scripts/init-local-secrets.sh --target local-01 <lan-ipv4>`. Set `COMPOSE_PROJECT_NAME=dbmap-local-01` and `DBMAP_HUB_ID` before the first start. Keep the file private. Do not put those values in the root enablement file.
2. Generate certificates in a subshell, as [Local deployment](./local-deployment.md) shows. Do not leave `COMPOSE_*` or `DBMAP_*` exported in the shell.
3. Set `SP_SECURITY_DOMAIN` in `.env` to this installation's domain. Hub and Observations use that same value. Leave both tracked Local Security files at domain `local-01`. Do not commit `.env`.
4. `./scripts/dbmap-compose.sh local-01 check`
5. `./scripts/dbmap-compose.sh local-01 up -d --build`

Regional:

1. Copy `regional/.env.example` to `deployments/regional/.env`. Set `COMPOSE_PROJECT_NAME=dbmap-regional` and `REGIONAL_HUB_ID`. The first `./scripts/dbmap-compose.sh regional check` creates `deployments/regional/sp-security.json` from `deploy/regional/sp-security.json` and the enabled Local Hub IDs. [Regional installation security](../deployments/regional/README.md) describes the peer variables and regeneration.
2. Generate Regional certificates with `regional/gen-certs.sh`.
3. `./scripts/dbmap-compose.sh regional check`
4. `./scripts/dbmap-compose.sh regional up -d --build`

There is no default target and no directory-name project. `deploy/compose-targets.json` is the catalog. Each entry names the role, environment file, Compose file, and Hub ID variable. The project name and Hub ID stay in the environment file.

## Targeted updates

Name only the services to update.

- Local `hub` depends on `mosquitto` being healthy and `opa` being started. `up -d --build hub` updates `hub` and starts those dependencies when they are stopped. It does not recreate `web`, `nginx`, `observations`, `operations`, or `firmware-builder`.
- Local `web` has no Compose dependencies. `up -d --build web` updates `web` only.
- Regional `hub` depends on `opa`. `nginx` depends on `hub` and `web`. `up -d --build hub` updates `hub` and starts `opa` when it is stopped. Update `web` with a separate command when the web image should change.

## Optional profiles

`operations` and `firmware-build` are Local Compose profiles. Put the ones this installation needs in `COMPOSE_PROFILES` in that target's environment file, comma-separated. The wrapper reads the file. It does not accept `--profile` from the command line, and it does not take profiles from the parent shell.

```bash
./scripts/dbmap-compose.sh local-01 up -d --build operations
./scripts/dbmap-compose.sh local-01 up -d --build firmware-builder nginx
```

Operations is the infrastructure monitor. It uses the `operations-data` volume and is not published on the host. The Local firmware builder uses the internal `firmware-private` network and retains artifacts in its `firmware-artifacts` volume. Leave the profile unset when that service should not run.

## Networks, volumes, and images

Local networks are `default`, internal `opa-private`, and internal `firmware-private`. Local volumes are `mosquitto-data`, `mqtt-telemetry`, `bootstrap-data`, `operations-data`, `firmware-catalog`, `firmware-artifacts`, and `observations-data`. Regional networks are `proxy`, `local-api-egress`, and internal `services`. Regional volumes are `regional-data` and `regional-firmware`. Compose prefixes every name with the project, for example `dbmap-local-01_bootstrap-data`.

Do not add custom labels to networks, volumes, or services to record deployment identity. Compose already labels them with the project, and extra labels change the configuration hash. The next `up` then tries to replace the network or volume. The Hub database is `bootstrap-data`. The Regional database is `regional-data`. Replacing either volume deletes that database.

The Local Web image tag is `${DBMAP_DEPLOYMENT_PROJECT}-web:local`, the same project prefix as `${DBMAP_DEPLOYMENT_PROJECT}-mosquitto:local`. A project named `dbmap-local-03` therefore builds `dbmap-local-03-web:local`. There is no shared `dbmap-web:local` default and no per-installation image override. Preflight still refuses a build when another project is already using the tag this project would build. Public images such as `openpolicyagent/opa:1.21.1` stay shared and are not project collisions.

## Data, backup, and reset

Normal `down` keeps named volumes. `down -v` is rejected. To copy a database, leave the volume in place and copy `/data/bootstrap.db` or `/data/regional.db` from the running container or a one-off container that mounts the same volume. Back up Regional `regional-data` before a Regional Hub update that migrates the database.

## Mosquitto 2.1.4

The Local broker image is `${DBMAP_DEPLOYMENT_PROJECT}-mosquitto:local`. Compose builds it from `packages/sp-mqtt-telemetry`. Both stages use the pinned `eclipse-mosquitto:2.1.4-alpine` digest, and the build context is that package only. The final image adds `/opt/sp-mqtt-telemetry.so` and leaves the official entrypoint user, Dynamic Security plugin, and persistence paths unchanged. Docker Hub does not publish an untagged `2.1.4` image. The base image is Alpine 3.24. Official manifests exist for `linux/amd64`, `linux/arm64`, `linux/arm/v6`, `linux/386`, `linux/ppc64le`, and `linux/s390x`. This deployment selects `linux/amd64`. A clean installation builds this image from source. It does not require a shared library compiled on the host. The activation command, including the Web image, is in [MQTT authentication telemetry](./architecture/security-mqtt.md).

2.1.3 is the critical security release. 2.1.4 keeps those fixes and restores legacy SHA-512 password verification, which 2.1.3 rejected. The running broker is the pinned 2.1.2 Alpine image. Its Dynamic Security file and Mosquitto persistence stay in the `mosquitto-data` volume. An upgrade does not reprovision devices or rotate MQTT passwords.

This configuration does not open a WebSocket listener, does not use the PROXY protocol, and does not set a will-delay interval in device firmware. The fixes that apply directly are the dynamic-security crash after a role is removed, the incoming and outgoing `max_packet_size` checks at the configured 16,384-byte limit, and the password verifier used by existing `$7$` PBKDF2-SHA-512 client hashes. The WebSocket memory-safety fix is in the same binary even though this listener does not exercise it.

Before replacing the container, stop the broker and copy `/mosquitto/data` from the `mosquitto-data` volume. That directory contains `dynamic-security.json`, the persistence file, and the TLS material the entrypoint stages there. Keep the copy private. Host certificates under that installation's `shared/mosquitto/certs` directory stay on the host and are not replaced. For Local-01 that directory is `deployments/local-01/shared/mosquitto/certs`.

```bash
./scripts/dbmap-compose.sh local-01 --dry-run up -d mosquitto
./scripts/dbmap-compose.sh local-01 stop mosquitto
mkdir -m 0700 -p "$HOME/dbmap-backups"
./scripts/dbmap-compose.sh local-01 run --rm --no-deps --entrypoint /bin/sh mosquitto \
  -c 'tar -C /mosquitto/data -cf - .' > "$HOME/dbmap-backups/mosquitto-before-2.1.4.tar"
./scripts/dbmap-compose.sh local-01 up -d mosquitto
```

`$HOME/dbmap-backups` is mode `0700`. The archive contains broker state, so keep it private. The `run` command mounts the existing volume and does not delete it.

The broker log file is mode `640`. Mosquitto 2.1.4 warns that a world-readable log file will be refused by a later release, and the entrypoint no longer leaves that file mode `644`.

The dry run must report a recreate of the Mosquitto container only. It must not replace a network, a volume, or another service. `up -d mosquitto` keeps the volume, the certificates, and the device passwords. The Hub container is not recreated. Its broker session drops while Mosquitto restarts and the existing Hub listener connects again. Confirm `GET /api/v1/hub/components/mosquitto/details` reports the broker online and version `mosquitto version 2.1.4`, then confirm a device publishes and receives Desired state without a new provision.

Rollback uses the previous pinned image, `eclipse-mosquitto:2.1.2-alpine@sha256:38c0da4f2ef84284d47b3b3eeea1cb3bdeabe81ee10caf0cd5c5ff61ee3ea408`, with the same volume. Do not roll back to the floating `2.1.2-alpine` tag. Docker Hub rebuilt that tag on 2026-11-06 with a different digest. Restore the volume copy only if the upgraded broker has rewritten state that the previous image cannot open. A disposable upgrade of a 2.1.2 Dynamic Security file to 2.1.4, including a return to that 2.1.2 image, kept the original client hash and password.

Before rebuilding the Local Hub for the Sensor Platform device-monitor and lifecycle change, stop the Hub writer and take a SQLite backup of `/data/bootstrap.db` with the backup API. The same procedure is written out in [Monitoring history recovery](./monitoring-history-recovery.md). The Hub start then adds the gap table and checkpoint columns and widens the sample availability check. Those steps copy or alter schema only. They do not delete device or monitoring rows. An older Hub image can still open the database. It ignores shared Hub gaps, so availability percentages from that older image are not reliable. See [Health and availability](./health-and-availability.md). Rebuild the Local Hub image so it installs `sp-security`, `sp-device-monitor`, and `sp-device-management`. Rebuild the Regional Hub image for the lifecycle proxy. Regional does not run the device monitor.

`scripts/maintenance/reset-deployment.sh local --yes` or `regional --yes` is the intentional destructive reset. It stops that one project and removes its containers, networks, and named volumes. It runs Compose in a clean environment. Without `--yes` it prints the project and changes nothing. Certificates, `.env`, and `deploy/*/sp-security.json` stay on the host. This is not the update path.

## Routes and integration

A device's public call-home route is Local Hub configuration: `DBMAP_PUBLIC_API_URL` and `DBMAP_PUBLIC_MQTT_*`. Regional reads it from `GET /api/v1/regional/integration` as `external_device_route`. That route is not typed into the Regional UI and is not derived from the Hub-to-Hub API URL.

Hub-to-Hub integration is separate. Regional stores `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN` for the Local Hub API. Enrollment and device sync use that API. A community registration fetches the live device route from the Local Hub before it creates a device.

## Multiple Local Hubs

One application tree and one Local Compose file serve every Local target. Each installation has its own catalog entry, environment file, Hub ID, security domain, project name, published ports, volumes, and networks. When `LOCAL_02_ENABLED` is false, tools do not select Local-02 unless the command names `--target local-02`. A later `local-03` is another catalog entry with project `dbmap-local-03`. Application code does not need a change. The Compose file stays at the repository root because its build contexts are relative to that directory.

Current limitations: no automatic certificate or security-domain setup for an additional Hub. A second checkout with its own catalog remains valid. Direct `docker compose` is not isolated. The wrapper is the supported interface. Removing and rebuilding Local-02 is in [Local deployment](./local-deployment.md#remove-and-rebuild-local-02).

## Firmware connectivity profiles

USB provisioning writes `hub_url` and `mqtt_profile`. `POST /api/v1/provision` then replaces the MQTT host, port, and credentials. It does not replace `hub_url`. The Local profile is `https://{DBMAP_LOCAL_MQTT_HOST}:{DBMAP_HTTPS_PORT}{DBMAP_PUBLIC_BASE_PATH}` and `DBMAP_LOCAL_MQTT_HOST`:`DBMAP_LOCAL_MQTT_PORT` with TLS. The External profile is `DBMAP_PUBLIC_API_URL` exactly, plus `DBMAP_PUBLIC_MQTT_HOST` and `DBMAP_PUBLIC_MQTT_PORT` with TLS. An empty public URL hides External and rejects `mqtt_profile=external`.

| Profile | Local-01 | Local-02 |
| --- | --- | --- |
| Local HTTPS | `https://192.0.2.10:8443` | `https://192.0.2.10:8444` |
| Local MQTT | `192.0.2.10:8883` | `192.0.2.10:8884` |
| External HTTPS | `https://hub.my-public-name.com:8443` | `https://hub.my-public-name.com:8444` |
| External MQTT | `mqtt.my-public-name.com:8883` | `mqtt.my-public-name.com:8884` |
| Installation hostname | `hub.local` | `hub2.local` |

The public HTTPS hostname and the public MQTT hostname are independent. An empty public URL and an empty public MQTT host leave the installation LAN-only: External is hidden, and an omitted firmware `mqtt_profile` uses the Local MQTT endpoint. A TLS check to the LAN address does not show that a router forwards the published ports. Router forwarding is not configured by this repository.

## Local runtime directories

Each Local installation stores service certificates and logs under `deployments/<name>/shared/`. `DBMAP_INSTALL_DIR` selects that directory. Local-01 uses `deployments/local-01`. The shared CA stays in `shared/trust` and `shared/ca`. `shared/simulator` and `shared/results` stay at the repository root.

The Hub reads `DBMAP_PUBLIC_API_URL`. A Hub image from before that name reads `DBMAP_PUBLIC_HUB_URL` and does not read `DBMAP_PUBLIC_API_URL`.

The Web image tag is `${DBMAP_DEPLOYMENT_PROJECT}-web:local`. Compose does not select a shared `dbmap-web:local` tag.

Operations probes the gateway by the internal name `nginx` on `DBMAP_HTTPS_PORT`. `scripts/gen-mqtt-certs.sh` includes `DNS:nginx` on the Nginx leaf. A leaf issued before that name was added does not match the current probe until it is reissued with the same key. Do not rotate the CA for that reissue. The Mosquitto certificate does not need `DNS:nginx`.

## Rolling back one Local installation

Roll back only the services recreated for that installation. Leave the other installations running. Do not delete volumes.

Before building a replacement Hub or Operations image, add a second tag to the running image. The next build moves `:latest` and would otherwise leave the previous image without a name. Do not point `dbmap-web:local` at another image, and do not use it as the name of a new Web build. Compose selects `${DBMAP_DEPLOYMENT_PROJECT}-web:local`.

A rollback to a Hub image from before `DBMAP_PUBLIC_API_URL` has to supply the previous variable again:

| Previous process variable | Current file and Compose name |
| --- | --- |
| `DBMAP_PUBLIC_HUB_URL` | `DBMAP_PUBLIC_API_URL` |
| `DBMAP_NGINX_PROBE_PORT` | `DBMAP_HTTPS_PORT` |
| `DBMAP_NGINX_PROBE_NAME` | removed; the probe host is `nginx` |

The old Hub image does not read `DBMAP_PUBLIC_API_URL`. Starting it with only the current names drops the External route. The old Operations image verifies TLS as `DBMAP_NGINX_PROBE_NAME`.

## Another Local Hub

Use a separate environment file and Compose project. Do not reuse `dbmap-local-01` or its published ports.

1. Run `./scripts/init-local-secrets.sh --target <name> <lan-ipv4>`, or copy `.env.example` to the catalog path. The generator writes the LAN address and secrets only. Set the Hub ID, security domain, Compose project, installation hostname, ports, and any public route in that file. Leave the public API and public MQTT values empty for a LAN-only installation.
2. Set `COMPOSE_PROJECT_NAME` to `dbmap-local-03` for the next installation, with a distinct Hub ID and published ports. The Web image becomes `dbmap-local-03-web:local` from that project name.
3. Add the catalog entry in `deploy/compose-targets.json` pointing at that environment file and `compose.yaml`.
4. Generate that installation's leaf certificates with the shared CA and run `./scripts/dbmap-compose.sh <name> check` before `up`.

A second checkout remains valid as well. Point its target at that checkout's own environment file and Compose file. Its Web image follows that checkout's Compose project name. Preflight stops it from building a tag another running project already uses.

## External device route rollout

This order is manual. The deployment wrapper does not perform it.

1. Update the Local Hub so `GET /api/v1/regional/integration` returns `external_device_route`.
2. Verify that integration response from Regional's configured API URL.
3. Back up the Regional SQLite database in the `regional-data` volume.
4. Update Regional `hub` and `web`.
5. Verify the Regional database migration.
6. Verify route discovery and a community registration.

Back up before the Regional migration with a copy of `/data/regional.db` from the Regional `regional-data` volume. Do not use `docker compose down -v`.

## Recovery after a cross-project deployment

If Regional services were created inside a Local project, restore the Local services from the Local Compose file and project name, then remove only the unused Regional resources that were created under that Local project. Confirm each volume and network by its Compose labels, creation time, and whether any container still mounts or joins it. Back up a volume that contains a database before removing it. Do not use `docker system prune`, `docker volume prune`, `docker network prune`, or `docker compose down -v`.

The supported wrapper prevents that mix-up by ignoring inherited project names and by refusing to continue when the selected project already contains containers from the other Compose file.

## Direct Compose use

`scripts/dbmap-compose.sh` applies its checks before it asks Docker to build or replace anything. The Compose files require `DBMAP_DEPLOYMENT_PROJECT`. A direct command such as `docker compose up -d --build hub web` fails during interpolation when that variable is absent, so it does not get as far as creating containers in the incident that only exported `COMPOSE_PROJECT_NAME` and `COMPOSE_PROFILES`. The dry-run guard runs only through the wrapper. Direct Compose does not perform it.

That is not complete isolation. Docker Compose lets an exported `COMPOSE_PROJECT_NAME` override the project name, and a shell variable overrides the environment file. An operator who bypasses the wrapper and supplies both a project name and matching deployment variables can still target the wrong project. A container startup check would run only after Compose had already replaced a container, so the Compose files do not claim that protection. Use the wrapper for every deployment.
