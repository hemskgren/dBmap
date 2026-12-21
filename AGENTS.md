# Agent working instructions (dBmap)

This file is the **canonical** repository-wide instruction set for AI coding
agents. Do not add parallel copies under `.cursor/rules` or other instruction
files unless the maintainers explicitly ask for them.

Human operators still follow `README.md` and `docs/`. Agents must follow both
this file and those docs.

Sensor families (Ear, Output, future products) and Hub / Analysis / web /
firmware all share these rules.

## What belongs in Git

- Git contains the product, automated tests, required fixtures, and lasting
  product documentation.
- Investigation findings, verification results, resource measurements, and
  development progress belong in existing GitHub issues.
- Raw diagnostics and installation-specific material stay local. Do not commit
  them, and do not open a pull request to preserve them. That includes
  consolidated Markdown investigation reports.
- Review the complete pull request diff and included history against main.
  Open only as many pull requests as the product changes justify.

## Documentation ownership

Product documentation describes the system as it is. That includes current
architecture and service responsibilities, implemented behavior, API and
protocol contracts, data ownership and persistence, configuration and
deployment, security and operational procedures, and actual limitations.
A reader should be able to understand it without knowing the development
history.

Do not use development phase names, temporary work-package names,
implementation progress, acceptance status, pull request numbers, or commit
hashes in ordinary product documentation.

GitHub Issues and Pull Requests are where roadmaps, planned work, technical
debt, implementation progress, acceptance and verification results, and
temporary development or deployment plans belong. Do not copy that tracking
into product documentation.

Architecture Decision Records may keep the decision, the rationale, the
alternatives, and the consequences, including an earlier decision. Release
notes and changelogs may keep historical change records.

When a change alters system architecture, service ownership, an API or
protocol contract, configuration, security, or operational behavior, update
the affected product documentation in the same change. The implementation
must not leave that documentation describing obsolete behavior. Correct or
remove a description that no longer matches the system. Do not leave the old
description in place with a phase note or a completion annotation.

## Where to learn the system

Start here, then go deeper only as needed:

1. `README.md` — purpose, layout, tests
2. `docs/local-deployment.md` — bring-up, `.env`, Hub host tools, destructive ops
3. `docs/connectivity.md` — HTTPS/MQTT topology; SQLite has **no** published port
4. `docs/protocol.md` — message and Hub list/pagination contracts
5. `docs/hub-api.openapi.yaml` — HTTP API shapes
6. `docs/authorization.md`, `docs/identity-and-operating-modes.md`, `SECURITY.md`
7. Domain docs as relevant (`docs/ear-test-runner.md`, `docs/observation-publish.md`,
   `docs/simulator.md`, `docs/health-and-availability.md`, ADRs under `docs/adr/`,
   `docs/sensor-platform-architecture.md`)
8. `docs/ear-usb-console.md` — EAR USB UART logs; always use an explicit
   `/dev/ttyACM*` / `/dev/ttyUSB*` (or `by-id`) when multiple ESP32s are attached

Do not invent endpoints, auth, or DB paths. Discover them from the docs and code.
Do not weaken existing security, authorization, or secret-handling requirements.

## Requirement validation and ambiguity handling

- Validate requested changes against the existing implementation before modifying
  functionality. Identify and report contradictions between the requirements and
  actual behavior.
- When instructions use terms such as "keep", "stay", "retain", or "preserve",
  verify that the stated behavior matches what is implemented today.
- Preserve existing functionality, feature availability, authorization, and
  architectural boundaries unless a change is explicitly requested. Distinguish
  UI restructuring from functional or architectural changes.
- Shared SP components can support different feature availability across Hub
  profiles. For example, an instruction to keep a feature Regional-only when the
  existing implementation is Local-only requires clarification before changing
  its placement.
- When requirements conflict, request clarification and wait for an explicit
  decision. Do not silently resolve contradictory architectural requirements
  through assumptions or implement speculative changes while awaiting clarification.

## SP API compliance and consumer responsibility

- All `sp_*` APIs must follow the established canonical SP API contracts,
  including pagination, filtering, sorting, response envelopes, authorization,
  and error handling. These are architectural requirements.
- Consumers must adapt to the canonical contract. Do not introduce or retain
  non-compliant legacy response formats without explicit architectural approval.
- When changing an SP API contract, identify and update affected repository
  consumers in the same implementation scope, including Web UIs, CLI tools,
  scripts, seed tools, simulators, tests, and other integrations.
- Resource selection controls must handle paginated collections correctly.
  Follow the pagination and completeness rules below.

## Shared SP Web components

- Reuse established shared SP Web components across Hub profiles. Avoid
  duplicating shared functionality in individual Hub applications.
- Use `sp-status-web` for contextual operation feedback in new and updated SP
  Web functionality (see `packages/sp-status-web/README.md`).
- Keep resource summaries, operation feedback, and background refresh state
  independent. Background refresh must never overwrite unrelated operation
  errors.

## Risk-based testing and resource efficiency

**Test the change, not the entire system.**

- Keep verification proportional to the actual scope, complexity, and risk of
  the change. Prefer targeted regression tests and reuse existing fixtures or
  mocks when they provide sufficient verification.
- Reuse existing verification evidence for unchanged functionality. Repeat
  successful tests only when subsequent changes invalidate their results.
- UI restructuring does not require requalification of unchanged backend or
  firmware functionality. API contract changes require verification of affected
  endpoints and consumers; unrelated subsystems need no additional testing.
- Avoid unnecessary firmware compilations, container rebuilds, full test suites,
  and repeated end-to-end workflows.
- Broader verification is appropriate when justified by actual architectural
  changes, security risks, cross-component dependencies, or identified
  regressions. Request explicit approval before starting expensive or
  long-running verification beyond the agreed scope.
- Treat development time, compute resources, and agent usage budgets as limited
  resources. Stop when the agreed acceptance criteria are satisfied, including
  the applicable quality requirements below. Report remaining verification gaps
  instead of automatically expanding the testing scope.

Effective testing depends on the risks addressed and the evidence produced.

## Local checks before pushing

- All code changes must pass local linting before they are committed or pushed.
  From the repository root, run `uv sync --group dev` to install the pinned
  toolchain, then run the same repository-wide Ruff check as CI,
  `uv run ruff check`.
- Run any additional lint, format, or type checks required for the affected
  components, along with their relevant tests. Fix failures introduced by the
  change and rerun the checks. If a required check cannot run or an unrelated
  failure remains, report it explicitly before pushing.

## Secrets and configuration

- Load local Hub settings from the project `.env` via established helpers
  (`scripts/lib/hub_cli.py` `load_project_env`, Compose env, documented CLI flags).
- Prefer `.env.example` as the key catalog. **Never** print, commit, paste, or
  log values from `.env` (tokens, MQTT passwords, CA keys).
- Default Hub client trust: `shared/trust/ca.crt`.
- Human datetime display may use `DBMAP_DISPLAY_TIMEZONE` (presentation only).
  APIs, MQTT, DB storage, and `--json` stay UTC ISO unless a tool documents otherwise.

## Operational safety (live systems)

Do **not** independently perform actions that affect live devices, physical
hardware, or running services unless the user explicitly requested or approved
them. Examples:

- OTA / firmware flash, erase, or promotion to Desired
- Device reboot, recovery, bootstrap-token replace, or credential rotation
- Desired/config/installation writes and Output commands (relay, audio)
- Home Assistant media playback or volume changes
- Destructive history or database operations (clear / prune / wipe)
- Stopping, recreating, or reconfiguring Compose services beyond what the user asked

Read-only inspection via documented APIs/CLIs is fine when the task needs it.
When unsure whether an action is live-affecting, ask first.

Read-only EAR USB console attach (115200) is allowed when the task needs live
firmware logs. Follow `docs/ear-usb-console.md`: require an explicit tty path
from the user when more than one device may be connected; never guess among
`/dev/ttyACM*`. Do not flash/erase/monitor-flash unless requested.

## Data-access decision procedure (mandatory)

When a task needs project data (observations, nodes, health, users, firmware,
Map Objects, etc.), choose the **lowest** numbered option that works:

### 1. Documented APIs and supported application interfaces

- Hub HTTPS API via Nginx (`/api/v1/...`), as in OpenAPI + `docs/protocol.md`.
- Observations service (`/api/v1/map-objects`). It starts with the default Compose project.
- Hub Web UI only when the task is explicitly UI work; for data investigation prefer API/CLI.
- MQTT is for devices/simulators and Hub ingest — not a substitute for admin data queries
  unless the task is about messaging itself.

Use existing auth: bearer admin/viewer tokens from `.env`, device tokens only for
device-scoped routes. Preserve OPA and Hub authorization behavior; do not bypass them.

### 2. Existing project scripts and tools (API-backed)

Prefer `scripts/*.py` and `scripts/lib/` that already speak the API with project config, e.g.:

- `hub_summary.py`, `hub_admin.py` — Hub/node status
- `hub_event_track.py` — observation list/watch/**summary** (retained-history lifecycle stats)
- `observation_publish.py`, `map_demo_helicopter.py` — analysis/map object publication
- `ear_audio_compare.py`, `ear_test_runner.py` (HTTP collection paths), `homeassistant.py`
- `hub_firmware.py` — firmware catalog/ops via API

Run them the way docs show (`uv run python scripts/...`), with `.env` + CA.

Inspect the selected execution path before running a tool. A script that supports
API-backed and DB-backed modes must use the API-backed mode unless DB access has
been explicitly approved.

### 3. Extend existing scripts/tools when they almost fit

If an API exists but the CLI/UI helper is missing a flag, summary, filter, or export:

1. Extend the **existing** script or shared helper (especially `scripts/lib/`).
2. Add/adjust tests under `tests/scripts/` (or the relevant package tests).
3. Use the extended tool to finish the original task.
4. Do **not** leave behind a one-off SQL snippet or disposable query when a
   reusable API-backed tool should own the capability.

If the API lacks a capability, investigate whether the API itself can reasonably
be extended before considering direct DB access. Do not assume that an API
limitation authorizes a DB workaround.

### 4. Direct database access — last resort only (approval required)

SQLite lives inside containers (`bootstrap.db` / `observations.db`). There is no DB port.
Direct DB access means raw SQL, `sqlite3`, ad-hoc `docker compose exec ...`, **or**
running any in-repo wrapper that opens the database file, including:

- `scripts/hub_device_admin.py` (Hub device wipe)
- `scripts/lib/ear_test/collect.py` SQLite reconcile helpers
- Any new or existing script that reads or writes Hub/Analysis SQLite outside the HTTP API

**Existing database wrappers are not exempt.** Explicit user approval is still
required before using them, including for read-only access.

**Before any direct DB access (read or write), stop and ask the user for explicit approval.**
Approval applies only to the specific operation, target, and scope described in
the request. Any material change requires renewed approval.
In that ask, include:

1. Why API + existing **API-backed** tools (and reasonable extensions) are insufficient
2. Exactly what data is needed and why
3. The precise read/write operation, which tool or SQL, target DB/file, tables/rows scope, and blast radius
4. Whether the proposed path is an existing wrapper or new ad-hoc SQL (prefer a documented wrapper **after** approval, not silent new SQL)

**Direct DB writes always require explicit approval.** Never silently bypass application
APIs, OPA policy, or Hub business logic for mutations.

## Read vs write

| Kind | Default path | Extra rule |
| --- | --- | --- |
| Read via API/CLI | Allowed when credentials and docs support it | Prefer read-only CLIs; say which tool/endpoint you used |
| Write via API | Only when the task requires it **and** it is not a live-affecting action unless requested/approved | Use documented admin routes; no speculative mutations |
| Read via DB (including wrappers) | **Approval required** | Ask first even for established wrappers |
| Write via DB (including wrappers) | **Approval required** | Treat wipe/clear/prune as destructive; follow `docs/local-deployment.md` |

## Pagination, snapshots, completeness, identity, time, quality

When fetching Hub list resources (`observations`, `users`, `groups`, and any future
paginated collections that share the contract):

- Honor `page` / `page_size` (max 500) and `order`.
- Freeze multi-page reads with `pagination.snapshot_id` from page 1.
- Verify completeness (`fetched` vs `total_count`); **do not** present partial history
  as complete retained statistics.

Keep these identity concepts distinct — they are **not** interchangeable:

- **Report / delivery identity** — used to de-duplicate individual MQTT report
  records when fetching (CLI: typically `node_id` + `sequence_number` when both
  are present). This collapses duplicate deliveries of the same report row.
- **Lifecycle / observation identity** — used for aggregation and unique counts:
  group by `(node_id, observation_id)`. PERIODIC reports do not create a new
  unique observation; follow `hub_event_track.py summary` / API field semantics.

Do not treat `sequence_number` as a substitute for `observation_id`, or the reverse.
Follow the actual API contract (`docs/protocol.md`, OpenAPI) and existing CLI behavior.

Also:

- Distinguish **raw report/row counts** from **unique lifecycle counts**.
- For observation lifecycle stats, match `hub_event_track.py summary` semantics
  (unique by retained `(node_id, observation_id)` even if START was pruned;
  completed = retained END/COMPLETE; durations from END/COMPLETE
  `episode_duration_ms` only) unless the user asks for a different definition.
- Keep machine output in UTC ISO; format local display only at the edges.
- Surface data-quality notes (missing START, duplicate START/END, incomplete snapshot).

## Reporting which data source you used

When answering with data or changing data-facing code, briefly state:

- **Source:** API path / script name / (if approved) DB tool
- **Scope:** filters, time window, snapshot id, completeness
- **Semantics:** e.g. raw reports vs unique `(node_id, observation_id)` lifecycles

## Out of scope for shortcuts

- Do not use production-like DB files as a scratch pad for features the API should own.
- Do not add new standing DB entrypoints without documenting them next to Hub host tools
  and keeping the approval norms in this file.
- Do not create additional always-on AI instruction files that duplicate this document.
