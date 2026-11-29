# SP Security operations

SP Security Sprint 1 implements the approved [plan](architecture/security-sprint-1-plan.md) on the shared Sensor Platform described in [ADR 0001](adr/0001-sensor-platform-architecture.md) and [ADR 0004](adr/0004-sensor-platform-server-architecture.md). The **Security & Access** tab and `GET /api/v1/security/…` use the existing administrator authentication and authorization. This inventory is read-only. Each deployment owns its storage, trust roots and policy authority.

## Configure trusted ingress

The shipped Compose entry points capture the original socket peer before forwarding headers are applied to legacy request logging. Nginx overwrites `X-Forwarded-For` with the client address it observed. To enable attribution, set `SP_SECURITY_TRUSTED_PROXY_IPS` to the comma-separated **exact IP addresses of the Nginx sockets that connect to this Hub**. Use the Nginx address on the Docker network shared with that Hub, rather than the host bind address, a subnet, or client addresses. Leave the setting unset when the ingress cannot be independently identified. Successful authorized use can still be recorded.

An administrator can inspect the intended Nginx container with the deployment's normal Docker tooling. Use only the address on the shared network. For example, given the correct Compose file and environment:

```sh
nginx_id=$(docker compose ps -q nginx)
docker inspect --format '{{range $name, $network := .NetworkSettings.Networks}}{{println $name $network.IPAddress}}{{end}}' "$nginx_id"
```

Use a stable ingress address where feasible. If Nginx is recreated and its address changes, verify its new address and update the Hub setting through the normal configuration procedure. Retire stale trust entries before another container can reuse the address. Keep the Hub backend private. This setting governs source attribution. It does not enforce access conditions or client IP allowlists.

Set the variable in the root Compose environment for Local and in the separate Regional Compose environment for Regional. Each deployment verifies its own Nginx peer. Do not share trust entries merely because both deployments run on the same host.

## Coverage and outbound activity

| Source | Coverage |
| --- | --- |
| Local inbound | Configured administrator, viewer and Regional integration credentials on their instrumented Hub routes, device bootstrap and device HTTP credentials. |
| Regional inbound | Password login, API sessions and scoped enrolled-Hub requests. |
| Regional outbound | The configured peer client reports successful Local API calls. Peer TLS trust, enrollment and credential configuration remain as described in the [Regional operator guide](../regional/README.md#owner-cleanup-and-local-api-connections). |
| Local outbound | The sync CLI can report successful Regional use through a local authenticated Unix datagram bridge. See below. |
| MQTT and optional services | Credential inventory may identify an MQTT credential, but Sprint 1 does not measure broker activity. Analysis, Operations and other separate services do not contribute Security telemetry. |

For Local outbound coverage, make a private runtime directory available to the Hub container and the sync CLI with a bind mount or an equivalent private mount. Use a directory accessible only to the intended Hub and CLI accounts. Configure `SP_SECURITY_OUTBOUND_SOCKET` in the Hub with the socket path **inside the container**. For the CLI set the same variable to the corresponding host-side socket path and install the verified SP Security wheel in the interpreter environment used by `scripts/hub_regional_sync.py`. The Hub's configured outbound Regional credential and the CLI's existing `REGIONAL_HUB_TOKEN` must match. Keep the socket off shared networks and out of publicly writable directories. The bridge sends a proof of possession, with no token or source IP in the event. If unconfigured, the CLI can still synchronize and Local shows outbound tracking as unavailable. The bridge has its own socket lifecycle. In a multiworker Hub, only the worker that binds the bridge reports it as available. If an unclean exit leaves that socket path behind, restore the bridge through a controlled Hub restart after confirming no listener owns the path.

Inbound IPs represent the address observed at trusted ingress and can identify a NAT or upstream proxy. Outbound records show successful use and no inbound source history. Unknown legacy lifecycle dates remain unknown. A credential with available tracking and no recorded use during the observed interval is distinct from a credential with unavailable tracking. Events discarded before persistence cannot be reconstructed from the inventory.

## Collection, retention and failures

One process owns the collector for each file-backed SQLite database. Its peers use an authenticated local datagram socket and forward into bounded queues. All workers for that database must share its parent directory on a filesystem that supports POSIX advisory locks and Unix sockets. The database directory and its Security runtime files contain sensitive metadata. Keep them private and avoid manually removing the lock, socket or status files while a Hub process is running.

The defaults are a 10-second flush interval, a 4,096-event queue capacity, a 15-second relay retry window and a 30-second storage retry window. A short SQLite lock can delay a batch and its retry is idempotent. Sustained overload can exhaust the queue or retry window. **Security & Access** reports unavailable storage, observed drops and partial coverage. An unclean owner handoff can leave a continuity gap with an unknown number of unpersisted events. Worker-drop counters apply to the worker serving the request. A successful business response remains valid if telemetry is lost.

Each credential retains up to five trusted IP records, evicting the least recently used address. IP records and last-success summaries expire after 30 days without use. Audit retains up to 50,000 events or 30 days, whichever removes older entries first. Retention runs with the collector, and SQLite may reuse freed pages without shrinking its file. The API and Web UI exclude plaintext secrets, hashes, token digests and private comparison material.

## Active policy evidence

The **Active policy source** view compares a fingerprint computed from the relevant Rego modules currently loaded by the configured OPA with the fingerprint associated with the Hub's checked-in descriptions. A match verifies those loaded module sources. An unavailable or differing source is shown explicitly. External policy data and broader runtime state are outside this fingerprint. The view has no effect on authorization decisions.

## Upgrade and rollback

1. Use the deployment's normal backup procedure to capture a consistent copy of the Hub database and retain the prior images before upgrading. Preserve the database with the appropriate access controls because it contains credential and source IP metadata.
2. Build the Hub and Web images with Compose and a builder that supports the named `sp_packages` context. Upgrade through the usual deployment procedure. The Hub creates additive Security tables at startup in its existing database. Existing credential verifiers, administrative workflows and policy authority remain in their existing services.
3. Verify administrator access, ordinary application operations, collector status and the expected tracking coverage. Verify source IP attribution before relying on the recorded values.
4. To roll back, stop the upgraded image and restore the prior Hub and Web images through the existing deployment procedure. The prior Hub skips the additive tables and leaves collected rows intact. Collection pauses until the SP-enabled image is restored. Restoring a pre-upgrade database also discards data written after the backup, including Security history. Preserve the database as a unit because its Security key is needed to keep credential IDs consistent.

The [acceptance notes](../tests/sp_security/README.md) record the isolated migration, rollback and workload checks. Longer-running results describe the tested fixtures only.
