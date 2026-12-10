# ADR 0004 — Sensor Platform Server Architecture and Product Independence

**Status** — Accepted  
**Date** — 2026-11-29  
**Extends** — [ADR 0001 — Shared Sensor Platform architecture](./0001-sensor-platform-architecture.md)

## Context and decision

Sensor Platform (SP) is the product-independent technology platform for reusable firmware and server capabilities. dBmap is one product consuming SP. Future commercial, industrial, enterprise and government products must be able to consume SP without a dBmap fork, source relabeling, or Community infrastructure.

Maintain one implementation per reusable platform capability. SP owns reusable mechanisms, neutral contracts, shared models and engines, reusable UI components, and their compatibility tests. Products depend on SP and supply product schemas, policies, workflows, branding, and compatibility mappings. Optional SP domain modules depend on SP core interfaces. Platform components must have no dependency on product implementations.

## Package and build boundaries

Start independently buildable server packages under `packages/`. The packages are `packages/sp-security/` and `packages/sp-security-web/` (`sensor_platform.security`), `packages/sp-device-monitor/` (`sensor_platform.device_monitor`), and `packages/sp-device-management/` (`sensor_platform.device_management`). Use independently buildable and installable Python distributions. Prefer PEP 420 implicit namespaces when multiple distributions contribute to `sensor_platform`. Use product-independent SP naming for new packages, service artifacts, configuration, metrics, contracts, and platform-owned interfaces. Keep the existing firmware platform structure and Hub and Web applications in place.

`sp-device-monitor` owns connectivity sampling, availability, Hub gaps, retention, the monitor schedule, and the read-only Device Monitoring API. `sp-device-management` owns administrative enable and disable, including the commit order with the monitor boundary and broker compensation, plus installation field checks. `sp-security` owns the Mosquitto dynamic-security client, ACL updates, and broker read-back. The Local Hub remains the host: it keeps the Node row, device-management API, route mounting, authorization, product topic ACLs, broker settings, and startup. Regional proxies lifecycle and installation to that Local Hub. Registration, provisioning, ownership, firmware, and the Node schema stay in the Hub until a separate extraction is approved. None of these packages imports the Hub or dBmap. They run in the existing Hub process and database. They do not add a service, container, or database.

Both dBmap Hub builds will consume the same installable Security package. Both Web builds will package the same Security module, with their host shells providing authenticated requests, session lifecycle and navigation. Use narrow build inputs for shared packages and exclude deployment secrets and runtime data. Keep interfaces and dependency metadata suitable for future independent SP repositories, builds, releases and distributions.

When practical, build a service image once and use the same digest across compatible deployments, with capabilities and adapters selected at runtime. Image sharing leaves credentials, trust roots, policy authority, storage and access boundaries independent.

## Clean Consumer verification

Clean Consumer verification is a permanent platform acceptance criterion. Build, install and test reusable SP artifacts in a clean environment without dBmap source code or product dependencies. For Security Sprint 1, use a minimal neutral reference consumer with synthetic identities and local test storage. It must exercise the same built Python package and Web module used by Local and Regional.

Keep separate compatibility tests for both dBmap deployments. CI should verify the shared contracts and packaged artifacts across both compositions, and exercise the existing authentication, authorization and integration paths with test credentials and isolated storage. Version public contracts and document supported combinations and upgrade expectations so SP and its consumers can release and upgrade independently.

## Gradual convergence and deployment independence

Assign ownership by responsibility. As capabilities are developed or revised, converge the following reusable mechanisms and neutral contracts into SP:

- MQTT connectivity, protocol keepalive, application heartbeat, reconnect behavior, transport and access-control primitives.
- HTTPS device communication, Desired and Reported State, and configuration reconciliation.
- Device identity, registration, provisioning, health, availability and diagnostics.
- Firmware OTA and lifecycle management.

Products supply product-specific schemas, configuration payloads, policies, workflows and wire mappings. Existing dBmap names, formats and endpoints can remain supported through compatibility adapters. The adapter owns the legacy mapping; the reusable mechanism remains a platform responsibility. These extractions are outside Security Sprint 1.

Product identity, operational topology, capability selection and participation in data sharing are separate concerns. Local and Regional may remain existing dBmap deployment compositions. ADR 0001's Community and Enterprise profiles remain deployment configurations of versioned artifacts. Sprint 1 introduces no formal profile system. SP must support private operation without dBmap accounts, Community membership or infrastructure, product-specific endpoints, product branding, or mandatory external telemetry.

The deployment role names the composition. The security domain names that composition's security boundary. The service identity names the application service inside the domain. The same application uses the same service identity in every composition. A Hub is `hub`. An Observations service is `observations`. An Operations service is `operations`.

Service and endpoint monitoring is reusable Sensor Platform work, separate from a deployment role. The provisional package name is `sp-service-monitor`. It is not implemented here. A consumer supplies the services, endpoints, and protocols to observe, including HTTP, HTTPS, and MQTT where that consumer uses them, and whether an endpoint is internal or external. The platform mechanism owns the probe, response time, schedule, timeout, bounded retention, and its API and Web representation. Each deployment keeps its own monitoring state and storage. Product health criteria and deployment configuration stay outside the platform core. dBmap Operations remains a product consumer of that mechanism. The design is recorded for later work and does not add a broker, a Regional Operations service, or a change to current probe intervals.

## Security Sprint 1

SP owns the shared inventory models and migrations, principal and credential representations, usage collection and aggregation, source IP handling, audit definitions, read-only API schemas and handlers, reusable Web components, and shared tests. Keep domain logic independent of either Hub application. Inject credential projections, authorization context, trusted ingress configuration, and persistence and telemetry bindings. Apply shared additive Security migrations within each deployment's own database, with legacy credential stores remaining authoritative.

dBmap adapters retain existing authentication and authorization decisions, legacy credential sources and product integration. Preserve PR #86 deployment behavior and the reviewed operational safety constraints. The new administrative endpoints and views are read-only and administrator-authorized. Usage tracking distinguishes inbound observations from outbound client activity, keeps bounded per-credential source history and audit retention, and avoids synchronous telemetry writes in normal requests. Inventory and telemetry must protect secrets and distinguish unknown history from unavailable coverage. Sprint 2 extends the same SP foundation. Implementation awaits separate approval. See [SP Security](../architecture/security.md).

## Observation and future capabilities

A future SP Observation service owns the common envelope, validation, ingestion, lifecycle, filtering, quality contracts, persistence, queries and diagnostics. Optional domain modules provide reusable processing, such as acoustic signal-quality algorithms. Product adapters supply schema families, scoring, taxonomy and legacy protocol mappings. Local and Regional input or aggregation differences belong in adapters that preserve producer identity and provenance and respect explicit sharing boundaries.

Verify independence with a non-acoustic reference consumer when Observation is developed. Apply the same ownership and verification principles to Event & Track, Analysis, Archive & Replay, and other reusable capabilities. Observation extraction is outside Security Sprint 1.

## Licensing and open decisions

The SP licensing and commercial distribution model remains undecided. Preserve applicable copyright, attribution and third-party license notices. Maintain boundaries that permit independent licensing and distribution of SP, domain modules and products. Track ownership, contributor rights, dependency licensing and commercial redistribution verification under future SP Governance & Licensing. This work does not block authorized internal development. Public artifact publication requires separate authorization. A passing Clean Consumer build establishes technical independence only. This ADR changes no licenses.

Pinning artifact channels, defining compatibility support windows, and choosing a long-term repository split are deferred. ADR 0001 leaves the timing of legacy naming changes open. This ADR applies neutral naming to new platform interfaces and preserves current dBmap contracts through adapters. The exact composition and schema-extension mechanism for a future Observation service remain open.
