# Hub SQLite lock assessment

On 4 December 2026 at 16:08:18 CET the Local Hub logged `SQLITE_BUSY`
as `database is locked` on the node-list SELECT and on the Device Monitor
`BEGIN IMMEDIATE`. At 16:08:32 the node list returned 200. The logged
failures identify the waiting operations. The lock holder and journal mode
at the incident are unknown.

The lifecycle lock serializes device-scoped writes with permanent deletion.
The monitor acquires it before reading its checkpoint and iterating active
devices. It keeps it through transition writes, per-device pruning and the
checkpoint commit. Bulk maintenance runs in a later transaction. Reported
state and security/audit storage are also write paths. The current cycle
duration combines lock wait, work before commit and storage effects.

## Proposed order

1. Measure monotonic wait-to-acquire, lock-hold and commit durations separately.
   Attribute each span to a bounded operation label such as monitor sampling,
   MQTT ingest, retention or deny/audit batch. Record SQLite result codes,
   batch sizes and request/operation correlation identifiers without payloads.
2. Shorten writer transactions. Move preparation and reads outside the writer
   window where safe. Revalidate device lifecycle and checkpoint inputs after
   acquiring the write lock. Batch queries for latest samples and move
   per-device and bulk pruning to bounded maintenance transactions after the
   checkpoint commit. Measure index and query changes with representative
   retained history. Preserve deletion, replay and checkpoint guarantees.
3. Reproduce concurrent node-list reads, MQTT writes, monitor sampling and
   retention in a disposable database. Compare rollback journal and WAL on
   the deployment filesystem, including commit latency, checkpoint growth,
   backups and restart recovery. Consider a bounded retry for an idempotent
   short-lived read or an explicit temporary-unavailable response for a
   confirmed busy condition. Preserve auth, unrelated errors and write
   idempotency.

Release criteria include reduced lock hold time and fewer failed reads under
the same contention, no lost transitions, and preserved device deletion and
audit coverage. Implementation is pending owner review.
