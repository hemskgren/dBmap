# Regional Hub

Regional Hub is an opt-in experimental development foundation. It is not ready for normal operation or production use. Its APIs, configuration, and data models may change. Security and device lifecycle functionality are incomplete. Existing Local Hub installations run independently and do not require Regional Hub.

This deployment is a separate Compose project under `regional/`. It does not
change the Local Hub deployment and does not contain an MQTT broker. It has four
services: `nginx`, `web`, `hub`, and `opa`. The `hub` service owns the Regional
SQLite database and firmware catalog; the Observation service and its database
are Phase 2.

## Layout

```text
regional/
  compose.yaml
  .env.example
  gen-certs.sh
  hub/
    app/                 FastAPI API, SQLAlchemy models, account security
    tests/               Regional contract tests
  nginx/                 TLS edge and API routing
  opa/policies/          Regional authorization policy and tests
  web/                   Regional Web UI and HTTPS static server
  shared/
    trust/ca.crt         Regional copy of the existing public CA certificate
    nginx/certs/         Nginx leaf, private key, and public CA certificate
    hub/certs/           Hub leaf, private key, and public CA certificate
    opa/certs/           OPA leaf, private key, and public CA certificate
    web/certs/           Web leaf, private key, and public CA certificate
```

Compose project `regional` retains `regional-data` for the registry database,
`regional-firmware` for catalog artifacts. Only
`nginx` publishes host ports. Its `services` network is internal; the other
three services do not publish ports.

The future Observation API paths (`/api/v1/observations/`, `/candidates/`,
`/events/`, and `/tracks/`) are reserved at Nginx and currently return 404.
They are not implemented in `hub`.

## Configuration and TLS

1. Copy `.env.example` to `.env` and fill all bootstrap password fields with
   distinct random values of at least 14 characters. Previously documented example passwords are rejected at startup. Keep `.env` private.
   The environment bootstrap creates one admin and two members and creates the
   shared `Community Members` group. Existing passwords are not changed on
   restart.
2. Set `DBMAP_LAN_IP`, `DBMAP_HTTP_PORT`, `DBMAP_HTTPS_PORT`, and `DBMAP_INSTALLATION_HOSTNAME`.
   Set `DBMAP_ADMIN_TOKEN` and `DBMAP_VIEWER_TOKEN` to distinct random values of
   at least 32 characters. Those are API bearer credentials. They are not the
   bootstrap passwords and they are not the Local Hub peer tokens. The CLI uses
   the viewer token for reads and the administrator token for changes. Web
   sign-in continues to use the bootstrap usernames and passwords. The
   hostname or IP must resolve to the deployment and be included in the Nginx
   leaf certificate.
3. This follows the Local Hub certificate layout while keeping Regional leaf
   material separate: service certificates live in
   `deployments/regional/shared/<service>/certs/`, and public trust is in
   `deployments/regional/shared/trust/ca.crt`. Certificate and key output paths are
   operator-configurable through the installation environment file. The script uses the existing root
   repository CA by default: its host-only signing key and certificate are
   read from `../shared/ca/ca.key` and `../shared/trust/ca.crt`. The root CA
   serial file is used to avoid serial collisions.

   ```sh
   mkdir -p deployments/regional
   cp regional/.env.example deployments/regional/.env
   # Edit the installation environment securely, then:
   ./regional/gen-certs.sh
   ```

   `gen-certs.sh` copies only the public CA certificate into
   `deployments/regional/shared/trust/ca.crt` and writes separate `nginx`, `hub`, `opa`,
   and `web` leaf certificates and private keys under their service-specific
   `shared/<service>/certs/` directories, with the public CA certificate copied
   into each service directory to match the Local Hub layout. The root CA
   signing key is never copied into Regional storage or mounted into a
   container. Runtime containers receive only the public CA certificate and
   their own leaf certificate/private key, read-only. All input and output
   certificate paths can be overridden in `.env`.

4. Validate configuration and start:

   ```sh
   ./scripts/dbmap-compose.sh regional check
   ./scripts/dbmap-compose.sh regional up --build -d
   ```

   Run these from any directory. The script selects `regional/compose.yaml`
   and `deployments/regional/.env`. Browse to
   `https://DBMAP_INSTALLATION_HOSTNAME:DBMAP_HTTPS_PORT/`. Install the existing CA
   certificate on test clients to verify TLS. The HTTP listener redirects to
   HTTPS; choosing host port 443 requires no URL port suffix. Stop without
   deleting persistent records using `./scripts/dbmap-compose.sh regional down`.
   Volume deletion is rejected there. Use
   `scripts/maintenance/reset-deployment.sh regional --yes` only when the
   Regional data should be removed. See [Deployment](../docs/deployment.md).

   The Hub Overview displays the Regional Hub ID and its Local and External
   HTTPS addresses from `REGIONAL_HUB_ID`, `DBMAP_LAN_IP`,
   `DBMAP_INSTALLATION_HOSTNAME`, and `DBMAP_HTTPS_PORT`. `DBMAP_HTTP_PORT`
   serves the redirect to HTTPS; it is not a device call-home address. Regional
   does not expose an MQTT listener, so its call-home MQTT fields show
   **Not configured**. Registered Local Hub MQTT endpoints remain under
   **Integration**.

   Public device call-home is not entered here. Regional reads
   `external_device_route` from the Local Hub integration response. The
   Hub-to-Hub API URL in `<HUB_ID>_API_URL` is a separate setting.

   A new installation and a from-scratch rebuild use empty `regional-data` and
   `regional-firmware` volumes. Compose mounts `deployments/regional/sp-security.json`
   before the Hub process starts. The deployment wrapper creates that file from
   `deploy/regional/sp-security.json` and the enabled Local Hub IDs when it is
   absent. See [Regional installation security](../deployments/regional/README.md).
   Database-only reset and upgrade are separate
   procedures in [SP Security operations](../docs/security-operations.md#installation-kinds).
   Username and password login remains the current human authentication path.
   Federated human identity is a future architecture package and is not part of
   this deployment.

## API and ownership

- Username/password login: `/api/v1/auth/login`; browser sessions are revocable
  bearer tokens. Password hashes use scrypt.
- Users and groups: `/api/v1/users`, `/api/v1/groups`. Bootstrap members are
  assigned to `Community Members` and retain username/password login. Admins
  can create internal users with only a display name; these receive a unique
  dBmap User ID and have no login credentials. Account status and login
  capability are shown separately. Internal users can own groups and devices,
  be group members, and have GitHub identities linked, but cannot authenticate
  without explicitly configured login credentials. Credential enrollment and
  GitHub sign-in are not implemented. Admins can activate/disable users,
  link/disable GitHub numeric identities, create groups with an active owner,
  manage memberships, and disable groups. Members can view only their own
  Users-tab account (including their prominent, copyable dBmap User ID), view
  groups they belong to, and create groups that they automatically own.
  Member-created groups remain available for group device ownership; only
  Community Admins can manage membership or group status.
- Regional collection API contract: every growing list is queried with
  server-side `page`, bounded `page_size` (maximum 500), deterministic
  `order`, and pagination metadata. Reuse the page-one `snapshot_id` while
  requesting later pages. Search and filters run before both totals and
  pagination; authorization/ownership visibility is applied before those
  filters. The Users directory supports `search`, `status`, and `role`; Groups
  supports `search` and `status`; `/api/v1/groups/{group_id}/members` provides
  separately paginated member search and role filtering. Owner/member pickers
  request only the matching active-user page and exclude existing group
  members server-side. This is the required pattern for future Devices,
  Observations, Candidates, Events, and Tracks collections; do not fetch full
  collections and paginate them in Web.
- Local Hub registry: `/api/v1/local-hubs`. Admin enrollment returns a separate
  Local Hub API credential once; only its hash is stored. Credentials can be
  rotated.
- Device registry: `/api/v1/devices/` (not `/nodes/`). Regional owns device
  records, Local Hub assignment, ownership history, Owner tags, and member/admin
  reference URLs. The Devices list filters authorized rows in the database before
  counting and paging. It shares the [Local Hub list contract](../docs/protocol.md#hub-list-pagination)
  with Regional Users and Groups. Devices supports `search`, `node_type`, `status`,
  `lifecycle_state`, `hub_id`, and `owner_id` alongside the directory
  `page`, `page_size`, `order`, and `snapshot_id` parameters. The snapshot
  excludes new inserts while paging. Ownership or state changes can still
  affect visibility and filter matches. Show device includes Regional assignment
  history and ownership transfers. The member API never returns admin reference URLs. OPA is
  called for authorization and API requests fail closed if OPA is unavailable.
- Local Hub sync: `POST /api/v1/local-hubs/{hub_id}/sync`, initiated by the
  Local Hub with its bearer credential. A batch has a UUID idempotency key and
  each synchronized device has a monotonically increasing source revision.
  Stale revisions are ignored; equal-revision content conflicts are rejected.
  Unchanged revisions can be confirmed without retransmitting device state.
  `sync_state` is `unobserved`, `confirmed`, or `stale`; stale/unobserved data
  is not converted into a device-offline assertion.
- Firmware: the shared `sp-firmware` package validates matching ZIP and JSON
  packages using the same target registry as Local. Catalog metadata and
  artifacts are owned by this Hub. Firmware has Catalog and Upload sub-tabs. Administrator USB registration
  remains in Devices. Catalog reads and ZIP downloads are available to
  authenticated readers. Upload, promotion, deletion, and browser flash
  manifest/image access require an administrator. Firmware packages can be
  produced using the Local Firmware Builder or an external build workflow.


Regional retains only a reduced Local-reported device projection: state,
health, availability, lifecycle/provisioning state, firmware version, last
seen time, installation information, source revision, and sync timestamps. It
does not mirror diagnostics, Local credentials, bootstrap secrets, or full
Local state. Synchronized devices can include a display name. Owner tags
and reference URLs are device metadata and stay with the record after transfer.
Regional keeps the existing `regional_labels` API key for Owner tags.

## Current Local Hub integration boundary

The Local Hub initiates publication using its separately issued Hub credential.
Manual registration requests are an administrator-only exception in a separate queue. The publisher leaves
that queue untouched.

USB registration uses the browser's ESP chip inspector and the selected
enrolled Local Hub's chip lookup. Preflight uses
`GET /api/v1/local-hubs/{hub_id}/usb-identity/{chip_mac}` with optional
`reported_node_id` and `reported_hub_id` from the board. Regional verifies the
MAC and, when reported, the old identity. A confirmed missing registration
requires explicit confirmation and does not send an existing replacement ID.
If a Regional mapping still claims the MAC, ask an administrator to reconcile it.

After image verification, successful flashing, Wi-Fi validation, and the
provisioning-ready prompt, the browser calls
`POST /api/v1/devices/usb-registration` with the serial port open. Regional checks the
signed-in operator, owner, and approved firmware, then calls the existing Local
owner upsert and node registration APIs through that Hub's configured connection.
Local Hub allocates the node ID and issues the bootstrap token. Regional returns
the device-facing connection settings and token only after the Local identity
has been mapped. The Web holds the token in memory for USB provisioning.
A Regional firmware artifact need not exist in the Local catalog. Local
registration records the verified firmware version in that case.

Use the same registration attempt after a timeout or partial failure. Inspecting
the same pending board on the same Hub can offer recovery to the original
operator. The retry reuses Local registration idempotency and rotates the pending
bootstrap token. The Regional attempt stores the selection and mapping, while
Local retains its usual token hash. Existing deactivated Regional-managed
devices can be intentionally replaced when the operator has access to their
Regional records. Active and standalone Local devices remain protected.

Regional installation and lifecycle controls still depend on Local-initiated
retrieval and acknowledgment. Regional ownership and metadata changes apply to
the Regional record.

USB: Console & Logs reuses the Local live serial controls, highlighted search,
bounded log buffer, and download. The Local diagnostic snapshot comparison
requires diagnostic data outside the Regional projection.

## Publish existing Local devices manually

From the repository root, put the enrolled Local Hub's existing credential in
the private root `.env` as `REGIONAL_HUB_TOKEN`. Set
`REGIONAL_HUB_URL` to the certificate-valid Regional HTTPS origin. Use
`DBMAP_REGIONAL_CA_FILE` if the public CA differs from the default
`deployments/regional/shared/trust/ca.crt`. The CLI also accepts `--regional-url`,
`--regional-ca`, and the standard Local Hub connection arguments.

```sh
uv run python scripts/hub_regional_sync.py devices --dry-run
uv run python scripts/hub_regional_sync.py devices
uv run python scripts/hub_regional_sync.py owner --dry-run
uv run python scripts/hub_regional_sync.py owner
```

The `owner` command pulls Regional identities used by current and historical
ownership, then imports complete device histories. It reports identity and
device counts separately. Dry run validates the same plan without writing to
either Hub. An assignment conflict leaves that device untouched and makes the
command exit nonzero. Earlier completed devices can be replayed safely.

Each page uses the normal pagination snapshot. The CLI also compares a scoped
fingerprint across device, User, and Group reads to detect in-place edits. The
Local importer binds the Regional device UUID to the Local technical ID and
keeps the last accepted revision. History intervals preserve the Regional UUID
and UTC timestamps. A device omitted from the inventory keeps its Local state.
An explicit unassigned state closes a prior assignment only when the inventory
provides its authoritative end time.

Local startup adds nullable assignment provenance and revision fields and
updates the unique current-owner index to exclude archived rows. The migration
preserves existing assignments. On first import, the importer can archive the
original open C5 registration row when the owner ID and type match the first
Regional interval and the Local registration evidence is present. Its original
timestamps remain visible under **Original assignment records**. Earlier
nonoverlapping Local history remains visible in **Assignment history**.
Ambiguous overlaps and changed bindings require operator review. Administrators
edit Regional-managed ownership in Regional Web. The existing Local management
switch remains available.

Set a stable, deployment-unique `REGIONAL_HUB_ID` in Regional and the matching
`DBMAP_REGIONAL_HUB_ID` in Local before connecting devices. Existing Local devices
start under Local management. Select Regional management in Local Show device
to opt a device in. An empty device selection does not send a batch.

Device dry run reads both APIs. It prints proposed new, changed, and unchanged device
counts without sending a batch. The publisher reads Local Hub identity and
hardware state through `/api/v1/hub/status`, the paginated `/api/v1/devices/` collection, and
`/api/v1/devices/{device_id}`. The Local public `device_id` keeps the
existing value published as `local_device_id`. It sends an allowlisted projection and compact 24-hour, 7-day, and
30-day availability summaries when available. Local operating mode strings
such as `OPERATIONAL` are separate from observed availability and are never
used to infer connectivity or health.

The Hub-authenticated GET on `/api/v1/local-hubs/{hub_id}/sync` exposes the
calling Hub's paginated revision state. POST on the same path publishes new
or changed projections and confirms unchanged revisions. Regional reconciles
by Hub ID and Local node ID. Local names are copied as supplied, and imported
devices have no Regional owner until explicitly assigned. They are visible
only to platform administrators in the meantime.

Regional advances **Last sync** when it commits a successful POST. A device's
sync age reflects when its revision was last confirmed. An outdated Regional
projection can be stale even if Local last reported the device online.
Each POST batch is atomic. Transport retries reuse the same batch ID and body.
If a run exits after an uncertain or partial result, rerun the command to
reconcile against the acknowledged revisions. Omitted devices remain in the
registry. The publisher has no scheduler and does not process registration
requests or apply Regional operations on Local Hub.

### Regional registry removal

An administrator can use the confirmed removal action in Regional Show device
as a development or operator tool. It removes the Regional registry record and
associated Regional history. The Local device and its credentials remain in
Local Hub. A Regional-managed Local device may reappear on later publication.
This tool does not implement permanent measurement-point deletion or lifecycle
management.

## Owner cleanup and Local API connections

Cleanup is an explicit operation separate from owner import. It reads the
complete paginated Regional owner inventory, then checks Local relationships
before removing unused identities from the configured Regional Hub's source.
Local identities and references in current or retained Local and Regional assignment history are protected.

```sh
uv run python scripts/hub_regional_sync.py owner --clean --dry-run
uv run python scripts/hub_regional_sync.py owner --clean
```

Configure a dedicated `DBMAP_REGIONAL_TOKEN` in the Local Hub root `.env`
when this Hub should accept Regional callbacks. Use a value distinct from the
Local administrator and viewer credentials. If those values match, Local stays
up, the administrator and viewer credentials keep working, and Security marks
`local.regional-inbound` disabled. The log names the env vars only.

The Local policy allows connection verification, chip lookup, one active
Regional owner upsert, and the constrained Local registration operation.
Those are the Device Web-install dependencies. Regular Local device
administration remains outside that service scope. Leave the credential unset
for a standalone Local Hub. It is then `absent` in Security & Access, not an
active credential. The independent connection check verifies access.

`DBMAP_REGIONAL_TOKEN` can be set before or after Regional enrollment. Enrollment
itself uses the Local administrator token and returns a new enrollment secret.
That secret is Regional's inbound credential `regional.inbound.<hub-id>`,
generation 1, epoch `<hub-id>-1`. Store it only as `REGIONAL_HUB_TOKEN` on the
Local Hub. Do not copy it into `deploy/regional/sp-security.json`. Rotation
issues the next generation and epoch. Recreate the Local Hub container after
changing `DBMAP_REGIONAL_TOKEN`, `REGIONAL_HUB_TOKEN`, or their generation and epoch.

In `deployments/regional/.env`, set `<HUB_ID>_API_URL` and `<HUB_ID>_API_TOKEN` for
each enrolled Local Hub that accepts these calls. For example, `local-01`
uses `LOCAL_01_API_URL` and `LOCAL_01_API_TOKEN`, and `hub-a` uses
`HUB_A_API_URL` and `HUB_A_API_TOKEN`. Two Local Hubs enroll
independently when their Hub IDs differ. Connection IDs use lowercase
letters, digits and separating hyphens. The token for each Hub must match that
Hub's `DBMAP_REGIONAL_TOKEN`. Set `COMPOSE_PROJECT_NAME` in `deployments/regional/.env` before the first start. The
supported project is `dbmap-regional`. Deploy with
[the deployment wrapper](../docs/deployment.md), not an exported shell
variable. Remove one project with
`scripts/maintenance/reset-deployment.sh regional --yes` from the repository
root. See [Local deployment](../docs/local-deployment.md#two-local-hubs-on-one-host). The API URL must be HTTPS with a certificate
valid for the configured host. Regional uses its mounted CA by default
and supports `REGIONAL_LOCAL_API_CA_FILE` and `REGIONAL_LOCAL_API_TIMEOUT_S`.
An authenticated Regional administrator can verify a single enrolled Hub
with `GET /api/v1/local-hubs/{hub_id}/connection`.

## Security & Access

Regional administrators can view credential inventory, successful use, policy evidence and collection status. Set `SP_SECURITY_TRUSTED_PROXY_IPS` in the Regional Compose environment to the exact address of Regional Nginx on the shared Hub network to attribute inbound client IPs. This setting is independent of the Local Hub's trusted ingress.

Regional outbound coverage comes from successful calls made by the configured Local peer client. `deployments/regional/sp-security.json` holds optional outbound credentials, one for each enabled Local Hub ID. The deployment wrapper creates a missing file and leaves an existing file unchanged. See [Regional installation security](../deployments/regional/README.md). An empty variable stays `absent` and can be filled before or after enrollment. Recreate the Regional container after the generated file or the variable changes. A successful call updates that outbound credential and does not invent a source address. Inbound enrollment authentication updates `regional.inbound.<hub-id>` and uses the trusted Nginx ingress for source addresses. The Unix socket bridge applies to the Local sync CLI. See [SP Security operations](../docs/security-operations.md) for failure behavior, retention, active Rego verification, and upgrade and rollback guidance.

## Checks

From the repository root:

```sh
uv run ruff check
uv run --project regional/hub --extra dev pytest regional/hub/tests -q
docker run --rm -v "$PWD/regional/opa/policies:/policies:ro" \
  openpolicyagent/opa:1.21.1 test /policies -v
# Schema check of the example file. This does not start services.
# The deployment wrapper rejects `config` because a normal config print
# includes environment values. `env -i` keeps these variables out of the parent shell.
env -i PATH="$PATH" \
  DBMAP_DEPLOYMENT_PROJECT=dbmap-regional \
  docker compose --project-name dbmap-regional \
    --env-file regional/.env.example \
    --file regional/compose.yaml config --quiet
```

# Device ID pools

Regional Hub stores device ID pools as human planning records. A pool is an
inclusive numeric suffix range shared across device types, so suffix `001`
reserves the human-readable suffix for IDs such as `EAR-001` and `OUT-001`.
Ranges cannot overlap across Local Hubs. A Local Hub may have multiple
non-overlapping ranges.

Authenticated users can read `GET /api/v1/device-id-pools`, which follows the
Hub paginated collection envelope (`items` and `pagination`) and supports
`hub_id`, `page`, `page_size`, `order`, and `snapshot_id`. Administrators can
create a pool with `POST /api/v1/device-id-pools`, update its `initial_suffix`
with `PUT /api/v1/device-id-pools/{pool_id}`, and delete it with
`DELETE /api/v1/device-id-pools/{pool_id}`. `initial_suffix` must be within the
range and is a planning value; Local Hub allocation does not yet enforce pool
ranges or use this value. Pools must be removed before their Local Hub can be
deleted.
