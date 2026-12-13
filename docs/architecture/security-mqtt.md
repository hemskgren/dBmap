# MQTT credential visibility

**Status** — The producer is implemented in `sp-security` and `packages/sp-mqtt-telemetry`. The running broker does not load it. Section 11 is the activation procedure. It has been checked with the deployment wrapper and a Compose dry-run, and it has not been applied.

**Baseline** — Eclipse Mosquitto `2.1.4-alpine`, index digest `sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4`. The connect, disconnect, and tick callbacks below were checked against that release. The broker listener remains MQTT on TLS. Dynamic Security remains the authentication plugin.

**Architecture** — [ADR 0004](../adr/0004-sensor-platform-server-architecture.md) and [SP Security](./security.md). This design adds broker authentication evidence for credentials the Local Hub issued. It does not add password administration, allowlists, a Security service, or a second credential lifecycle. Authentication denials that the broker delivers belong on the Local Hub audit collector described in [Audit](./security-audit.md). A denial whose client id is null is not delivered and is not reconstructed.

## Ownership

Mosquitto is a specific integration exception. It is not a Security participant, and it is not the pattern for Observations or any other independent service. `service_id` keeps its existing meaning: the application service that owns the database.

| Concern | Owner | What is stored or shown |
| --- | --- | --- |
| Event origin | Mosquitto process | Connect, disconnect, and tick callbacks. The datagram carries protocol evidence, the broker instance id, and the peer address. |
| Credential authority | Local Hub inventory | A `Use` is created only when a stable snapshot reference matches a Hub `NodeCredential` `username/issued_at`. The id is `handle("mqtt", reference)`. |
| Collector ownership | Local Hub `SecurityHost` | The Hub adapter submits into that host's usage and audit collectors. Rows are stamped `service_id` `hub`. `protocol` is `mqtt`. |
| Storage ownership | Local Hub database | Usage, audit, and the rotation table live in the Hub SQLite file. The session cache is Hub process memory. Plugin counters stay in the broker process and are not a database. |

The Hub does not become a collector for Observations, Operations, or Regional MQTT. Regional has no broker adapter and omits these fields. A later application service mounts the same package on its own database and appears as its own participant.

## 1. What is recorded

A successful Mosquitto authentication is a client that has been accepted. `MOSQ_EVT_CONNECT` runs only after the broker has set the client active, sent `CONNACK` accepted, and queued the session startup. The callback return value is ignored. A failed attempt, a publish, a keepalive, a heartbeat, and an application report are not usage.

The plugin reads the authenticated username and the broker-observed peer address and port. It does not register `MOSQ_EVT_BASIC_AUTH` and it does not read the password, the Dynamic Security role, or `textdescription`. Plugins in this series do not share symbols, so the telemetry plugin cannot ask Dynamic Security which generation was accepted.

Each accepted connection becomes one `Use` on the existing unscoped credential id `handle("mqtt", username + "/" + issued_at)`, or it becomes an unattributed counter with no `Use`. Source history stays the implemented usage model: at most five unique addresses, least-recently-used eviction, 30 days of inactivity. The address is the broker peer, never an HTTPS client or a forwarded header.

Session state, broker enabled/disabled, inventory issuance, and usage stay separate fields. Device Monitor is unchanged. Historical broker logs are not imported. `last_seen_at` is not authentication.

## 2. Generation identity

MQTT does not use the integer generation and epoch pair. Those fields stay reserved for configured environment credentials. Replacing a password creates a new credential id from the new `username/issued_at` reference. The previous id remains a historical row. There is no second lifecycle and no overlapping attribution: at most one reference for a username is stable, and any connection that is not taken against that stable reference is unattributed.

Dynamic Security `textdescription` is set to the same reference in the same `createClient` or `modifyClient` that installs the password. Enable and disable do not send it. The Hub uses `getClient` later to see which reference the broker installed. `getClient` and `listClients` return username, roles, groups, `disabled` only when true, and current `connections`. They do not return a password or `encoded_password`. The plugin does not open `dynamic-security.json`.

`installed_at` timestamps are not an attribution timeline. The broker can accept the new password before the Hub commit is durable, and a callback timestamp cannot tell those connections apart. Clock steps do not choose a generation.

## 3. Atomic snapshot

The plugin does not keep a flag file and a reference file, and it does not read the filesystem when a client connects. The Hub publishes one fixed-size shared mapping. Each username occupies one slot. A slot is a seqlock:

1. The Hub adds one to the slot sequence, making it odd, with a release store.
2. It writes the state and the reference bytes together.
3. It adds one again, making the sequence even, with a release store.
4. It `msync`s the mapping before it sends a broker command that depends on that publication.

The connect callback only loads memory that was mapped earlier. It copies the sequence, the state, and the reference, then loads the sequence again. It retries at most three times and never sleeps. A changed sequence, an odd sequence, a missing slot, or a state other than `stable` or `excluded` snapshots `unattributed`. A `stable` read snapshots that reference and no other. An `excluded` read snapshots the sentinel `excluded` and no credential reference. The owning application publishes that state for an explicit set of at most 32 identities. The plugin does not recognize product usernames. The datagram keeps the snapshot from the callback, so a late datagram stays unattributed after the slot has moved on.

Other usernames are other slots. Concurrent connections for the rotating username each read `rotating` and are unattributed. A delayed control response does not rewrite a snapshot already taken.

The mapping is created by the Hub at a fixed capacity of 1,024 slots before the broker is expected to attribute anything. The header is 16 bytes so every slot sequence is 8-byte aligned. Username and reference fields are fixed width: 128 bytes and 192 bytes. A longer username cannot take a slot and stays unattributed. A full table does the same and increments one Hub counter. Empty slots are not scanned from a directory.

Crash behavior follows the sequence. An odd sequence is torn and reads as unattributed. A durable `rotating` slot stays rotating across Hub and broker restarts because the file is on the shared volume. Restart does not clear it and does not attribute until `getClient` `textdescription`, the Hub credential row, and a new `stable` publication all name the same reference. A broker restart reloads Dynamic Security and does not rotate passwords.

The plugin maps the file read-only on load and again from `MOSQ_EVT_TICK` if the mapping is missing. That tick is the only plugin path allowed to open or map the file. Until the mapping exists, every connect is unattributed.

## 4. Connect callback

`MOSQ_EVT_CONNECT`, `MOSQ_EVT_DISCONNECT`, and the non-blocking send path must not call `open`, `stat`, `read`, `write`, `fsync`, `mmap`, or `sleep`, and must not take a lock the Hub can hold. HMAC uses the key already copied into plugin memory. A missing key increments a drop counter and returns. The datagram socket is opened at load and again from `MOSQ_EVT_TICK` after a failed send. `send` is non-blocking. `EAGAIN` or a short send is one drop, and that send closes the socket so the next tick can reconnect. The callback then returns. Broker authentication has already completed and does not wait on telemetry.

`MOSQ_EVT_DISCONNECT` carries the client and the reason. It updates session state only. It does not write `Use`.

`MOSQ_EVT_TICK` runs every 10 seconds. It may reload the HMAC key and retry the mapping. It sends one beacon with a process instance id and the aggregate counters. A beacon is not an authentication.

Plugin counters are process-local totals: connects seen, connects sent, connects dropped, unattributed sent, excluded sent, beacons sent, beacons dropped, and invalid events refused. There is no per-event diagnostic record and no counter is written to SQLite. A plugin crash loses those totals. The next process uses a new instance id. That change is a coverage gap, not zero loss.

## 5. Datagram authentication

The socket is a pathname `AF_UNIX` `SOCK_DGRAM` on the shared mount. An abstract socket is not used: the Hub and Mosquitto containers do not share a network namespace. The Hub binds it. The directory is mode `0750`, the socket mode `0660`, and the HMAC key mode `0640`. The Hub user owns the directory, socket, key, and mapping. The group is the broker group. The plugin cannot write the mapping.

`SO_PEERCRED` is not the sender check. On an unconnected datagram socket it does not identify the process that sent an individual message. The Hub sets `SO_PASSCRED` before it binds. For each `recvmsg` it requires a kernel `SCM_CREDENTIALS` ancillary message and rejects `MSG_TRUNC` and `MSG_CTRUNC`. Linux checks a sender-supplied credential structure against the sending process, and when the sender attaches none the kernel fills the real sender uid, gid, and pid. The Hub trusts that ancillary uid and ignores any uid inside the payload. The pid is not an identity: it changes when the broker restarts. The accepted uid is deployment configuration supplied by the product, not a constant inside the platform package.

The payload is versioned and covered by HMAC-SHA256 with its own context string. The key file is created by the Hub. It is not the Dynamic Security admin password and not an environment token. The plugin reads it at load and on tick. The Hub rejects a short, oversized, replayed, or malformed datagram, a non-IP address, an empty username, and a reference that is neither `unattributed`, `excluded`, nor `username/issued_at` for that username. Rejects increment a counter and do not become usage. `excluded` counts only when the Hub's own slot for that username is `excluded`. A claim of exclusion for any other identity is an attribution failure. Replay state is a bounded window of recent sequence numbers per plugin instance, at most 64 entries, replaced when the instance id changes.

A datagram can still be sent by the broker uid, because that uid can read the group-readable key. The uid check rejects a different user that can write the group socket. The HMAC rejects a sender that can write a wrongly exposed socket but cannot read the key. Telemetry failure does not change authentication.

## 6. Password changes without the previous secret

The Hub does not store the MQTT password. After a crash it does not have the previous plaintext, and `getClient` will not reveal it. A compensation command that restores the previous broker password is therefore not possible and is not part of this design.

The product calls one platform rotation helper. A second rotation for the same username is rejected while a rotation is open. The helper holds the new plaintext only in that process:

1. Insert an open rotation row: username, previous reference, new reference. The row has no password column. Publish the slot as `rotating` and `msync` it before any broker write.
2. Send one `createClient` or `modifyClient` with the new password and the new `textdescription`.
3. Read `getClient` when the control result is success, failure, or timeout. The read-back is authoritative.
4. If the read-back still shows the previous reference, the broker did not install the new password. Delete the open row and publish `stable` with the previous reference. Do not send a password command.
5. If the read-back shows the new reference, retry the Hub commit of the new credential metadata until it succeeds, then publish `stable` with the new reference and discard the plaintext. Do not send the password again. The previous credential id remains historical and receives no further `Use`.
6. If `getClient` itself fails, leave the slot `rotating` and the row open. Do not invent a generation and do not send another password.

A crash after the open row and the `rotating` publication is durable is recovered by the same read-back. Completion after the broker has accepted the new reference needs the open row, not the password. Abandonment is allowed only when the read-back still shows the previous reference. Cancel is refused when the new reference is installed or when the broker cannot be read.

`createClient` has no previous password. Failure with no client deletes the open row. Success completes the commit from that row. Disable and enable do not change the snapshot reference.

This helper does not deliver the new secret to a device. A product that replaces a broker password before the client has the new secret locks that client out, and this design cannot undo it.

## 7. Broker enabled state and session cache

Issuance remains the inventory `status` from the Hub credential projection. It is not a substitute for broker state.

One `listClients` runs for the whole broker at most every 30 seconds, single-flight. The Security page does not call `getClient` per device. `getClient` runs only for an open rotation, and at most 32 rotations may be open in one deployment.

The cache stores, per username, whether the client is disabled and whether `connections` is non-empty, plus a saturated connection count. It does not store peer addresses. Authentication addresses come only from connect datagrams. The cache is process memory and is not written to SQLite.

Bounds: a response larger than 1 MiB, or more than 4,096 clients, is not parsed into a partial map. The previous complete snapshot is kept, marked stale and incomplete. If no complete snapshot exists yet, broker and session state are `unknown`. A failed refresh keeps the previous snapshot and marks it stale. A successful refresh replaces it.

`CONNECT` marks that username connected immediately. `DISCONNECT` marks it disconnected. A missed disconnect can stay connected until the next complete refresh. Session state is then `unknown` while the cache is stale or incomplete, rather than shown as a confirmed disconnection.

Displayed broker state is `enabled` or `disabled` when the current complete snapshot contains the username, `missing` when that snapshot is complete and does not contain it, and `unknown` when the cache is stale, incomplete, or empty. A missing `disabled` flag in a parsed client means enabled.

## 8. Coverage

Tracking for an MQTT credential is available only after a valid beacon within three 10-second intervals and while the collector is running. The socket file existing is not health. Drops while the socket is down appear only when a later beacon arrives. Until that beacon, tracking is unavailable and the lost total is unknown.

Partial coverage is broker-wide. It is set when a delivered beacon shows new drops, when the beacon sequence gaps, when the instance id changes, or when the unattributed counter increases. An excluded connect does not set it. Recovery is a later beacon with no new drops and no new unattributed connects. Excluded connects may continue to increase on that beacon. Lost authentications are not reconstructed. A connect that was persisted is still `recorded`.

`not_observed` means a confirmed absence while broker coverage and the collector were continuously available. During partial coverage a missing usage row does not prove the credential was unused. An event timestamp more than two minutes ahead of the Hub is rejected and counted. An older timestamp still uses the snapshotted reference. `last_success` moves only forward.

Four connection results stay separate. An attributed connect has a `stable` `username/issued_at` reference that matches a credential: it writes one `Use` and does not change the broker counters. An excluded connect is an identity the owning application published as `excluded`: it increments `broker_excluded_connects`, writes no `Use`, and leaves coverage unchanged. An unattributed connect is an attribution failure, including a missing slot, a torn or `rotating` slot, a reference the credential inventory rejects, and an `excluded` claim for an identity the Hub did not publish: it increments `broker_unattributed_connects`, writes no `Use`, and marks coverage partial. A dropped connect is a datagram the plugin could not send: it increments `broker_dropped_connects` and marks coverage partial until a later beacon shows the same drop total. None of these counters is stored. Attributed usage remains one row per credential.

## 9. API and Web

The shared read API and `sp-security-web` gain fields. Local and Regional render the same module. A deployment without a broker omits the fields.

Overview `coverage()` adds, when the host has a broker collector: `broker_tracking` (`available`, `unavailable`, or `partial`), `broker_instance_id`, `broker_last_beacon_at`, `broker_dropped_connects`, `broker_unattributed_connects`, `broker_excluded_connects`, and `broker_cache` (`current`, `stale`, `incomplete`, or `unknown`). The existing `collection_status` remains the collector status. Attributed usage stays on the credential, not in those counters.

Credential detail keeps the implemented `usage_state`, `source_attribution`, and `recent_source_ips`. For a credential whose adapter sets `coverage_channel` to `broker`, the detail also returns:

| Field | Values | Meaning |
| --- | --- | --- |
| `status` | existing inventory value, including `issued` | Hub record of the credential. Not broker enablement. |
| `broker_status` | `enabled`, `disabled`, `missing`, `unknown` | Latest complete or retained cache entry. |
| `session_state` | `connected`, `disconnected`, `unknown` | Callback plus cache, as in section 7. |
| `usage_state` | `recorded`, `not_observed`, `unavailable`, `partial` | Unchanged rules, with broker tracking included. A recorded success stays `recorded` during a later gap. |
| `tracking` | `available`, `unavailable` | Available only while section 8 says the broker channel is healthy. |

`usage_state` stays off the list payload. The credentials list does not gain broker columns, so HTTP credentials do not show empty broker cells. The detail view adds a Broker group when any broker field is present, and the overview shows the broker coverage lines when they are present. Source IP rows stay the existing table and are filled only from accepted connect datagrams.

`coverage_channel` is adapter input. The platform package does not infer it from a product method name.

## 10. Packages and Clean Consumer

| Piece | Owner |
| --- | --- |
| Snapshot publication, datagram receiver, rotation helper, cache bounds, coverage fields | `sp-security`, namespace `sensor_platform.security` |
| Detail and overview rendering | existing `sp-security-web` |
| C plugin and its image build | new `packages/sp-mqtt-telemetry/`, no Python dependency and no dBmap names |
| Topic ACLs, node provisioning, when a product is allowed to replace a device secret | product adapter in the Hub |
| Dynsec command transport | existing `sp-security` client, called by the rotation helper through injected functions |

The plugin is compiled in a multi-stage build whose only base is the pinned `eclipse-mosquitto:2.1.4-alpine` image, so the result links musl. The build context is only `packages/sp-mqtt-telemetry`. The final stage is that same official image plus `/opt/sp-mqtt-telemetry.so`. A host glibc build is not a valid artifact. `global_plugin` loads the library when the entrypoint finds it. `plugin_use` remains Dynamic Security. Telemetry failure after a successful load must not affect authentication.

Clean Consumer verification installs the same `sp-security` wheel and Web bundle used by the Hubs, with no dBmap source on the path. The neutral app uses synthetic identities and its own store. It publishes a snapshot, receives datagrams as the configured uid, and checks stable attribution, unattributed rotation, HMAC and credential rejection, cache overflow, and the Web broker group. The plugin job is separate and uses only `packages/sp-mqtt-telemetry` plus the pinned image: a disposable broker loads the `.so`, a test client connects, and the neutral receiver accepts one datagram. dBmap compatibility tests stay beside that gate. They check that product ACL and provisioning behavior are unchanged and that the adapter fills `coverage_channel`.

## 11. Deployment

The snapshot file, HMAC key, and socket live on the named volume `mqtt-telemetry`, mounted at `/sp-mqtt-telemetry` in the Hub and Mosquitto containers. They do not live in `dynamic-security.json` and they are not stored in `mosquitto-data`. The official image runs as uid/gid 1883 without user-namespace remapping. The Hub process creates the directory mode `0750`, the key and mapping mode `0640`, and the socket mode `0660`, and sets their group to `SP_MQTT_TELEMETRY_UID` when it is allowed to. The Hub image runs as root, so that group change works in the container. A deployment that remaps user namespaces must configure the uid the Hub actually observes.

`mqtt/mosquitto.conf` does not contain `global_plugin`. The broker entrypoint copies that file to `/mosquitto/data/mosquitto.runtime.conf` and appends the plugin only when `/opt/sp-mqtt-telemetry.so` is a regular file. The project image contains that file. The pinned official image does not, so the same entrypoint leaves Dynamic Security in place and the broker still starts. Persistence, Dynamic Security, and the staged TLS files stay in `mosquitto-data`. Host certificates stay in `shared/mosquitto/certs`.

The image tag is `${DBMAP_DEPLOYMENT_PROJECT}-mosquitto:local`. Each Local Hub project builds the same plugin source into its own tag. A clean installation needs the package source and the pinned base image. It does not need a shared library compiled on the host.

The coordinated update names `hub`, `web`, and `mosquitto`, and it builds those images. Web is included because the Security bundle from the telemetry change is compiled into `${DBMAP_DEPLOYMENT_PROJECT}-web:local`. The wrapper refuses a plan that recreates a network, a volume, or a service that was not named. `mosquitto-data` stays. The Hub environment sets `SP_MQTT_TELEMETRY_DIR=/sp-mqtt-telemetry` and `SP_MQTT_TELEMETRY_UID=1883`. `deploy/local/sp-security.json` and `.env` are not part of this change.

Rollback is the revision before this activation, then the same coordinated update. That revision restores the pinned official image and the entrypoint that does not append `global_plugin`. Checking out that revision without recreating the containers leaves the running processes unchanged. The mounted `mqtt/mosquitto.conf` never contains `global_plugin`, so the checkout itself does not leave the plugin configured for the next start.

Compose's own dry-run reports an image build and then looks up the tag. It does not save that image. Build the project broker image before the dry-run. That build does not recreate containers. The apply command builds again.

```bash
./scripts/dbmap-compose.sh local-01 check
./scripts/dbmap-compose.sh local-01 build mosquitto
./scripts/dbmap-compose.sh local-01 --dry-run up -d --build hub web mosquitto
./scripts/dbmap-compose.sh local-01 up -d --build hub web mosquitto
```

Rollback from `5fd32c4`, the revision before this activation:

```bash
git checkout 5fd32c4e288b1356d4d47b1c634ce7789ab5d535
./scripts/dbmap-compose.sh local-01 --dry-run up -d --build hub web mosquitto
./scripts/dbmap-compose.sh local-01 up -d --build hub web mosquitto
```

Do not use `down -v`. The web source at that revision still contains the Security bundle. The broker returns to the official image, which has no telemetry library.

## 12. Implementation plan

The producer, Hub adapter, and disposable Mosquitto 2.1.4 checks are implemented. The coordinated dry-run has been run. Applying the update still needs a separate approval. No additional container is part of this change.

1. **Platform contract.** Add the snapshot, receiver, rotation helper, and cache in `sp-security` with injected broker read and write functions. Add the coverage and detail fields. Extend `sp-security-web` overview and credential detail. Migrate one additive rotation table with no secret column.
2. **Plugin.** Add `packages/sp-mqtt-telemetry`, build it inside the pinned image, and run the disposable load test.
3. **Clean Consumer.** Run the neutral app and the plugin job without the dBmap tree.
4. **dBmap adapter.** Point MQTT inventory at the broker channel, call the rotation helper from the existing provision and password path, and mount the shared directory. Do not change Device Monitor, topic ACLs, or firmware.
5. **Deployment rehearsal.** Build the project Mosquitto image from `packages/sp-mqtt-telemetry` and dry-run `hub`, `web`, and `mosquitto` together. Confirm the official image, which has no library, still starts Dynamic Security alone.

## 13. Acceptance criteria

- An accepted connection is recorded once, with the broker peer address, against the stable `username/issued_at` id. Publishes, keepalives, heartbeats, and HTTPS calls do not create that `Use`.
- A connection during an open rotation, a torn seqlock, a missing slot, or a delayed datagram snapshotted as unattributed increments the unattributed counter and creates no `Use` for either id.
- The connect and disconnect callbacks perform no filesystem calls and do not block when the socket is full or the key is absent. Broker authentication still succeeds.
- The Hub accepts a datagram only with kernel `SCM_CREDENTIALS` for the configured broker uid and a valid HMAC. Payload uid, `SO_PEERCRED` alone, a replay, and a malformed reference are rejected.
- A failed password command whose read-back still shows the previous reference leaves that reference stable and sends no further password command.
- A password command whose read-back shows the new reference completes the Hub row without the previous plaintext and without a second password command. A crash in that window stays unattributed until read-back and commit agree.
- Disable and enable change `broker_status` and do not change the credential id. Session state follows connect, disconnect, and the bounded cache, and is `unknown` when the cache is stale or over capacity.
- Overview and credential detail show issuance, broker status, usage, source IPs, telemetry coverage, and session state as separate fields. The list payload stays free of `usage_state` and broker columns.
- The Clean Consumer exercises the wheel, the Web bundle, and the plugin build without dBmap source. Local and Regional keep their existing authorization decisions.
- The coordinated dry-run is the wrapper command in section 11. It must recreate Hub and Mosquitto, include Web in the same command, and must not replace `mosquitto-data`. Web is recreated when its built image differs. Applying that update remains a separate approval.

## 14. Limitations

- The connect callback still cannot see which password Dynamic Security accepted. The snapshot is the attribution source. Anything outside a `stable` read is unattributed by design.
- The previous MQTT password cannot be restored. A rotation that the broker has applied is one-way.
- The platform does not install the new secret on a device. Product lockout after a broker password change is outside this design.
- Datagrams dropped before the next beacon are a gap, not a reconstructed history. Plugin counters reset when the broker process resets.
- Session state can lag a missed disconnect by one cache refresh, and it is withdrawn while the cache is over the 1 MiB or 4,096-client bound.
- More than 1,024 snapshotted usernames, or a username longer than the fixed field, stay unattributed.
- Sender authentication assumes the uid configured for this deployment. User-namespace remapping without that configuration fails closed and records nothing.
- The HMAC does not protect against a process that is already the broker uid. That process can read the key and pass `SO_PASSCRED`.
- `msync` before a broker write can stall the administrator rotation request. It must not run on the broker thread.
- Regional has no Mosquitto in its own composition. Its Security views omit broker fields unless a later adapter supplies them.
- Historical MQTT activity remains unmeasured. This design does not backfill it.
- A rejected MQTT connection is an audit event on the shared collector, not a usage row and not a separate broker log. The plugin submits it from `MOSQ_EVT_DISCONNECT` when the reason is `MOSQ_ERR_AUTH` and the client id is present. The stored reason stays empty when a username was presented. `credential_missing` is used only when no username was presented. Disabled, unknown, and bad-password results are not distinguished, and a null client id is not reconstructed.

## 15. Accepted decisions

1. Rotation is forward-only. The previous MQTT password is not restored.
2. The bounds are 1,024 snapshot slots, 32 open rotations, a cache of 4,096 clients and 1 MiB, a beacon interval of 10 seconds, and a future-skew limit of two minutes.
3. `packages/sp-mqtt-telemetry` is the plugin package. Broker fields appear on overview and credential detail only.
4. The sender uid stays deployment configuration. The current official image uses 1883. The project image is built per Compose project from `packages/sp-mqtt-telemetry`.
5. Implementation is separate from loading the plugin on a running broker. This document does not authorize that deployment.
