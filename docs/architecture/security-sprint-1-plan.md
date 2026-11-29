# Security & Traceability Sprint 1 implementation plan

**Status** — Approved and implemented. Multi-service identity and telemetry are recorded in [SP Security multi-service foundation](./security-multiservice-foundation.md).

**Architecture** — [ADR 0004 — Sensor Platform Server Architecture and Product Independence](../adr/0004-sensor-platform-server-architecture.md)

## 1. Shared foundation and dependency direction

| Boundary | Responsibility |
| --- | --- |
| `packages/sp-security/` | Installable `sp-security` distribution exposing `sensor_platform.security`. Owns principal, credential, role, policy, binding, condition, usage and audit models. Includes shared persistence schema and migrations, aggregation and trusted IP parsing, read-only API schemas and handlers, and shared tests. Prefer PEP 420 implicit namespaces when multiple distributions contribute to `sensor_platform`. |
| `packages/sp-security-web/` | Independently built browser module with Overview, Principals, Credentials, Roles, Policies and Audit views. Accepts an authenticated request function, session lifecycle and navigation mount from its host. |
| Local adapter in `hub/bootstrap/` and Regional adapter in `regional/hub/` | Map existing auth outcomes, administrator authorization, legacy credential sources, effective grants, ingress trust, storage and request lifecycle to SP interfaces. Preserve distinct verifiers, OPA policies, resource filters, direct device or peer checks, and existing PR #86 workflows. Outbound client adapters report separately from inbound APIs. |
| Existing Local and Regional Web shells | Mount the same module and supply each shell's existing session handling, request function and branding. |

dBmap depends on SP. SP imports neither Hub's `app` package and assumes no dBmap credential source, environment key, policy, legacy table, or Community service. Use neutral SP naming for new platform-owned interfaces, metrics and configuration. Each deployment retains its own storage, credentials, trust and policy authority.

## 2. Deliver in four slices

### SEC-0 — Package, source adapters and migration foundation

- Define method-neutral credential and principal IDs. Allow multiple independently tracked credential generations per principal and reserve room for overlapping validity. Record purpose, authentication method, direction, status and provenance.
- SP owns the additive Security tables and migration versions. Each Hub invokes those migrations against its own database and adapts its authoritative sources. Legacy verifiers and credential stores retain ownership of verification and mutations. Keep the new Security read path independent of the legacy table layout.
- Project existing inventory with an idempotent backfill. Use source-supported IDs or private generation references, and create a new inventory ID on observed replacement. Preserve known creation, creator, last rotation, expiry and rotation due metadata. Leave missing values unknown. Enrollment and backfill times cannot stand in for credential creation or rotation. Test old application images against the additive schema and record coverage gaps on re-enable.
- Build the Python wheel and immutable Web bundle once per revision. Feed those exact local artifacts to the neutral reference app and to both Hub and Web image builds, using a narrow artifact build context. Verify their hashes in CI. Keep normal product deployment topology and runtime secrets out of build inputs. CI artifacts remain internal.

### SEC-1 — Credential inventory, usage and audit

- Count a request once after the existing path authorizes it and its successful response completes. Use explicit hooks for successful credential exchanges and keep outbound client success distinct from inbound observed usage. Show coverage by source, including unsupported broker or optional service paths, known drops and outage gaps. Distinguish unknown historical metadata, no observed use during covered collection and unavailable tracking.
- Store last successful authorized use even when an address is unavailable. Keep at most five unique recent trusted IPs per credential. Track first and last use within each retained record and its successful request count. Evict the least recently used address. A returning evicted address starts a new record. Preserve the timestamp of the last trusted address independently of the last successful request.
- Use bounded nonblocking queues and a single logical collector per deployment to order events across workers. Flush batches in short, idempotent transactions. Preserve committed state across restart, report queue or flush loss where known, and cap retries and memory. Keep synchronous telemetry writes off normal request handling.
- Use bounded audit retention and rate-limited, aggregated failure records with suppression totals. Include observable credential lifecycle events, privileged inventory reads and selected policy failures. Use sanitized reason codes and route names. Exclude tokens, verifiers, password material and raw request headers and bodies.

### SEC-3 — Read-only role and policy visibility

- Register shared administrator-only GET operations under `/api/v1/security` for inventory, principals, credentials, roles, policies, bindings, conditions and audit. Require the existing human administrator path and an explicit policy allow for the new resource. Reuse the Hub pagination and snapshot contract, send no-store responses and clear sensitive view state on sign-out or authorization loss.
- Expose existing effective permissions with predicates and provenance, including handler-level filtering and direct machine checks where applicable. Distinguish enforced, defined but unreachable and unsupported rules. Show revision verification state. Keep the inventory projection out of existing authorization decisions.
- Use the shared Web views in both shells. Credential detail includes lifecycle metadata, coverage, last successful use and per-IP history. Keep existing administrative controls and workflows unchanged.

### SEC-4 — Read-only access conditions and trusted IP attribution

- Represent principal- and credential-level conditions with enforcement state. Support describing existing scope predicates and future IPv4/IPv6 address or CIDR lists. Sprint 1 adds no allowlist enforcement.
- Establish the original peer or an independently trusted ingress identity before consuming forwarded client addresses. Accept only the address asserted by explicitly trusted ingress that overwrites the incoming value. Treat unverified origin as unavailable. Normalize IPv4, IPv6 and IPv4-mapped IPv6 consistently. Preserve current HTTPS behavior and logging consumers.

## 3. Verification and rollout gates

| Gate | Pass condition |
| --- | --- |
| Clean Consumer | A minimal neutral app installs the prebuilt artifacts without dBmap source or dependencies. It uses synthetic identities, a local store and a neutral shell to exercise migration, authorized use, telemetry, read-only API and Web rendering. |
| Local and Regional compatibility | Both build and run with the same wheel and Web bundle exercised by the Clean Consumer. Compare the shared API schemas and artifact hashes. Run profile-specific tests for the existing human and machine auth paths, ownership and resource filters, policy outage behavior, credential operations, registration and sync. Verify that existing admin, viewer, member, device and peer decisions are preserved and that only authorized administrators can read Security data. |
| Data and operating behavior | Verify migration idempotency, unknown fields, generation replacement, revocation and stale source projection, pagination, concurrent ordering, IP eviction, retry, restart and queue saturation. Verify address handling through trusted ingress and rejection of untrusted forwarding input. Measure SQLite lock impact and request latency and verify bounded writes with representative workloads. Use test credentials and disposable stores. |
| Release boundary | Keep deployments, wire protocols and firmware unchanged. Validate prior images with additive tables and telemetry disabled, and expose any known gap upon re-enable. No external artifact publication. |

## 4. Sprint 2 and decisions

Sprint 2 can add authorized creation, rotation with overlap, expiration, revocation, principal and policy administration, allowlist enforcement, alerts and renewal through the same credential generations, condition types, events and package interfaces. These capabilities remain outside Sprint 1.

**Approval** — The owner approved Sprint 1 implementation, including the package locations and namespace. Local functional acceptance is recorded in the [verification notes](../../tests/sp_security/README.md).

**Resolve during implementation** — Confirm supported builder wiring for local artifacts and measure collector batch, queue and retention limits before rollout. Use the reviewed starting defaults of a 10-second flush interval, audit retention of 30 days or 50,000 events per deployment, and IP retention of 30 days of inactivity. Review privacy and capacity before adopting these as deployment defaults. Confirm trusted ingress configuration against both test deployments.

**Future SP Governance & Licensing** — Resolve ownership, contributor rights, dependency licensing and commercial redistribution separately. Preserve applicable notices and licenses. This work does not block authorized internal development. Public publication requires separate authorization.
