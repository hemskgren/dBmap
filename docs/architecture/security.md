# SP Security

**Status** — Inventory, usage, trusted-ingress attribution, and contextual audit aggregation are implemented. MQTT authentication evidence for credentials the Local Hub issued is implemented in that Hub's collector. The running broker does not load it until a separate deployment approval. A denial is ingested only when that broker delivers it.

**Decisions** — [ADR 0001](../adr/0001-sensor-platform-architecture.md) and [ADR 0004](../adr/0004-sensor-platform-server-architecture.md). Operator procedures are in [SP Security operations](../security-operations.md). MQTT evidence is in [MQTT credential visibility](./security-mqtt.md). Audit behavior is in [Audit](./security-audit.md).

## Responsibilities

| Boundary | Responsibility |
| --- | --- |
| `packages/sp-security/` | Installable `sp-security` distribution exposing `sensor_platform.security`. Owns principal, credential, role, policy, binding, condition, usage, and audit models. Includes shared persistence, aggregation, trusted IP parsing, read-only API schemas and handlers, and shared tests. |
| `packages/sp-security-web/` | Browser module for Overview, Principals, Credentials, Roles, Policies, and Audit. The host supplies the authenticated request function, session lifecycle, and navigation. |
| Product adapters | Map existing verifiers, authorization, credential sources, ingress trust, and storage onto those interfaces. Local Hub lives in `hub/`. Regional Hub lives in `regional/hub/`. Observations mounts the same package on `observations.db`. Operations does not host a Security database. |
| Web shells | Mount the same module and keep their own session handling and branding. |

Products depend on SP. SP does not import a Hub application, a product credential source, an environment key, a product policy, or a Community service. Local and Regional each mount this same package and the same Web module on their own database. They do not keep a second collector, audit schema, migration, read API, or Audit view. Observations does the same on its own database. Operations does not. There is no shared Security database and no Security container.

## Service ownership

`SP_SECURITY_DOMAIN`, when set to a valid identifier, is the runtime domain for every SecurityHost operation that reads the loaded configuration: inventory binding, usage, audit context, participant reporting, and runtime status. An empty or invalid value makes that load invalid. The JSON `domain` is not used as a fallback. When the variable is absent, the JSON `domain` remains in effect, which is how Regional keeps `regional`.

`service_id` is the application service that owns that Security database, collector, retention, and API. The participant field `service` is the same owner and selects that process's `base_path`. The deployment role names the composition, `local` or `regional`. The security domain names that composition's security boundary. The service identity names the application inside the domain. Both Hub services use `hub`. Observations uses `observations`. Operations does not host a Security database. Audit rows store that owner. Filtering `service_id` searches one database. It does not name a protocol, a broker, or a deployment role.

A Regional database that stored `service_id` `regional` rewrites those audit rows to `hub` when the Regional Hub starts. Every affected aggregate key is checked before a row changes. A key that does not start with the stored service identity aborts that transaction, so an earlier row is not left rewritten. Rows that already share the resulting key keep one row and the combined count. Rows with no service identity stay unchanged. Usage rows, credential ids, and the domain are not rewritten. The running service accepts `hub` only.

The Web module reads every configured participant through its same-origin `base_path`. Overview shows the domain, the participant count, and the presenting Web bundle revision once, then each participant's own identity, package version, content revision, application revision, contract, configuration, collection, and last flush. Broker fields appear only when that participant's overview includes them. One failed participant stays marked unavailable, unauthorized, or unsupported, and the others remain. Usage from those services is not added together. `correlation` stays `unverified`. The Local Hub file lists `hub` and `observations` so discovery can reach both. The Observations file lists only `observations`. The Regional file lists only `hub`. Services adds usage detail when more than one participant is configured.

Each participating application service hosts its own `SecurityHost`. Observations hosts one on `observations.db`. Operations does not host one yet. The Hub does not collect Observations telemetry.

With multiple participants, Policies also reads each service's catalog from its own `base_path`. Each catalog retains its own pagination, snapshot, and authorization. Observations describes Map Objects actions, while the Local OPA policy supplies the authorization decisions.

Mosquitto is an integration exception inside the Local Hub credential authority. It is not a participant and it does not host a collector. The broker process is the event origin. The Local Hub remains the credential authority, the collector, and the storage owner for device MQTT credentials. Those rows keep `service_id` `hub` and `protocol` `mqtt`. The distinction is recorded in [MQTT credential visibility](./security-mqtt.md). Regional Hub omits broker fields. This exception is not the pattern for Observations or Operations.

The `sp-security` core has no MQTT dependency. The `mqtt` extra adds `paho-mqtt`. Local Hub and Local Observations install that extra. Regional Hub installs the core without it. Local Observations connects to the broker with its own client and records use of that credential through its SecurityHost when the subscription succeeds. It does not collect broker authentication telemetry. That collector stays on the Local Hub for Hub-issued device credentials.

## Identity

Configured credentials use schema version 1. A row names a stable id, principal, purpose, method, direction, generation, and epoch. The secret stays in the environment variable named by `secret_env`. Each service stores only a MAC digest of the secret it loaded, keyed by that database's `sp_security_key`. That key is not distributed.

An epoch is unique in one configuration file. A stored generation and a stored epoch each belong to one identity. A later file that pairs a stored generation with a different epoch, or a stored epoch with a different generation, does not create a binding. The state is `unavailable`, usage is not attributed to the new pair, and the earlier row stays. Restarting the same generation, epoch, and secret remains `established`. A rotation uses a new generation and a new epoch together.

`established_at` is the time this database first bound that generation and epoch to the secret loaded for it. It is kept on later starts. A new generation and epoch receive a new timestamp. It is not the time the secret was created, the first successful authentication, or a rotation. `created_at` stays empty unless the product recorded credential creation separately. A secret that does not match the stored digest does not receive the existing timestamp.

Database-backed users, sessions, enrolled Hubs, and device credentials stay in their current tables. Without the configuration file, credential ids remain MAC UUIDs. A Regional password account uses the account row's creation time. An enrolled Hub uses its persisted credential-created audit event for creation and its credential-rotated event for rotation. A rotation does not replace the creation time. When that creation event is absent, creation stays unknown. Enrollment and backfill times are not credential creation or rotation times. Missing lifecycle values stay unknown.

Usage from two services is not added together. `correlation` is `unverified`. Matching ids, generations, and epochs are not evidence that the secrets are the same.

## Usage

A request is counted once, after the existing path has authorized it and the successful response has completed. Outbound client success is separate from inbound usage. `Use.occurred_at` is that success time. `last_success`, `first_seen`, and `last_used` store it, and `last_success` still moves only forward. A missing `occurred_at` stays the flush time. A time more than two minutes ahead of the collector is rejected and counted. The same rule applies to HTTPS and MQTT. The collector keeps the last successful use when no address is available, and at most five unique trusted addresses per credential. A returning evicted address starts a new address record. Addresses expire after 30 days without use.

Collection is asynchronous. The request path enqueues. One logical collector per database flushes short idempotent batches. The queue holds 4,096 events. The flush interval is 10 seconds. A full queue or a flush that exhausts its retry window reports loss. Restart keeps committed rows and drops anything still queued.

## Audit

Audit rows keep the event time, service, protocol, kind, outcome, mechanism, operation, reason, trusted source, and count. Authentication failures do not receive a principal or credential. The aggregate, caps, and measured limits are in [Audit](./security-audit.md).

## Read API

Administrator-only GET routes live under `/api/v1/security` unless a participant `base_path` says otherwise. They expose inventory, principals, credentials, roles, policies, bindings, conditions, and audit. Responses are `no-store` and use the Hub pagination and snapshot contract. The inventory projection does not grant access. OPA `security.read` is an explicit administrator action. Viewers and members remain denied. Each service enforces its own reads.

Overview reports `contract_version` separately from the installed artifact. `sp_security_version` and `sp_security_revision` come from the installed `sp-security` distribution. The revision is written when the wheel is built, from the package sources, and is not hashed again at request time. `application_revision` is the application image's git commit when that build supplied a 40-character revision. `sp_security_web_revision` is absent from the API process. The running Web module fills it from the revision written into that module when `sp-security-web` is built. A missing value stays absent. Identical SP sources report the same content revision in every composition.

Effective permissions are described with predicates and provenance, including rules that are enforced, defined but unreachable, or unsupported. Access conditions can describe current scope predicates. Address and CIDR allowlists are representable and are not enforced.

Trusted source attribution accepts an address only from configured ingress that overwrites the forwarded value. Any other origin is unavailable. IPv4, IPv6, and IPv4-mapped IPv6 are normalized.

## Not implemented

These remain specified or deferred. They are not part of the running package:

- Operations hosting a SecurityHost, collector, and API on its own database. The participant mechanism already exists. That integration is separate work.
- Credential administration: authorized creation, overlapping rotation, expiration, revocation, and renewal through the existing generation model.
- Principal and policy administration, allowlist enforcement, and alerts.
- Federated human identity. Regional username and password authentication stays the current account behavior.
- A shared telemetry store across services.

Historical MQTT activity is not backfilled.

## Verification

Clean Consumer verification installs the built wheel and Web bundle with no product source. It uses synthetic identities and a local store to exercise migration, authorized use, telemetry, the read API, and Web rendering. Local and Regional compatibility tests use those same artifacts and keep their existing authentication and authorization decisions. Prior images must open the additive tables. Disabled telemetry must surface as a coverage gap on re-enable.

Package tests cover two processes, separate databases, secret mismatch, rotation, rollback, and secret-free identity payloads. A local fixture of 500 binding checks against in-memory SQLite took 0.063 seconds on the development machine. That is a startup-style check, not a production latency measurement.

## Open decisions

- Ownership, contributor rights, dependency licensing, and commercial redistribution stay under future SP governance. Public publication requires separate authorization.
- The operating collector defaults are a 10-second flush, a 4,096-event queue, 30-day usage and audit retention, a 50,000-row audit cap, and five addresses per credential. A privacy and capacity review before treating those numbers as permanent deployment defaults is still open.
- Pinning artifact channels, support windows, and a long-term repository split stay deferred in ADR 0004.

The package locations and namespace were accepted. Local functional acceptance is recorded in [tests/sp_security/README.md](../../tests/sp_security/README.md).
