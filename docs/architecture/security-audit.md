# SP Security audit

**Status** — Implemented in `sp-security` and `sp-security-web`. Local and Regional authentication and authorization paths submit into it. MQTT authentication denials are ingested only from the telemetry plugin, and only when the broker delivers them.

**Capability** — [SP Security](./security.md). Successful use remains a usage record. A credential lifecycle event and a policy outage are audit rows. They use the same collector as denials and a separate queue, so a denial flood does not discard them by filling the denial queue.

## What a row records

`occurred_at` is the last event time in the row. `first_seen` is the first. The window is a fixed 10-minute boundary: the Unix timestamp rounded down to 600 seconds. The same instant always selects the same window across flushes and process restarts.

| Field | Meaning |
| --- | --- |
| `service_id` | The application service that owns this database. Both Hub compositions use `hub`. Protocol `mqtt` does not replace it. A stored `regional` value is rewritten to `hub` with its aggregate key. Rows with no service identity stay unchanged. |
| `protocol` | `https` for Hub and Regional paths. `mqtt` is used for broker authentication denials observed by the telemetry plugin. |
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

The unit fixture still aggregates 800 denial events, 40 addresses repeated across 20 flushes, into 33 rows. That SQLite file was 49,152 bytes, with an empty journal after commit.

A disposable Hub image, not the running installation, was measured on 2 December 2026. MQTT, Device Monitor, and the weather worker were turned off for that process. Authorization used the acceptance policy stub rather than OPA. The collector interval was held so the burst could fill the production-sized queues before a flush. The package default remains 10 seconds. SQLite journal mode was `delete`. WAL was not enabled. Journal sizes are the largest file sizes a 1 ms poll observed. RSS is the whole Hub process.

The same request mix on an empty database, 8 workers, 200 successful sessions and 2,000 authentication denials across 200 forwarded addresses:

| Profile | Image | Requests/s | p50 / p95 ms | CPU seconds | RSS change KiB | Database bytes | Peak journal bytes |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |
| Local | previous | 280.22 | 27.97 / 35.69 | 11.587 | 101,128 → 115,636 | 487,424 | 21,032 |
| Local | this change | 278.96 | 28.06 / 35.42 | 11.636 | 101,392 → 116,024 | 512,000 | 29,240 |
| Regional | previous | 262.43 | 28.21 / 51.86 | 12.359 | 127,552 → 143,068 | 339,968 | 49,760 |
| Regional | this change | 260.80 | 28.30 / 51.74 | 12.370 | 127,720 → 142,836 | 372,736 | 49,760 |

Request latency and CPU were effectively unchanged. After the mix, 5,000 further denials were submitted while the writer was held. Both images filled a 4,096-event relay and reported loss. The previous image keeps denials, usage, and protected events on one relay, and the policy and credential events submitted at that point were not stored. This change kept both on the protected relay, kept the successful-use row, and stored 4,196 denial attempts in 35 rows, including 1,680 suppressed-source attempts. A successful session submitted while the denial relay was full still returned in about 5 ms locally and 7 ms regionally.

The retention run inserted 45,052 events into the production caps, then ran the same request mix. The write took 23.4 seconds locally and 23.7 seconds regionally. The database reached 24,956,928 bytes locally and 24,813,568 bytes regionally. The polled journal peaked at 70,280 bytes and WAL stayed absent. Denial rows were held at 45,000 while 46,973 denial attempts remained. Thirty credential rows and 30 policy attempts stayed. The legacy row stayed. Process RSS peaked at about 214 MiB locally and 207 MiB regionally while the seed objects were in memory, then the request mix itself stayed near 120–148 MiB.

The previous Local and Regional images started on a copy of that migrated database. Authentication still returned 200 for the fixture administrator and 401 without a credential. Credential usage remained, the protected credential row remained, and each previous image added an audit row through the original six columns. Starting this change again marked those rows `legacy`, kept their counts, and left denial rows at the 45,000 cap. These are single disposable runs, not a long-running deployment and not a measurement of Nginx, OPA, or MQTT.

## Limitations

- A scan that arrives first can occupy the 32 recorded addresses for that window. Further addresses remain visible only as a suppressed count.
- Events still in memory when the process stops before a successful flush are a reported loss, not reconstructed history.
- The device token check distinguishes a missing bearer (`credential_missing`) from an unrecognized token (`credential_unrecognized`). A deactivated node is `not_authorized` and can name the node because the token already matched.
- Regional login failure does not record the username that was offered.
- MQTT connect denials are submitted only when the telemetry plugin observes `MOSQ_EVT_DISCONNECT` with `MOSQ_ERR_AUTH`. A denial whose client id is null is not delivered to any plugin and is not reconstructed. The reason stays empty unless the client presented no username (`credential_missing`). Disabled, unknown, and bad-password results are not distinguished.
