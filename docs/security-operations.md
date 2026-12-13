# SP Security operations

SP Security on the running Hubs follows [SP Security](architecture/security.md), [ADR 0001](adr/0001-sensor-platform-architecture.md), and [ADR 0004](adr/0004-sensor-platform-server-architecture.md). The **Security & Access** tab and `GET /api/v1/security/…` use the existing administrator authentication and authorization. This inventory is read-only. Each deployment owns its storage, trust roots and policy authority. Audit rows are described in [Audit](architecture/security-audit.md).

## Configure trusted ingress

The shipped Compose entry points capture the original socket peer before forwarding headers are applied to legacy request logging. Nginx overwrites `X-Forwarded-For` with the single client address it observed. A forwarded address is recorded only when that socket peer is an exact trusted ingress address and the header contains one address. Several forwarded values, a subnet, or a header from any other peer are ignored.

Local and Regional Compose set `SP_SECURITY_TRUSTED_PROXY_HOSTS` to `nginx`, the Compose service name of that deployment's Nginx. The Hub resolves the name when it handles a request and trusts only the addresses returned for that name. Recreating Nginx does not require a new image or a hand-copied container address. `SP_SECURITY_TRUSTED_PROXY_IPS` remains available for an ingress whose name is not `nginx`; list exact addresses, not a subnet or client addresses. Leave both unset only when this process has no trusted ingress. Successful authorized use is still recorded, and Security & Access then shows source attribution as unavailable rather than as an empty history.

An administrator can inspect the intended Nginx container with the deployment's normal Docker tooling. Use only the address on the shared network. For example, given the correct Compose file and environment:

```sh
nginx_id=$(./scripts/dbmap-compose.sh local-01 ps -q nginx)
docker inspect --format '{{range $name, $network := .NetworkSettings.Networks}}{{println $name $network.IPAddress}}{{end}}' "$nginx_id"
```

Use `regional` instead of `local-01` for the Regional Nginx. See [Deployment](./deployment.md).

Use a stable ingress address where feasible. If Nginx is recreated and its address changes, verify its new address and update the Hub setting through the normal configuration procedure. Retire stale trust entries before another container can reuse the address. Keep the Hub backend private. This setting governs source attribution. It does not enforce access conditions or client IP allowlists.

Set the variable in the root Compose environment for Local and in the separate Regional Compose environment for Regional. Each deployment verifies its own Nginx peer. Do not share trust entries merely because both deployments run on the same host.

## Coverage and outbound activity

| Source | Coverage |
| --- | --- |
| Local inbound | Configured administrator, viewer and optional Regional integration credentials on their instrumented Hub routes, device bootstrap and device HTTP credentials. |
| Regional inbound | Password login, API sessions, and the enrollment credential Regional issues for each Local Hub. |
| Regional outbound | Optional per-Hub API credentials named in the Regional identity file. Successful Local API calls update that credential and do not record a source address. |
| Local outbound | The sync CLI can report successful Regional use of `DBMAP_REGIONAL_HUB_TOKEN` through a local authenticated Unix datagram bridge. See below. The event has no source address. |
| MQTT | With `SP_MQTT_TELEMETRY_DIR` unset, the Local Hub collector does not measure broker activity. When set, it records authentication for Hub-issued MQTT credentials and denials the broker delivers. `service_id` stays `hub`. The running broker is not loaded by this documentation. See [MQTT credential visibility](architecture/security-mqtt.md). |
| Observations | Its own SecurityHost on `observations.db`, including inbound administrator and viewer credentials. Usage is not sent to the Hub collector. When its report subscription succeeds, it records use of its own broker credential. It does not collect broker authentication telemetry. |
| Operations | Operations does not host a Security collector. |

For Local outbound coverage, make a private runtime directory available to the Hub container and the sync CLI with a bind mount or an equivalent private mount. Use a directory accessible only to the intended Hub and CLI accounts. Configure `SP_SECURITY_OUTBOUND_SOCKET` in the Hub with the socket path **inside the container**. For the CLI set the same variable to the corresponding host-side socket path and install the verified SP Security wheel in the interpreter environment used by `scripts/hub_regional_sync.py`. The Hub's configured outbound Regional credential and the CLI's existing `REGIONAL_HUB_TOKEN` must match. Keep the socket off shared networks and out of publicly writable directories. The bridge sends a proof of possession, with no token or source IP in the event. If unconfigured, the CLI can still synchronize and Local shows outbound tracking as unavailable. The bridge has its own socket lifecycle. In a multiworker Hub, only the worker that binds the bridge reports it as available. If an unclean exit leaves that socket path behind, restore the bridge through a controlled Hub restart after confirming no listener owns the path.

Inbound IPs represent the address observed at trusted ingress and can identify a NAT or upstream proxy. Outbound records show successful use and no inbound source history. Unknown legacy lifecycle dates remain unknown. A credential with available tracking and no recorded use during the observed interval is distinct from a credential with unavailable tracking. Events discarded before persistence cannot be reconstructed from the inventory.

## Collection, retention and failures

One process owns the collector for each file-backed SQLite database. Its peers use an authenticated local datagram socket and forward into bounded queues. All workers for that database must share its parent directory on a filesystem that supports POSIX advisory locks and Unix sockets. The database directory and its Security runtime files contain sensitive metadata. Keep them private and avoid manually removing the lock, socket or status files while a Hub process is running.

The defaults are a 10-second flush interval, a 4,096-event queue capacity, a 15-second relay retry window and a 30-second storage retry window. A short SQLite lock can delay a batch and its retry is idempotent. Sustained overload can exhaust the queue or retry window. **Security & Access** reports unavailable storage, observed drops and partial coverage. An unclean owner handoff can leave a continuity gap with an unknown number of unpersisted events. Worker-drop counters apply to the worker serving the request. A successful business response remains valid if telemetry is lost.

Each credential retains up to five trusted IP records, evicting the least recently used address. IP records and last-success summaries expire after 30 days without use. Audit retains rows for 30 days. It also keeps at most 45,000 authentication and authorization denial rows and 5,000 credential and policy rows. Denial eviction does not remove credential or policy rows. Retention runs with the collector, and SQLite may reuse freed pages without shrinking its file. The API and Web UI exclude plaintext secrets, hashes, token digests and private comparison material.

## Active policy evidence

The **Active policy source** view compares a fingerprint computed from the relevant Rego modules currently loaded by the configured OPA with the fingerprint associated with the Hub's checked-in descriptions. A match verifies those loaded module sources. An unavailable or differing source is shown explicitly. External policy data and broader runtime state are outside this fingerprint. The view has no effect on authorization decisions.

## Upgrade and rollback

1. Use the deployment's normal backup procedure to capture a consistent copy of the Hub database and retain the prior images before upgrading. Preserve the database with the appropriate access controls because it contains credential and source IP metadata.
2. Build the Hub and Web images with Compose and a builder that supports the named `sp_packages` context. Upgrade through the usual deployment procedure. The Hub creates additive Security tables at startup in its existing database. Existing credential verifiers, administrative workflows and policy authority remain in their existing services.
3. Verify administrator access, ordinary application operations, collector status and the expected tracking coverage. Verify source IP attribution before relying on the recorded values.
4. To roll back, stop the upgraded image and restore the prior Hub and Web images through the existing deployment procedure. The prior Hub skips the additive tables and leaves collected rows intact. Collection pauses until the SP-enabled image is restored. Restoring a pre-upgrade database also discards data written after the backup, including Security history. Preserve the database as a unit because its Security key is needed to keep credential IDs consistent.

The [acceptance notes](../tests/sp_security/README.md) record the isolated migration, rollback and workload checks. Longer-running results describe the tested fixtures only.

## Installation kinds

These four procedures are different. A new installation and a development rebuild start from empty application databases. A database-only reset keeps broker, firmware, and certificate state. An upgrade keeps the database and accepts a visibility cutover when the configured identity file is first loaded.

| Procedure | Application database | Broker and firmware volumes | Identity file |
| --- | --- | --- | --- |
| Completely new installation | Empty | Empty | Loaded before the first Hub start |
| Rebuild a development environment from scratch | Removed with the Compose project volumes | Removed with those volumes | Loaded before the first Hub start |
| Database-only reset | Replaced | Kept | Already loaded; bindings are created again and are not historical verification |
| Existing installation upgrade | Kept | Kept | First load changes displayed env-credential ids; older MAC rows remain until retention |

The checked-in files are [deploy/local/sp-security.json](../deploy/local/sp-security.json), [deploy/local/observations-security.json](../deploy/local/observations-security.json), and [deploy/regional/sp-security.json](../deploy/regional/sp-security.json). Compose mounts the Hub file on Hub and the Observations file on Observations, and sets `SP_SECURITY_CONFIG` and `SP_SECURITY_SERVICE_ID` before the process starts. Both Hub compositions set that service to `hub`. Observations sets it to `observations`. An existing Regional database rewrites audit rows stored as `regional` to `hub` on the next Hub start. Every affected aggregate key is checked first, and the transaction rolls back if one does not match. Usage, credential ids, and the domain stay as they are. The schema sample is [sp-security.example.json](../packages/sp-security/sp-security.example.json). The file names env vars. It does not contain secret values. Edit generation and epoch in a copy you mount, or in these files before the first start, when this deployment's identities should differ from the sample.

`generation` and `epoch` together name one credential generation. Epoch values are unique in the file. A service refuses a later pair that reuses either a stored generation number or a stored epoch for that credential. The state is `unavailable`, no new binding row is written, and the log names only the generation and epoch. Sign-in still uses the normal verifier. A rotation assigns a new generation and a new epoch, then recreates the container. An image rebuild is not required. Rollback is the previous generation, the previous epoch, and the same secret.

| State | Meaning |
| --- | --- |
| `initialized` | This database had no binding for that generation and epoch. The new row does not prove what the secret was before this database existed. |
| `established` | A later start of this service found the same secret as the binding already stored here. `established_at` remains the time that generation was first bound in this database. |
| `mismatch` | The secret changed while the generation and epoch stayed the same. Usage is not added to that generation. |
| `unavailable` | A required env var is missing, two required credentials resolved to the same secret, or the generation or epoch reuses an earlier identity for that credential. |
| `absent` | An optional credential is listed and its env var is empty. No binding row is written and the credential is not active. |
| `disabled` | An optional credential is set to the same secret as another configured credential. The process still starts. The other credential keeps its own binding. The log and Overview `configuration_detail` name the env vars and not the secret. |
| configured, not yet used | The env var is set, the binding is `initialized` or `established`, and `usage_state` is `not_observed`. |

The service keeps the current configured generation and up to 20 older bindings per credential. A pruned generation can only be initialized again. That is not verification of the deleted binding. Usage and IP rows still expire after 30 days without use.

Usage from two services is not added together. Overview and telemetry report `correlation: unverified`. Matching ids, generations, and epochs are not evidence that the secrets are the same. No alignment tag is published. A partial rollout, where one service has a new generation and another still has the previous one, stays visible per service.

`GET /api/v1/security/telemetry` lists this service's usage, including older rows, with the same administrator authorization as the other Security routes. Each service authorizes its own reads. OPA allows `security.read` for an authenticated administrator; viewers and members remain denied. The existing admin rule is unchanged.

Policy evaluation failures are audit kind `policy` / `unavailable` and increment `policy_unavailable_since_start`. Authentication failures and authorization denials are separate aggregates. A row keeps the event time, operation, reason, and trusted source when those are known. A failed authentication does not name a principal. Addresses that exceed the 32-source window are counted as additional sources. Rows written before this aggregate have context `legacy` and source state `unavailable`. Other HTTP 503 responses are not included. See [Audit](architecture/security-audit.md).

Overview lists every configured participant. It shows the domain, the participant count, and the Web bundle revision once. Each participant shows its own identity, versions, contract, configuration, collection, and last flush. Broker fields appear only for the participant that supplied them. A participant that does not answer stays listed as unavailable, unauthorized, or unsupported, and the others remain. When several participants are configured, Services adds that usage detail. One participant keeps the other tabs as they are.

### Completely new installation

Local, from the repository root:

1. Generate secrets with `scripts/init-local-secrets.sh <hub-lan-ipv4>`. That creates `.env` and refuses to overwrite an existing file. Keep it private.
2. Generate TLS with the documented Local certificate procedure. The Compose file mounts `shared/` certificates and `policy/` read-only. Those paths are deployment inputs.
3. Confirm `deploy/local/sp-security.json` names `DBMAP_ADMIN_TOKEN` and `DBMAP_VIEWER_TOKEN`. The optional rows `local.regional-inbound` (`DBMAP_REGIONAL_TOKEN`) and `local.regional-outbound` (`DBMAP_REGIONAL_HUB_TOKEN`, fed from `REGIONAL_HUB_TOKEN`) stay in the file. Leave those env vars unset for a standalone Local Hub. They appear as `absent` and do not block startup. Set them only for Regional integration, using values different from the administrator and viewer tokens. Give a changed secret a new generation and a new epoch, then recreate the Hub container.
4. Start with `./scripts/dbmap-compose.sh local-01 up --build -d`. The Hub creates `bootstrap.db` in the `bootstrap-data` volume and initializes DynSec in `mosquitto-data`. OPA loads `policy/authz.rego`, including `security.read`. See [Deployment](./deployment.md).
5. Sign in to Security & Access with the administrator token. Overview should show `configuration_status: ready`, domain `local-01`, service `hub`, and binding `initialized` for `local.admin` and `local.viewer`. Open the administrator credential. Lifecycle shows Established as the time this database first bound that generation and epoch. Created stays unknown because the identity file does not record when the secret was created. A later start with the same secret keeps Established and changes the binding to `established`. After a successful request through Nginx, Source attribution is `recorded` and Recent source IP addresses lists that client address, up to five unique addresses, with the last use of each. A credential with successful use and no trusted ingress shows Source attribution `unavailable` and keeps the source section visible. A credential with no successful use shows `not_observed`.
6. Provision devices through the existing node API. The Hub writes device credentials into the new database and DynSec. Desired State uses the same node routes as before.
7. For Regional, follow [regional/README.md](../regional/README.md): copy `regional/.env.example` to `deployments/regional/.env`, set distinct bootstrap passwords, run `regional/gen-certs.sh`, then `./scripts/dbmap-compose.sh regional up --build -d`. The deployment wrapper creates `deployments/regional/sp-security.json` from `deploy/regional/sp-security.json` and the enabled Local Hub IDs when the file is absent. See [Regional installation security](../deployments/regional/README.md). Compose mounts that file. The bootstrap admin user id is `regional.bootstrap.admin` only on that first insert. A password account shows Created from that account row. The optional outbound credential reads `<HUB_ID>_API_TOKEN`. Leave it unset until that Hub should receive callbacks. Enroll the Local Hub with the Regional local-hub API and the Local administrator token. Enrollment creates the inbound credential `regional.inbound.<hub-id>` at generation 1. It does not copy that secret into the identity file and it does not merge Security usage. Recreate the Regional container after changing the identity file or an API token. Rotation of the enrollment credential assigns the next generation and epoch. Created remains the persisted credential-created event, and Rotated is the persisted credential-rotated event. When the creation event is no longer stored, Created is unknown.

### Rebuild a development environment from scratch

Use this when the current Local and Regional installations are disposable development state. Do not copy `bootstrap.db` or `regional.db`.

1. Stop the Compose project you intend to replace with `scripts/maintenance/reset-deployment.sh local --yes` or `scripts/maintenance/reset-deployment.sh regional --yes`. The project name comes from `COMPOSE_PROJECT_NAME` in that deployment's environment file. The script removes that project's `bootstrap-data`, `mosquitto-data`, `firmware-catalog`, `firmware-artifacts`, `operations-data`, and `observations-data` volumes, or the Regional `regional-data` and `regional-firmware` volumes. It leaves `.env`, TLS, Rego, and the identity files in place. See [Deployment](./deployment.md).
2. Start the projects again with the commands in the new-installation steps. DynSec, device rows, sessions, and enrolled Hubs are created again. They are not recovered from the deleted volumes.
3. Provision devices and enroll the Local Hub again. Confirm Security bindings are `initialized`, then `established` after a container restart that does not change the secret.

### Database-only reset

Replacing `bootstrap.db` or `regional.db` removes application rows and Security telemetry, audit, bindings, and the per-database MAC key. It does not remove `.env`, Compose, TLS, Rego, the identity file, or the firmware catalog and Mosquitto DynSec volumes.

After a Local database reset, devices and their credentials must be provisioned again. DynSec accounts that were left in place still need that provisioning before devices can connect. After a Regional database reset, bootstrap users are created again from `REGIONAL_BOOTSTRAP_*`. A configured bootstrap principal id is used only when that username is inserted and the id is not already taken. Sessions are gone. Enrolled Hubs and synchronized devices are gone and must be enrolled again.

The first start after the reset reports `initialized`. That means this database has a new binding for the secret currently in the environment. It does not verify any secret that was in the deleted database. A peer service with another secret also reports `initialized` on its own database. The two rows are not evidence the secrets match. `correlation` remains `unverified`.

### Existing installation upgrade

Build the Hub and Web images with Compose. Recreating the Hub container loads the mounted identity file. Env-backed credentials are then shown under the configured ids. Older MAC-based rows stay until normal retention removes them. Authentication and OPA decisions do not change. Database-backed users, sessions, enrolled Hubs, and device credentials keep their current ids.

Recreate the container after an env or identity-file change. Do not rebuild the image only to rotate a credential. A rotation needs a new generation and a new epoch in the file, the new secret in the environment, and a container recreate. Reusing the previous epoch with the new generation is rejected and does not replace the stored binding.

If `SP_SECURITY_CONFIG` is removed before startup, the process keeps the MAC identity path. That path remains for a deployment that has not adopted the file. It is not a repair tool for a database that already has configured bindings.
