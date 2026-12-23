# Health and Availability

Historical reference for the retired Hub infrastructure monitor and current
Device Monitor behavior: device **availability** (D0) and device **health**
from optional on-device diagnostics (D1 firmware / D2 Hub). Current
infrastructure monitoring behavior is documented in [Operations](./operations.md).

> **Current ownership:** optional Operations is the sole active owner of
> infrastructure health, availability, public endpoint monitoring, and
> container diagnostics. The legacy Hub/Public workers, models, and helpers
> have been removed. New installations do not create their tables. Existing
> installations remove the allowlisted legacy tables during Hub schema
> initialization after the Device Monitor checkpoint handoff; only the legacy
> checkpoint table can remain temporarily if continuity is not yet verified.
> Device Monitor remains active in `hub` and does not depend on
> Operations. See
> [Operations](./operations.md).

## Historical Hub monitoring concepts

Health and Availability are independent.

| Metric | Meaning | Time basis |
| --- | --- | --- |
| **Health** | Current condition of Hub services | Instantaneous |
| **Core Hub availability** | Share of eligible observation time when core Hub functions for device communication were confirmed available | Historical windows |
| **Component availability** | Independent availability of MQTT, API, or Web from the same samples | Historical windows |
| **Device connectivity** | Whether the Hub has a recent device keepalive (`last_seen`) | Historical windows (device monitor) |

A working web session does **not** prove that MQTT or device communication is available. A healthy API does **not** prove that MQTT is working. Operators should read Core Hub availability together with MQTT and API component availability before troubleshooting devices.

### Why the web UI can stay up during an MQTT outage

The browser talks HTTPS to Nginx → Web / API. Device traffic uses MQTT (Mosquitto). Those paths are independent. Stopping Mosquitto disconnects devices while an already-loaded Hub tab can keep working until the next API call that depends on MQTT-backed data.

## Retired Hub Monitor (historical reference)

The following describes the pre-cutover implementation, not current behavior.
Its workers and application code have been removed. Existing databases can
contain the historical tables until Hub schema initialization removes them.
The checkpoint table may be retained temporarily if the Device Monitor
continuity handoff cannot yet be verified.

Before cutover, every `DBMAP_HUB_MONITOR_INTERVAL_S` seconds (default **60**),
a background thread inside `hub` ran a monitor cycle that:

1. Probes API/database, Nginx, Web, MQTT, and OPA.
2. Optionally reads Docker runtime diagnostics for monitored Compose services (not Firmware Builder).
3. Persists a compact Hub sample **only on state transitions** (and after monitoring gaps), marked with `sample_mode: sparse`. Payload stores `states`, `last_success`, and `reasons` only — Docker inspect is not persisted in new samples; restart detection uses in-memory signatures and events.
4. On a monitoring gap (more than 120 seconds by default since the previous successful Hub check, or any restart with a persisted checkpoint), records one Hub gap. The gap excludes that interval from availability percentages without a per-device sample. Successful Hub checks keep this clock current even when no sample is written.
5. Records events on state transitions, monitoring gaps, and detected restarts.
6. Periodically deletes monitor rows older than retention (default **30** days for Hub samples, configurable **30–90**). A sparse timeline keeps its last boundary before the cutoff so a long-lived state can still be attributed inside the reporting windows.

The background cycle persists samples and events. Status requests calculate the full availability history on demand.

**Attribution compatibility:** sparse-era samples hold state until the next sample (including a pre-window carry-in sample so a stable state can cover a window with no interior samples). Legacy dense samples (no `sample_mode`) keep interval confirmation for long inter-sample gaps so historical Hub-down periods stay unobserved without rewriting rows. Older samples may still contain a `docker` blob in `components_json`; readers must tolerate its presence or absence.

The monitor runs inside the existing `hub` container. It does not add containers, databases, or external services.

### Component probes

| Component | Check | Priority | Notes |
| --- | --- | --- | --- |
| API | Monitor process is running the cycle | Core | Being able to run the check is the signal |
| Database | `SELECT 1` against the Hub SQLite database | Reachability | Failure marks database unhealthy |
| Nginx | HTTPS `GET` of the public `/health` path through the Nginx service | Reachability | Uses the configured public base path |
| Web | HTTPS `GET https://web/health` | Reachability / Web availability | Application health, not merely container state |
| MQTT | Hub TLS session `is_connected()`; `$SYS` metrics are contextual | Core (device communication) | MQTT down does not block the API after startup |
| OPA | `GET /health?plugins=true` over HTTPS | Auxiliary | Used for degraded vs healthy; does not mark Core Hub unavailable |

Docker inspect (`StartedAt`, `RestartCount`, container health status) is diagnostic context only. It does not replace application probes. Container creation time is never treated as uptime. Compose `healthy` means the configured healthcheck passed; it does not prove external LAN reachability.

### Firmware Builder exclusion (strict)

**Firmware Builder never participates in Health and Availability monitoring.**

It does not:

- appear in the monitoring component list
- affect health state or score
- affect Core Hub or component availability calculations
- generate monitoring events (including restart detection)
- change the overall monitoring result when stopped, unhealthy, restarting, or absent

The optional builder remains available for firmware builds and for the separate Hub Components / details probes used by admins. That surface is not the Health and Availability score of record.

### Overall Hub health states

| State | Score | Rule |
| --- | --- | --- |
| `healthy` | 100 | Reachability path (API, database, Nginx, Web) ok; MQTT ok or disabled; OPA ok |
| `degraded` | 70 | Reachability ok, but MQTT and/or OPA failed. Score is never 100 while MQTT is confirmed failed |
| `unhealthy` | 0 | API, database, Nginx, or Web failed |
| `unknown` | `null` | Checks could not produce a defensible state |

Scores use the fixed mapping above (100 / 70 / 0). There are no arbitrary per-component weights.

When health is not `healthy`, the summary includes a plain-language `health.reason` that names the failing component (for example that the MQTT broker is offline and devices cannot communicate, even if the web session still works).

### Overall Hub availability states (per sample)

These feed **Core Hub availability** history:

| State | Meaning | Counts in Core Hub % |
| --- | --- | --- |
| `available` | Reachability and MQTT ok (OPA ok) | Available |
| `degraded` | Reachability and MQTT ok; OPA failed | Available (authorization impaired, devices can still talk) |
| `unavailable` | Reachability failed **or** MQTT failed while monitoring could still record a sample | Unavailable |
| `unobserved` | Monitoring was not running; excluded from the percentage denominator | Excluded |

**Change from earlier Phase 1 wording:** MQTT failure used to be stored as `degraded` and therefore counted as available, which could show `100.0%` Core Hub availability during a confirmed MQTT outage. MQTT failure is now stored as `unavailable` so the outage contributes to confirmed unavailable duration. The metric is labeled **Core Hub availability** so it is not mistaken for “web was reachable.”

Planned maintenance is not implemented in Phase 1.

## Availability percentages

### Core Hub availability

For each window (24 hours, 7 days, 30 days):

```text
Core Hub availability (%) =
  confirmed available-or-OPA-degraded time / eligible observation time × 100
```

Where:

- **Confirmed available time** includes sample intervals in `available` or `degraded` (OPA-only).
- **Confirmed unavailable time** includes intervals where overall state was `unavailable` (reachability or MQTT failure).
- **Eligible observation time** is confirmed available time plus confirmed unavailable time.
- **Unobserved gaps** are excluded from the denominator and never counted as uptime or downtime.
- Missing evidence is never treated as proof of health.

If eligible time is below **10 minutes**, the API returns `percent: null` with `insufficient_data: true` instead of a fabricated percentage.

If eligible time is under **50%** of the window length, `low_coverage: true` is set. Multi-day windows (7d / 30d) also set `score_ready: false` in that case: UIs must not present a bare “100% over 7 days” after only a few hours of observation. They should show an incomplete / observed-duration label instead. The 24h window may still show an early annotated percentage (for example `100% of 3h observed`) while coverage is building.

When any confirmed unavailable seconds exist, the displayed percentage is never rounded up to a bare `100.00`.

Presentation includes, where practical: percentage, eligible duration, confirmed unavailable duration for that metric, Hub-not-running duration, and incomplete / low-coverage labels. **Hub not running** is time the monitor wrote no samples, which looks the same whether the Hub container stopped or the computer was off. That time is left out of the percentage. **Unavailable duration always names what was unavailable** (for example “MQTT unavailable (24h)” vs “Core Hub unavailable (24h)”). MQTT unavailable duration is not total Hub downtime unless reachability also failed.

### Component availability (MQTT / API / Web)

Independent windows are computed from per-sample component states in the same Hub samples:

| Label | Source state |
| --- | --- |
| **MQTT availability** | `mqtt` probe |
| **Hub API availability** | `api` probe. Direct Operations → Hub `/health` on the Compose network |
| **Web availability** | `web` probe |
| **Observations API availability** | `observations` probe, only when `DBMAP_OBSERVATIONS_PROBE_ENABLED` is true. Direct Operations → Observations `/health` |

Unknown or missing component states are **unobserved** for that component and are not counted as available or unavailable. MQTT and Hub API can therefore disagree with Web for the same wall-clock interval. Observations API uses the same window calculation and does not change Core Hub health. The Operations page omits the Observations API row and service card when the probe is disabled, including a Regional deployment that has not activated the service.

### What each probe measures

Every probe below runs inside the Operations container. None of them is an external monitoring vantage, and a successful result is not proof that a client outside the installation can connect.

| Probe | Destination | Path | What it measures |
| --- | --- | --- | --- |
| Hub API (`api`) | `DBMAP_HUB_API_HOST` (`hub:8443` in Local Compose) | Direct HTTPS `GET /health` | Internal Hub API health |
| Hub database | Same Hub API | Authenticated `GET /api/v1/hub/components/database/details` | Hub-owned database health |
| Hub API via Nginx (`hub_api_via_nginx`) | `DBMAP_NGINX_PROBE_HOST` (`nginx`) on `DBMAP_HTTPS_PORT` | HTTPS `GET {base}/health`, TLS name `nginx` | Hub `/health` through the gateway from inside the installation. This still affects Core Hub availability |
| Nginx local (`nginx_local`) | Same Nginx address | HTTPS `GET {base}/api/v1/nginx/health` | Nginx's own health |
| Web | `DBMAP_WEB_PROBE_HOST` | Direct HTTPS `GET /health` | Internal Web health |
| MQTT | `DBMAP_MQTT_HOST:DBMAP_MQTT_PORT` | Direct MQTT TLS CONNECT | Internal broker reachability |
| OPA | `DBMAP_OPA_HOST` | Direct HTTPS `GET /health?plugins=true` | Policy engine health |
| Observations API | `DBMAP_OBSERVATIONS_PROBE_HOST` (`observations:8443`) | Direct HTTPS `GET /health` | Internal Observations API health. Omitted when the probe is disabled |
| Observations database | Observations container, not through Nginx | Authenticated `GET /api/v1/observations/components/database/details` with `observations.read` | Observations-owned `observations.db` health. Operations calls this directly and does not mount the database |
| Public API | `DBMAP_PUBLIC_API_URL` | HTTPS `GET /health` from Operations | Configured endpoint reachability, often hairpinning through the gateway. Separate worker. Disabled unless explicitly enabled |
| Public MQTT | `DBMAP_PUBLIC_MQTT_HOST` | MQTT TLS from Operations | Configured endpoint reachability from Operations, not an outside client |

The availability table lists Hub API, MQTT, Web, and, when enabled, Observations API as internal service health. Public API and Public MQTT stay in the separate "Endpoint reachability from Operations" section.

### Gaps after restart

The monitor updates one checkpoint per successful Core check in the same transaction as any sample and event writes. This checkpoint is separate from availability history. After either a graceful restart or a crash, the next Core check uses the checkpoint, when valid, as the last confirmed observation. The interval before the next check is unobserved, even for a brief restart. The existing monitoring-resumed event threshold stays in effect. A missing or invalid checkpoint, including one older than the latest Hub sample, falls back to the latest sparse sample and the existing gap threshold. The fallback can include time when successful checks wrote no samples. Before the next successful check, the Core and public availability summaries stop crediting sparse coverage at the last confirmed check if the worker is stale or has yet to check after startup. This read-time gap is not written to history.

A detected `service_restart_detected` event (Docker `StartedAt` / `RestartCount` change) is diagnostic only. It does **not** invent an unavailable duration. Confirmed outage duration comes only from probe-based sample states. Restart event `previous_state` / `new_state` use `running` → `restart_detected` so they are not confused with health scores or availability enums.

A future Regional Hub can observe Local Hub reachability externally and provide a more authoritative view. Phase 1 only prepares local event/summary shapes for that later sync.

## Historical monitoring data cleanup

Older Hub databases may contain pre-cutover Hub and Public Monitor history.
Hub startup removes those legacy tables and their owned indexes using the
allowlisted migration described in
[Operations](./operations.md#database-and-persistence). The legacy Hub
checkpoint is transferred to Device Monitor only when needed to preserve its
continuity; no history is imported into Operations.

## Retired legacy monitoring API and UI

The authenticated `GET /api/v1/hub/status` endpoint remains for Hub overview,
service-status, and CLI compatibility, but no longer includes a `monitoring`
object. `GET /api/v1/hub/monitoring/events` and
`GET /api/v1/hub/components/{component}/logs` and
`GET /api/v1/hub/components/{component}/connection-failures` are retired.
Hub-owned component Details remain available where Operations needs them;
MQTT failed-connection diagnostics are now Operations-owned.

The Hub tab no longer presents legacy health/availability, component Details,
Logs, or infrastructure monitoring events. Operations history and MQTT failed
connection diagnostics are available in the Operations tab/API when that
optional profile is enabled.

`scripts/hub_summary.py` is not migrated to Operations. It still reports the
Hub overview and current component status, but its output no longer includes
legacy availability history or monitoring events; Operations data is not
included until the deferred CLI migration.

Previously, `GET /api/v1/hub/status` (bearer token + OPA `hub.status.read`)
included a `monitoring` object with:

- current health state, score, reason, and per-component summary (Firmware Builder omitted)
- Core Hub availability windows for 24h / 7d / 30d
- independent MQTT / API / Web availability windows
- last successful checks
- last relevant state change
- observation gaps / insufficient-data warnings

The prior Hub UI and CLI fetched event history separately from
`GET /api/v1/hub/monitoring/events?limit=15`. That endpoint is retired.

The prior Hub tab and `scripts/hub_summary.py` used those shared calculations.
The active infrastructure monitoring implementation is now Operations.

## Retired Hub monitor configuration

These Hub infrastructure settings are no longer read. Device Monitor has its
own continuity threshold setting; existing deployments should use
`DBMAP_DEVICE_MONITOR_GAP_THRESHOLD_S`. The old Hub-named threshold is not an
alias.

| Variable | Former default | Notes |
| --- | --- | --- |
| `DBMAP_HUB_MONITOR_ENABLED` | `true` | No longer starts a worker |
| `DBMAP_HUB_MONITOR_INTERVAL_S` | `60` | No longer schedules infrastructure probes |
| `DBMAP_HUB_MONITOR_GAP_THRESHOLD_S` | `120` | Retired; does not configure Device Monitor |
| `DBMAP_HUB_MONITOR_RETENTION_DAYS` | `30` | No longer prunes legacy infrastructure samples |

### Public API and Public MQTT

Public API and MQTT probes are now configured and run by Operations, remain
optional, and are disabled by default. Their current configuration, persistence,
and network vantage point are documented in
[Operations](./operations.md#configuration). Existing Hub `public_monitor_*`
tables are removed by the Hub startup cleanup; Operations starts its own
history without importing the old rows.

## Monitoring history boundaries

Operations history starts at its own cutover and does not include pre-cutover
Hub or Public Monitor history. Device-to-Hub correlation of MQTT disconnects
with Hub-observed MQTT outages is **not implemented**; timestamps and distinct
event sources are preserved for possible future correlation without treating
same-minute events as proven causation.

---

## Device monitoring

### Concepts

| Metric | Meaning | Source |
| --- | --- | --- |
| **Connectivity / availability** | Whether the Hub has confirmed a recent keepalive | `reported_state.last_seen_at` vs online window (D0) |
| **Health** | Rule-based condition from device diagnostics | Optional `diag` on health/keepalive (D1 device / D2 Hub) |
| **`nodes.availability`** | Operational mode (`SERVICE`, `OPERATIONAL`, …) | Unchanged protocol field — **not** an uptime percentage |

Online means `last_seen_at` is within `DBMAP_DEVICE_ONLINE_WINDOW_S` (default **90** seconds). That same window drives the Devices list `status` (`online` / `offline`).

### D0 — Hub-observed availability

Device Monitor is the Sensor Platform module `sensor_platform.device_monitor` (`packages/sp-device-monitor`). The Local Hub loads it in the existing Hub process and database. It runs every 30 seconds by default on its own background thread. Its schedule and persistent checkpoint are independent of Operations. Device checks sample connectivity from reported state; they do not run infrastructure probes, depend on Operations, or update Operations continuity. Administrative enable and disable are coordinated by `sensor_platform.device_management`. The package owns the read-only Device Monitoring API, response contracts, and
event links. The Local Hub mounts the routes under its existing device prefix
and supplies authorization, identity normalization, sessions, and diagnostic
inputs. The Hub still interprets device telemetry and owns acoustic Observation
statistics.

Each Device Monitor check:

1. For every **active** node that has been seen at least once, compute `available` or `unavailable` from `last_seen_at`.
2. Persist a sample only when that connectivity state changes, and persist an `excluded` sample when the administrative lifecycle changes. A stable device does not get a new sample on each cycle.
3. Record a process restart or a delayed cycle once, as a Hub gap. The gap is observation time since the last checkpoint, not measured process downtime, and it is not device downtime. It is not copied into each device's samples or events. A connectivity change discovered at the end of the gap is still stored.
4. Skip **deactivated** nodes for further sampling. Disabled time stays `excluded` even when a Hub gap overlaps it.
5. Prune samples, events, and Hub gaps by the 90-day age limit and the 500-row ceilings. The ceilings are safety limits. One sample anchor, the newest sample at or before the age boundary, is kept when the device has room inside the 500-sample ceiling. Events have no anchor. Samples and events already stored are left unchanged until these rules expire them.

Each completed cycle overwrites one `diagnostics` object on that same checkpoint row and emits one structured log line. The object records the monitor instance id from process start, cycle duration, time since the previous completed cycle, samples and events written by that cycle, and the latest retention removal counts. A gap reason is `process_restart` when this process has not completed a cycle and a persisted checkpoint exists, or `cycle_delayed` when the live thread exceeded the existing gap threshold. `gap_elapsed_s` is elapsed time since the last checkpoint. It is not measured process downtime.

Availability windows (24h, 7d, and 30d) are best-effort. A window without enough evidence has no percentage and an explanation. A shorter window that still qualifies remains visible. Hub interruptions are not described as device instability. When discarded Hub gaps would otherwise become uptime, `device_monitor_checkpoints.gaps_reliable_after` marks the time before which gap history is incomplete, and that time stays unobserved unless the device is administratively disabled.

The Device Monitor checkpoint is committed with its samples/events. During
schema initialization, a valid existing `hub_monitor_checkpoints` value is
transferred to `device_monitor_checkpoints` before the legacy table is removed.
If there is no valid Device Monitor checkpoint to verify at startup, the old
checkpoint table is retained until the first successful Device Monitor cycle
commits its baseline; cleanup is retried then. Device Monitor runtime no longer
reads the legacy table. The worker also performs retention cleanup if Device
Monitor sampling is disabled.

Those windows still use the existing honesty rules: at least 10 minutes of eligible observation, and multi-day windows are not score-ready until eligible time covers half of the span that remains after disabled intervals.

### D1 — on-device RAM diagnostics

Implemented in `node_common` (firmware):

- Optional `diag` object on **health/keepalive** only (not hello).
- Counters (saturated; RAM only; clear on reboot):

  | Field | Meaning |
  | --- | --- |
  | `wifi_disconnects` | STA disconnect observations (one per down transition; duplicates while down ignored) |
  | `mqtt_disconnects` | Transitions from MQTT connected → disconnected |
  | `mqtt_reconnects` | Successful MQTT CONNECT after a prior disconnect (not the first boot connect) |
  | `mqtt_connect_attempts` | MQTT connect/reconnect starts |
  | `mqtt_connect_failures` | Connect/reconnect endings that did not reach connected |
  | `desired_failures` | Desired HTTPS checks that failed |

- One-shot `last_reset_reason` after boot, cleared after a successful health publish.
- Anomaly-only nested `diag.mem` (RAM; sampled at health/keepalive attach):

  | Field (only when anomalous) | Meaning |
  | --- | --- |
  | `free_heap` / `min_free_heap` | Combined heap below compile-time floor |
  | `free_internal` / `min_free_internal` | Internal DRAM below floor |
  | `largest_internal` | Contiguous internal block below floor (alone or with `free_internal` when fragmented) |
  | `stack_hwm_min` | Minimum FreeRTOS stack HWM among registered tasks below floor |

  No healthy-state memory fields. No `memory_health` wire field. Unchanged
  anomalies are fingerprint-deduped until the condition clears or worsens
  across a 4 KiB quantum. Hub D2 does **not** treat `mem` as a counter
  field or health rule (latest snapshot only; no dedicated clear/replace
  event). Clearing is therefore undefined at the Hub: a later counter-only
  `diag` may drop `mem` from `last_diag_json`, while a health with no `diag`
  leaves the previous snapshot untouched.
- `protocol_version: 1` on health/keepalive.
- Tunables default from Kconfig (`DBMAP_DIAG_*`). Future Desired `payload.diag` + `config_version` bump can override them via `dbmap_diag_apply_desired_payload()` once config sync exists. Memory floors are compile-time constants in `sp_diag_memory.h`.

#### Network retry backoff (`node_common`)

Independent exponential backoff state for MQTT, Wi-Fi, and HTTPS Desired (see `dbmap_backoff`):

| Path | Initial | Max | Reset rule |
| --- | --- | --- | --- |
| MQTT | 1s (Kconfig) | 60s | After connection stays up for `DBMAP_BACKOFF_MQTT_STABLE_MS` (default 30s) |
| Wi-Fi | 1s | 60s | On GOT_IP; every failed join advances backoff (incl. `NO_AP_FOUND`) |
| HTTPS Desired | 1s | 60s | On successful request; at most 3 transient retries per poll |

- ~20% jitter; overflow-safe doubling; `in_flight` prevents concurrent reconnects for the same path.
- MQTT disables esp-mqtt auto-reconnect and schedules non-blocking `esp_timer` oneshots. MQTT does not attempt reconnect while Wi-Fi has no IP.
- Wi-Fi reconnect uses the same pattern (no immediate `esp_wifi_connect` storm).
- HTTPS retries only transient failures (timeouts / selected 5xx / 429); 401/403/404 are not retried. Delays run only in the Desired task — not in MQTT/audio callbacks.
- Diagnostics and retries are best-effort and must not block primary device functions. Counters stay in RAM (no flash writes).

Host unit tests for the pure backoff math: `firmware/components/node_common/test_host/test_backoff.c`.

Hardware validation still required for: sustained broker outage, Wi-Fi AP loss, Desired Hub downtime under load, and OTA pre-reboot status PUBACK / post-reboot confirmation when MQTT is flaky.

### OTA install vs confirmed boot

OTA reporting uses the existing `status` topic (`message_type: ota_update`). The Hub distinguishes:

| Phase | Meaning |
| --- | --- |
| `ota_install_reported` | New image written and selected for next boot; device still running the old version |
| `ota_boot_confirmed` | Device is running the target version after reboot (status and/or hello correlation) |
| `ota_boot_mismatch` | Pending target did not match the version that came up |

Diag `last_reset_reason` (for example `SW`) remains separate from `reboot_reason: ota`.

#### OTA reboot pending (expected teardown)

After the pre-reboot install report and bounded MQTT PUBACK wait, firmware enters
an explicit **OTA reboot pending** state (`dbmap_lifecycle_enter_ota_reboot_pending`):

1. Wi-Fi and MQTT cancel reconnect scheduling and do not start new reconnect attempts.
2. MQTT may request a quick disconnect; teardown is logged but not counted as a
   new connectivity incident.
3. Diagnostic counters (`mqtt_disconnects`, `mqtt_reconnects`,
   `mqtt_connect_attempts`, `mqtt_connect_failures`, `wifi_disconnects`) do not
   increment for that expected teardown.
4. Cleanup is capped at **500 ms**; reboot proceeds regardless.

OTA status is published on each node's `…/status` topic (Output and Ear). The Hub
MQTT listener must subscribe to both `esp-output/local/+/status` and
`esp-ear/local/+/status`; without the Ear subscription, install/boot reports are
dropped and only `reset_reported` (e.g. `SW` from `esp_restart`) may appear.

OTA Hub events (`ota_install_reported` / `ota_boot_confirmed`) stay separate from
those counters. An OTA update does not increment MQTT/Wi-Fi counters merely because
OTA occurred; genuine failures before reboot-pending remain visible.

**Limitation:** errors that occur *before* reboot-pending (during download, TLS,
or Desired HTTPS) are still counted normally. The gate is not applied by
proximity to an OTA timestamp alone.

### D2 — Hub ingest and health rules

On each reported health/keepalive/hello apply:

1. Parse optional `diag` (malformed/missing is ignored; old firmware keeps working).
2. Record **deltas** vs the last retained diag snapshot (`device_diag_state.last_diag_json`), not vs the previous MQTT payload. Hello omits `diag`; using the payload alone previously re-counted full cumulative totals into `*_burst` rows (for example inflated `mqtt_reconnect_burst` counts).
3. Aggregate same-type bursts within `DBMAP_DEVICE_DIAG_AGGREGATE_WINDOW_S` into one retained row (`event_count` is the sum of positive deltas in that window).
4. Enforce a **hard cap of 30** retained diag events per device (FIFO; one device never blocks another).
5. Assess health and emit `health_changed` on `device_monitor_events` when the state changes (`source: hub_assessed`).

| Health state | Score | Rule |
| --- | --- | --- |
| `unknown` | `null` | Offline / no recent heartbeat, or no diag evidence yet |
| `healthy` | 100 | Online; diag seen (or empty after evidence); no elevated counters; RSSI not below threshold |
| `degraded` | 70 | Online with wifi/mqtt disconnect/reconnect/failure/desired activity, or RSSI below `DBMAP_DEVICE_DIAG_RSSI_DEGRADED_DBM` (`mqtt_connect_attempts` alone does not degrade) |
| `unhealthy` | 0 | Online with unexpected reset reason (`PANIC`, `TASK_WDT`, `INT_WDT`, `WDT`, `BROWNOUT`) |

Device-reported reconnect counts **inform health**, not the availability clock (avoid double-counting the same outage).

### D3 — UI

Device detail **Health and availability** shows:

- Health state/score/reason and last diag snapshot when present
- Observed connectivity and availability windows (with incomplete multi-day labels)
- Diag retention counter (`n / 30`)
- Expandable recent events with source tags: `[hub]` (Hub-observed / Hub-assessed) and `[device]` (device-reported diag)

### Future: device-to-Hub event correlation (not implemented)

A later phase may correlate device-reported MQTT disconnect/reconnect diag events with Hub-observed MQTT `state_changed` outages using timestamps and distinct sources. This phase only preserves those fields and keeps the event streams distinguishable. Same-minute timestamps must not be treated as proven causation.

### Device API

- `GET /api/v1/devices/{device_id}` includes `monitoring` (detail only).
- `GET /api/v1/nodes/{node_id}/monitoring` returns the same SP monitoring summary exposed in Local device detail, including connectivity, availability windows, and `events_endpoint`.
- `GET /api/v1/nodes/{node_id}/monitoring/events` returns the merged Hub-observed and device-reported event collection as `{node_id, pagination, items}`. It follows the Hub pagination parameters (`page`, `page_size`, `order`, and `snapshot_id`), with a default page size of 30 and maximum of 500. The UI requests the first 30 events newest first. The snapshot sequence is shared across both event sources; updates to an already retained aggregated diagnostic event remain visible, while later inserted events are excluded from that snapshot.

### Device configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `DBMAP_DEVICE_ONLINE_WINDOW_S` | `90` | Seconds; clamped 30–600 |
| `DBMAP_DEVICE_MONITOR_ENABLED` | `true` | Enable Device Monitor sampling and gap recording |
| `DBMAP_DEVICE_MONITOR_INTERVAL_S` | `30` | Device connectivity sampling interval in seconds (5–3600) |
| `DBMAP_DEVICE_MONITOR_RETENTION_DAYS` | `90` | Clamped to 30–90 |
| `DBMAP_DEVICE_MONITOR_MAX_SAMPLES_PER_DEVICE` | `500` | Hard safety ceiling for availability samples, including one retained anchor |
| `DBMAP_DEVICE_MONITOR_MAX_EVENTS_PER_DEVICE` | `500` | Hard safety ceiling for Hub-observed monitor events; no event anchor |
| `DBMAP_DEVICE_DIAG_ENABLED` | `true` | Skip diag ingest when `false` |
| `DBMAP_DEVICE_DIAG_MAX_EVENTS_PER_DEVICE` | `30` | Hard ceiling; clamped 5–30 |
| `DBMAP_DEVICE_DIAG_RSSI_DEGRADED_DBM` | `-80` | Hub health rule threshold |
| `DBMAP_DEVICE_DIAG_AGGREGATE_WINDOW_S` | `3600` | Merge same-type bursts within this window |

Device-side diagnostic defaults use on-device Kconfig / future Desired `payload.diag`, not these Hub `.env` values.

### Device persistence

- `device_monitor_samples` — sparse connectivity and lifecycle timeline. `excluded` marks an administratively disabled interval and is omitted from uptime and downtime. Historical `unobserved` samples remain valid evidence until retention expires them. New Hub interruptions are not written here.
- `device_monitor_events` — device connectivity transitions and lifecycle boundaries. The device view shows the first page of the merged event collection (30 by default). An empty list is normal for a stable device.
- `device_monitor_gaps` — one row per Hub monitoring interruption. A gap that ends inside the retention horizon is kept even when it started earlier. At most 500 gaps are kept. Dropping a gap that still ends inside the horizon moves `gaps_reliable_after` forward. Time before that watermark is unobserved, not available, except while the device is `excluded`.

The gap table and watermark column are additive. An older Hub build can open the database and ignore them. A build that does not understand shared Hub gaps does not read `device_monitor_gaps` or `gaps_reliable_after`. Interruption time recorded only in that table is then held as the device's last connectivity state and can appear as uptime or downtime. Rollback does not preserve availability calculation correctness. After rolling back, treat 24-hour, 7-day, and 30-day availability as unreliable until the devices have new transition samples that post-date the rollback, and prefer the current build's explanations if you return to it. Do not delete the gap rows or rewrite samples to make the old calculation match.

An existing Local database widens the sample availability check to include `excluded` the next time the Hub process starts. The migration runs in one SQLite transaction, copies retained sample rows unchanged, rebuilds the same indexes, and does not delete monitoring history. A second start finds the widened check and does nothing. Samples written before this rule do not record the original disable time, so those open intervals stay classified as their last connectivity state until a new `excluded` boundary is recorded.

Rolling the Hub application back to a build that does not know `excluded` can still read the widened table. That older build counts an `excluded` interval as unobserved, so it does not become uptime or downtime. Restoring the previous check constraint is not compatible with rows that already use `excluded`; that requires a reviewed table rebuild. Do not delete those rows as part of an application rollback.
- `device_diag_events` — device-reported bursts/resets (≤30/device)
- `device_diag_state` — latest diag snapshot and health

## Related surfaces

- Hub overview and component status: Hub tab / `GET /api/v1/hub/status`
- Infrastructure service details and logs: optional Operations tab / `/api/v1/operations/services/...`
- Hub-owned diagnostic details: `GET /api/v1/hub/components/{component}/details` (consumed by Operations; not a Hub-tab monitoring control)
- Compose healthchecks: process/dependency checks used by Docker, not the historical score source of record
- Device detail `Last seen` / status: same online window as D0 availability
- Protocol `diag` fields: [protocol.md](./protocol.md)

### EAR runtime snapshot

Package 8 appends counters to the existing health/keepalive diagnostic object
after the platform and legacy EAR diagnostic rules have run. It reuses the
latest diagnostic snapshot and Device page. The new fields have no device
diagnostic event, connectivity sample, health assessment, or Observation
persistence rule. See [EAR runtime diagnostic snapshot](protocol.md#ear-runtime-diagnostic-snapshot)
for field and publish outcome semantics.


## Device observation statistics

The Local Hub device detail endpoint (`GET /api/v1/devices/{device_id}`) exposes
`created_at`, `first_installation_completed_at`, and
`installation_updated_at`. Creation uses the registered node's timestamp.
The first installation timestamp is populated for new installations. For
older installations whose first completion was unrecorded, it stays null.
The existing installation update time is preserved.

For an EAR, the browser loads two sources independently:

- `GET /api/v1/devices/{device_id}` on Hub returns `observation_statistics`
  containing device-reported totals and buckets only.
- `GET /api/v1/observations/components/reports/{node_id}/admission` on
  Observations returns `server_measured` totals and buckets. Nginx routes this
  request directly to Observations. Hub does not fetch or compose per-device
  admission statistics.

The Hub detail request is not delayed by Observations. If the admission request
fails, Local Web explicitly displays that admission statistics are unavailable;
it does not show zeroes or substitute legacy Hub measurements. A `null`
`device_reported` or `server_measured` group means that source has supplied no
usable samples. A populated group containing zero is an observed zero. Empty
bucket slots are omitted. The hourly and daily windows overlap and should be
compared separately.

### Device-reported counters

The Local Web explanation is:

> Derived from cumulative device diagnostic counters received through MQTT health and keepalive messages. Unreported increments may be lost on device restart. Published reports represent MQTT client acceptance, not confirmed broker delivery.

The EAR supplies diagnostic snapshots in its health/keepalive payload. `created`
maps to the Observation Manager promotion/commit counter. `published` sums
accepted START, PERIODIC, and END publish calls. `publish_failures` sums MQTT
publish failures and failures before the MQTT SDK is called. Retries can count
as multiple attempts. Raw Audio Engine jobs, Candidate Engine candidates,
queue high-water marks, and evidence-drop counters have different units and
are not included. Legacy firmware without this diagnostic path supplies no
device counters.

Hub accepts the first valid snapshot and recognized new-boot snapshots as
cumulative deltas; same-boot snapshots are differenced. Duplicate and outdated
sequence numbers are ignored. Recent retired boot markers are remembered; for
older markers, boot time is estimated from report arrival and uptime. Device
counters can lose unreported increments on restart. Deltas are assigned to the
bucket when the snapshot arrives. Totals saturate at the storage ceiling, and
the allocation counter supports uint32 wraparound.

Hub stores device-reported totals and their baseline in
`device_observation_stats`, with recent buckets in
`device_observation_buckets`. The first accepted snapshot establishes the
lifetime row; values accumulate across recognized restarts. Deleting the Hub
device row or wiping Hub device data resets these Hub-owned counters. Device
deactivation does not reset them. The response `updated_at` is the latest
accepted device snapshot. `started_at` is the first device snapshot tracked by
the current baseline format; it remains null for older baselines that do not
record that source-specific timestamp, rather than borrowing a Hub measurement
time.

### Server-measured admission

The Local Web explanation is:

> Measured independently by the Observations MQTT subscriber. Received reports are classified as accepted, duplicate or rejected. Admission counters are independent of report retention.

Observations counts reports delivered to its subscriber that can be attributed
to a valid device topic. `received` counts those deliveries; `accepted` counts
new report rows, `duplicates` counts repeated report identities, and `rejected`
counts delivered reports rejected by validation or retention rules. These are
delivery/admission counts, not unique observation lifecycles. The broker's
per-device topic ACL supplies attribution; attempts rejected before delivery
are not visible to the subscriber.

Observations owns `observation_admission_totals` and
`observation_admission_buckets` in `/data/observations.db`. The endpoint
returns `server_measured` and per-bucket `server_measured` counts. Admission
totals are separate from the `observations` report table and are not cleared
by report retention or selective report deletion. They persist until the
Observations database is reset.

Hub does not store or return these admission totals. Device details set
`observation_statistics.server_measured_source` to `observations` and include
only device-reported counters. Device Details reads admission from
Observations. An unavailable Observations request remains unavailable. It is
not replaced with zeroes or with any values still present in an older Hub
database.

A newly created Hub database does not include the retired admission columns
`received`, `accepted`, `rejected`, `duplicates`, `hub_updated_at`, and
`has_hub`. An existing Hub database may still have those columns on
`device_observation_stats` and `device_observation_buckets`. Hub does not drop
them. When it writes device-reported counters into such a table, it fills
obsolete NOT NULL columns so the write can succeed. Those filled values are
not admission measurements and are not shown as server-measured statistics.

Both services use fixed UTC rings of up to 48 hourly and 30 daily buckets per
device, plus source-owned lifetime totals. The window is based on receipt time.
There is no per-report statistics table insert beyond the Observations
admission tables, and no new retention worker is needed for these rings.

Incremental Hub SQLite file measurements for fully populated synthetic
device-counter rings with representative integer counts and a 300-byte
baseline follow. This includes table and primary-key index pages and excludes
Observation payloads and transient SQLite journals. These figures do not
include Observations-owned admission tables.

| Devices | Maximum statistic rows | Estimated additional file size |
| ---: | ---: | ---: |
| 10 | 790 | 72 KiB |
| 100 | 7,900 | 648 KiB |
| 1,000 | 79,000 | 6.44 MiB |

Firmware adds one RAM-only random uint32 marker and one uint32 per diagnostic
snapshot copy. A normal existing diagnostic report adds up to 25 JSON bytes
and one cJSON number. When there is no other diagnostic object the Ear adds a
compact object with the existing sequence and only the accounting counters.
The existing health cadence, counter updates, and MQTT topics are unchanged.
