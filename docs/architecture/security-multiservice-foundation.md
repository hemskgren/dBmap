# SP Security multi-service foundation

**Status** — Implemented on `sp-security-multiservice-foundation`, not merged.

**Authoritative decisions** — [ADR 0001](../adr/0001-sensor-platform-architecture.md) and [ADR 0004](../adr/0004-sensor-platform-server-architecture.md).

Operator behavior is in [SP Security operations](../security-operations.md). This note records the boundary the code implements.

## Identity

Env-backed credentials named in schema version 1 use a stable id, principal id, generation, and generation epoch. The secret stays in the environment variable named by `secret_env`. Each service binds that tuple to the secret it actually loaded and stores only a MAC digest in its own database, keyed by the existing per-database `sp_security_key`. That key is not distributed.

An epoch is unique among credentials in one configuration file. In a service database, a stored generation number and a stored epoch each belong to one identity for that credential. A later file that pairs a stored generation with a different epoch, or a stored epoch with a different generation, does not create a binding. The state is `unavailable`, usage is not attributed to the new pair, and the earlier row stays. Restarting the same generation, epoch, and secret remains `established`. A rotation uses a new generation and a new epoch together.

Database-backed users, sessions, enrolled Hubs, and device credentials stay in their current tables. Regional bootstrap accounts can receive a configured principal id at insert time. An existing user id is not updated.

Without the configuration file, credential ids remain the current MAC UUIDs.

## Telemetry

Each service runs the existing collector against its own database. There is no shared telemetry store and no Security container. Read routes stay on `/api/v1/security` unless that service's participant `base_path` says otherwise. `GET …/telemetry` is usage only. Inventory status still comes from the service that holds the secret.

Cross-service sums are not produced. `correlation` is `unverified`.

## Authorization

OPA remains the decision engine. `security.read` is an explicit administrator action in both policy packages. The administrator wildcard is unchanged, so viewers and members stay denied. Each service enforces the read routes itself.

OPA decision logs stay off. A policy outage or a non-boolean decision increments the service's policy-unavailable counter. That counter is not a generic HTTP 503 tally.

## Future work: federated human identity

Regional username and password authentication is transitional. The intended direction is federated human identity for people, while API and service credentials remain deployment-managed. This package does not implement federation, an identity provider, or extra password administration. Password lifecycle stays the current Regional account behavior.

## Later composition

Observation and Event are expected dBmap deployment components. Track, Map, and Weather stay optional. Those choices do not apply to every Sensor Platform product. This foundation does not rename Analysis or extract those modules. A later service mounts the same package, its own database, and its own participant path.

## Verification limits

Package tests cover two processes, separate SQLite files, secret mismatch, rotation, rollback, database replacement, unsupported schema versions, bounded binding rows, and secret-free identity payloads. A local fixture of 500 repeat binding checks against in-memory SQLite took 0.063 seconds (about 0.13 ms each) on the development machine. That is a startup-style check, not a per-request cost, and it is not a deployment measurement. The tests do not measure production OPA latency or a long-running deployment. The Sprint 1 ingress notes remain the workload record for the collector defaults: 10-second flush, 4,096-event queue, 30-day usage and audit retention, five addresses per credential. Binding rows keep the generations named in the current file plus at most 20 older rows per credential.
