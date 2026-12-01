# SP Security audit

**Status** — Implemented in `sp-security` and `sp-security-web`. Local and Regional authentication and authorization paths submit into it. MQTT authentication denials are not ingested.

**Capability** — [SP Security](./security.md). Successful use remains a usage record. A credential lifecycle event and a policy outage are audit rows. They use the same collector as denials and a separate queue, so a denial flood does not discard them by filling the denial queue.

## What a row records

`occurred_at` is the last event time in the row. `first_seen` is the first. The window is a fixed 10-minute boundary: the Unix timestamp rounded down to 600 seconds. The same instant always selects the same window across flushes and process restarts.

| Field | Meaning |
| --- | --- |
| `service_id` | The service that owns this database, when `SP_SECURITY_SERVICE_ID` is configured. |
| `protocol` | `https` for these paths. `mqtt` is reserved and unused. |
| `kind` | `authentication`, `authorization`, `policy`, or `credential`. |
| `outcome` | `denied`, `unavailable`, or `success`. Success here is a lifecycle record, not ordinary use. |
| `mechanism` | `bearer`, `bootstrap`, `session`, `password`, or `mqtt-password`. |
| `operation` | One of `hub.api`, `device.desired_firmware.read`, `device.ota_image.read`, `session.login`, `session.access`, `peer.access`, `regional.api`, `credential.create`, `credential.rotate`, `policy.evaluate`, `operation.other`. |
| `reason` | One of `credential_missing`, `credential_unrecognized`, `credential_rejected`, `not_authorized`, `policy_unavailable`, `credential_created`, `credential_rotated`, `credential_revoked`. |
| `source` | The trusted ingress address. Empty unless `source_state` is `recorded`. |
| `source_state` | `recorded`, `unavailable`, or `suppressed`. |
| `context` | `recorded` for new rows. `legacy` for rows migrated from the status-only store. |
| `principal_id`, `credential_id` | Set only after authentication has established them. An authentication denial clears both. |
| `count` | Attempts folded into the row. |

A forwarded address is stored only when the immediate peer is a configured trusted ingress and the header has one address. Any other origin is `unavailable`, which is distinct from `suppressed`.

The request path enqueues. It does not write SQLite. The stored row has no password, token, header, query string, or raw URL.

## Aggregation and caps

These numbers are Sensor Platform defaults.

- One open row per context and 10-minute window.
- The first 32 trusted addresses in that window stay individually. Later addresses increment one suppressed row. The set is read from the database, so a restart does not start the 32 over.
- One flush writes at most 256 aggregate keys. The remainder stays queued and is written on a following flush. Dropping that remainder sets the collector loss counters.
- Retention is 30 days, measured from `occurred_at`.
- The store holds at most 50,000 rows: 45,000 authentication and authorization denials, and 5,000 credential and policy rows. Denial eviction does not remove credential or policy rows to make room.
- Denial events and protected events use separate queues of 4,096 and 1,024. A full denial queue increments `denial_dropped_since_start` and does not take a protected slot.

## API and Web

`GET /api/v1/security/audit` accepts `kind`, `outcome`, `protocol`, `operation`, `reason`, `source_state`, `context`, and `service_id`, and uses the snapshot pagination contract. Unknown filter values are rejected.

The shared Audit table shows service, protocol, kind, outcome, operation, reason, source, and count. A row expands to first seen, last seen, mechanism, and established identity. Legacy rows are marked Historical. Suppressed sources read as additional sources. Unavailable sources read as Unavailable.

## Migration

Existing rows gain null context columns and then `context=legacy`, `source_state=unavailable`, and `first_seen=occurred_at`. Their counts stay. An older image can still insert the original six columns. Nginx history is not imported.

## Measured behavior

A development run aggregated 800 denial events, 40 addresses repeated across 20 flushes, into 33 rows. The SQLite file was 49,152 bytes. The rollback journal and WAL were empty after commit. Those writes took 0.405 seconds. Peak traced Python allocations for that run were about 1.1 MB. One thousand in-process queue submissions took about 10 microseconds each and did not touch the database. This is a local fixture, not a deployment measurement. It does not include WAL growth under a long-lived Hub process.

## Limitations

- A scan that arrives first can occupy the 32 recorded addresses for that window. Further addresses remain visible only as a suppressed count.
- Events still in memory when the process stops before a successful flush are a reported loss, not reconstructed history.
- The device token check distinguishes a missing bearer (`credential_missing`) from an unrecognized token (`credential_unrecognized`). A deactivated node is `not_authorized` and can name the node because the token already matched.
- Regional login failure does not record the username that was offered.
- MQTT connect denials are not submitted.
