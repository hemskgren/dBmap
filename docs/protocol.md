# dBmap Protocol Contract

This document describes the contract between dBmap nodes, simulators, the
Local Hub, and the MQTT broker. It records implemented behavior separately
from planned behavior. It is not an implementation guide.

## Status and compatibility

The current observation message protocol is version 1. The fields
`protocol_version` and `message_type` are required on observations. The hub
rejects unsupported versions and message types.

Output `hello`, `health`, `keepalive`, command, and acknowledgement messages
carry `protocol_version: 1`. Health and keepalive may also include an optional
`diag` object (D1). These messages are separate from the observation envelope.
The hub accepts hello, health, and keepalive with or without `protocol_version`
and stores the reported state either way. Unknown optional fields (including
`diag`) are preserved in reported payload JSON and ignored by older Hub logic.

Incompatible changes require a new protocol version. Receivers must reject
unknown versions rather than silently interpreting them as version 1.

## Identifiers

| Identifier | Current contract |
| --- | --- |
| Node ID | Assigned by the hub. Physical Outputs use `OUT-<sequence>`, physical Ears use `EAR-<sequence>`, and simulated Ears use `SIM-EAR-<sequence>` (for example `SIM-EAR-001`). The sequence is at least three digits and may grow. IDs are case-insensitive for API lookup; MQTT topic node slugs are lowercase. |
| Observation ID | UUID in `identity.observation_id`. It labels one observation episode on the Ear; the same ID may appear on multiple MQTT payloads when emissions share an episode (different `sequence_number` values). |
| Sequence number | Monotonic per Ear in `identity.sequence_number`. Together with `identity.node_id` it is the Observations deduplication key: re-publishing the same pair does not create another report row. A conflicting `observation_id` for an already stored sequence is rejected. |
| Event ID | Not a field the device uses to allocate a persistent Event. Observations stores Events at `/api/v1/events` with state `candidate` or `promoted`. Publication writes them. See Event publication matching below. |
| Track ID | Optional UUID in `identity.track_id`. It labels physical or acoustic continuity across Observation episodes on one Ear. Omitted or null on older firmware. Observations stores the value with the report. It does not mint a Track, and there is no Track API. Report rotation keeps the same `track_id` while minting a new `observation_id`. |

Simulator identities are deliberately separate from physical Ear identities.
Only simulated Ear registrations may request a `SIM-EAR-*` identity; Output
nodes cannot be registered as simulated.

## MQTT topics

Node topic roots are:

```text
esp-output/local/<lowercase-node-id>/
esp-ear/local/<lowercase-node-id>/
```

The hub returns the provisioned topics in the provisioning response. The
current topic names are:

| Suffix | Direction | Current purpose |
| --- | --- | --- |
| `hello` | Node to hub | Announces/re-announces node state. |
| `keepalive` | Node to hub | Periodic liveness and reported state. |
| `health` | Node to hub | Periodic health and reported state. |
| `status` | Node to hub | State/status updates; Output command handling currently publishes here. |
| `ack` | Node to hub | Output command acknowledgement. |
| `command` | Hub to node | Commands. The current Output firmware subscribes here. |
| `config` | Hub to node | Reserved for configuration delivery. The current broker ACL allows it, but configuration delivery is not implemented. |
| `observation` | Ear to hub | Ear observation messages. The hub accepts messages only on the sending registered Ear's own topic. |

Node clients may publish only to their own node topics. They may subscribe
only to their own `command` and `config` topics. The hub uses a separate
broker identity with broader access. Broker ACLs default to deny.

## Message formats

### Observation — protocol version 1 (hierarchical)

An observation is UTF-8 JSON with a **hierarchical** envelope only. Flat
v1 payloads (top-level `observation_id`, `duration_ms`, and similar) are
**rejected**. Clear stored development observations before cutover; see
[Ear simulator — clear observations](./simulator.md#clear-observations-keep-sim-ears).

Required top-level keys: `protocol_version`, `message_type`, `identity`,
`context`, `acoustic`, `spatial`. Observations validates the envelope and
the device identity against the topic before persistence. Hub remains the
owner of Ear registration.

```json
{
  "protocol_version": 1,
  "message_type": "observation",
  "identity": {
    "observation_id": "00000000-0000-0000-0000-000000000001",
    "node_id": "SIM-EAR-001",
    "hub_id": "",
    "sequence_number": 1,
    "track_id": null
  },
  "context": {
    "event_time_utc": "2026-10-05T15:00:00Z",
    "capture_timestamp_monotonic_us": 123456789,
    "timing_quality": "estimated",
    "clock_offset_ms": null,
    "timestamp_uncertainty_ms": 10.0,
    "interval_duration_ms": 850.0,
    "episode_duration_ms": 850.0,
    "emission_kind": "periodic"
  },
  "acoustic": {
    "signal_level_dbfs": -34.0,
    "measurements": {
      "schema": "l0",
      "version": 1,
      "band_plan_version": 1,
      "crest_threshold_version": 1,
      "crest_threshold_db": 12.0,
      "mic_index": 0,
      "sample_rate_hz": 16000,
      "analysis_window_ms": 1000,
      "window_count": 0,
      "clipped_window_count": 0,
      "n_crest": 0,
      "rms": { "mean_dbfs": null, "min_dbfs": null, "max_dbfs": null },
      "bands": {
        "mean_dbfs": [null, null, null, null],
        "fraction": [null, null, null, null]
      },
      "hl": { "mean_db": null },
      "t1": { "rms_stdev_db": null, "rms_range_db": null },
      "t2": { "rms_slope_db_per_s": null },
      "t3": {
        "crest_max_db": null,
        "high_crest_count": null,
        "high_crest_rate": null
      },
      "t6": { "hl_slope_db_per_s": null }
    },
    "signature": null,
    "classification": {
      "schema": "l2",
      "version": 1,
      "source_family": "vehicle",
      "confidence": 0.72,
      "hints": { "simulated_source_id": "SIM-VEHICLE-001" }
    },
    "assessment": null,
    "evidence": null,
    "debug": null
  },
  "spatial": {
    "bearing": {
      "deg": 180.0,
      "reference": "node",
      "confidence": 0.61
    },
    "position": null
  }
}
```

`context.emission_kind` is `start`, `periodic`, `end`, or `complete`.
`acoustic.measurements` (schema `l0`, combined mic scene) is **required**; metric
slots may be JSON null when insufficient data. Unknown keys inside
`measurements` are rejected. Full field rules:
[L0 measurement contract](./ear-l0-measurement-contract.md).
Schema `l0` `rms.mean_dbfs` remains the arithmetic mean of per-window dBFS for
the activity-usable microphone 0 scene. It is not a per-microphone level.

Optional `acoustic.channels` (`schema: "ear_mic_levels_v1"`, `version: 1`) is
per-microphone report-interval energy. Omit it on legacy reports. Version 1
fixes the formula: RMS is the sample-count-weighted mean of linear power
(`10*log10(sum(power*n)/sum(n))`, power `10^(rms_dbfs/10)`), and `peak_dbfs`
is the maximum valid-window peak. Both are finite and in [-120, 0], or both
null. -120 dBFS is digital silence. `coverage` is `complete`, `partial`,
`empty`, or `unavailable`. `complete` is used only when retained history can
prove every acquired window in `(interval start, interval end]` is included.
A contiguous retained sequence can still be `partial` after ring eviction.
`empty` is a zero-length interval, or history that proves no acquired window
ended inside it, including a ring that has never evicted and starts after the
interval. `unavailable` is a positive interval whose contents cannot be proved,
including a full ring whose oldest retained window is already past the interval.
The object is omitted when its history cannot be allocated, and when the live
microphone count cannot be established. A count of zero is not reported as one
silent microphone. Valid digital silence remains -120 dBFS on a known count.
`first_window_end_mono_us` and `last_window_end_mono_us` are null except for a
partial aggregate that still has coherent windows; the requested interval stays
on `context`. `window_count` counts coherent software measure windows. Each
microphone lists `valid_window_count`, `invalid_window_count`,
`valid_sample_count`, and `clipped_window_count`. Absent windows are
`window_count - valid_window_count - invalid_window_count`. Equal valid counts
on two microphones do not mean the same windows and are not simultaneous
level-difference evidence. `index` is the platform channel index 0..3.
Firmware emission stays off until this reader is deployed
(`CONFIG_DBMAP_EAR_OBS_PUBLISH_MIC_LEVELS`, default off). The object does not
carry a bearing, a share, or a dominant microphone. `spatial.bearing` is
unchanged.
`acoustic.signature` is JSON null when L1 is disabled; otherwise a
`schema: "l1"` object (may be empty). See
[L1 signature contract](./ear-l1-signature-contract.md).

`context.termination_reason` is required when `emission_kind` is `end` or
`complete`. Allowed values: `natural`, `invalid_hold`, `ota_reboot`,
`report_rotation`. `report_rotation` means the Observation report episode ended
because of a reporting budget/interval rotation; physical track continuity is
conveyed by a stable `identity.track_id`, not inferred from the reason alone.
The hub rejects `termination_reason` on other emission kinds.

Optional `context.origin` marks which technical Observation path produced the
report. The only accepted value today is `critical_path` (Critical Observation
Path; ADR 0003). Omit the field (or send JSON `null`) on normal Observations.
Unknown origin strings and unknown context keys are rejected (`extra` forbid).

`context.event_time_utc` must include a timezone and marks the beginning of
the observation interval. Observations normalizes it to UTC.
`interval_duration_ms` is the interval length;
`episode_duration_ms` spans the Ear episode when emissions share an
`observation_id`. `timing_quality` is `synchronized`, `estimated`, or
`unsynchronized`. `acoustic.classification` (schema `l2`) and `spatial.bearing`
may be `null`. Optional EAR fields `acoustic.assessment`
(`schema: ear_hyp_v1` or `ear_hyp_v2`), `acoustic.evidence` (`ear_ev_v1` or `ear_ev_v2`),
and development-only `acoustic.debug` (`schema: ear_dbg_v1`) may be omitted or
null; when present they use strict nested objects (`extra` forbidden). These
`ear_*` schemas are **dBmap-specific** product schemas on the Observation
envelope, not universal platform requirements
([Sensor Platform architecture](./sensor-platform-architecture.md)).
Do not place EAR hypotheses in `classification.hints`. `spatial.position` is
reserved (currently `null`). `unique_observations` counts distinct
`observation_id` values only. `track_id` is not a separate counted resource.

#### `acoustic.assessment` schemas

| Schema | Shape | Notes |
| --- | --- | --- |
| `ear_hyp_v1` | `primary.family` + `tier` (`possible`\|`probable`); optional `alternates` / `clutter` | Legacy EAR hypothesis. Observations still accepts it. It does **not** carry per-level confidence. |
| `ear_hyp_v2` | Ordered `path[]` of `{id, confidence}` (0.0–1.0), root→deepest | Progressive taxonomy reporting. Confidence is independent of depth. Not a silent reinterpretation of v1. |

Example `ear_hyp_v2`:

```json
{
  "schema": "ear_hyp_v2",
  "version": 1,
  "path": [
    {"id": "ALARM", "confidence": 0.95},
    {"id": "SE_PUBLIC_ALERT", "confidence": 0.90},
    {"id": "FARAN_OVER", "confidence": 0.72}
  ]
}
```

A path may stop at a broad node (e.g. only `ALARM`). Observations stores each
accepted MQTT report. Refinement keeps the same `identity.observation_id` with
a new `sequence_number`.

Retained observations are rejected. Duplicate MQTT delivery is safe when the
same `(node_id, sequence_number)` pair is reused. Stored `payload_json` preserves
the validated envelope; the API returns it plus `received_time_utc`.

#### Normal EAR admission evidence and Assessment (#134)

Normal EAR START from the Observation Manager carries two anchors. The
lifecycle open anchor is the last owned evidence end on direct admission, or
the pending-drain handoff when admission was queued. It is not rewritten by
promotion delay or report generation. The acoustic start is inherited from
the Candidate Engine at admission and then frozen.

`ce_level_history_t.first_start_us` is the start of the first evidence window
associated with that candidate (`window_end - duration`). It stays in place
when that window's level sample is invalid and when later `gap_events`
advance. It is not candidate creation, which is the end of the same window
(`admission.created_ms`), and it is not the promotion decision
(`admission.promoted_ms`). A zero-duration first window collapses
`first_start_us` onto creation time. That value, an unset zero, or a start
later than the lifecycle anchor is not a verified acoustic start. The
publisher then sends `context.acoustic_start_utc` as JSON null and
`episode_duration_ms` as JSON null. It does not copy the lifecycle, promotion,
generation, or reception time into the acoustic start.

A verified start sets `context.acoustic_start_utc` to that frozen instant on
START, PERIODIC, and END. START `event_time_utc` is the same instant. START
`interval_duration_ms` and START `episode_duration_ms` stay 0. The START
measurement aggregate stays empty and is still clipped at the lifecycle
anchor, so the lead-in is not published as an L0/L1/L2 or microphone interval.
PERIODIC and END keep their RMS interval bounds, including a first PERIODIC
that begins before promotion. Their `episode_duration_ms` is the interval end
minus the acoustic start: elapsed acoustic time, including gaps, not the sum
of measurement intervals and not accumulated active time. When that difference
would be negative, `episode_duration_ms` is JSON null while
`acoustic_start_utc` stays set.

`context.capture_timestamp_monotonic_us` on START remains the lifecycle
anchor. `report_generated_time_utc` remains construction time. Hub
`received_time_utc` remains ingestion time. Admission offsets are signed
integer milliseconds from START `event_time_utc`, truncated by dividing each
monotonic timestamp to milliseconds before subtraction. A sub-millisecond
separation can therefore appear as offset 0. Offset 0, a negative offset, or
the absence of `acoustic_start_utc` is not a firmware generation identifier.

`acoustic_start_utc` omitted means this report does not state acoustic-start
knowledge. Historical firmware, the legacy RMS publisher, and Critical Path
reports omit it. Their `event_time_utc` keeps its existing interval-beginning
meaning. JSON null means the publisher looked and the acoustic start is
unknown. A timestamp means that UTC is the acoustic start.

An empty START interval still has zero duration. Optional interval aggregates
may be empty, and a START level may be the Candidate EMA. PERIODIC and END
preserve their actual report interval bounds even when those bounds precede
earlier emissions. Lifecycle order follows device sequence. Hub reception
follows `received_time_utc`. Optional `context.report_generated_time_utc`
captures the report construction time when wall clock mapping is available.

`acoustic.evidence` accepts strict `ear_ev_v1` and `ear_ev_v2` variants. v2 uses
`"schema": "ear_ev_v2", "version": 2` and can contain `admission` on START and
a `coverage` array of up to eight producer entries. The Hub reader accepts both
evidence schemas, and the v2 writer is enabled only where that reader is already
deployed. Legacy firmware and reports stay accepted. Roll writers back before
removing the compatible reader while v2 rows are stored.

Admission offsets are signed milliseconds from START `event_time_utc`,
with that report's timing quality and uncertainty. When the acoustic start
is verified, that timestamp is the acoustic start. `created_ms` is the first
association's window-end marker; `promoted_ms` represents the promotion
decision. The first acoustic start and last acoustic end bound measured
Candidate evidence. Candidate ID is local and scoped to the promotion.
First-plus-eight is the current device retention policy. The wire allows
variable sample spacing and up to 32 entries. Counters distinguish observed
gap events, invalid or missing levels on accepted evidence, valid levels
omitted by retention and valid levels omitted at publication. The qualifier
and earliest/latest acoustic bounds survive sample omission. Sparse samples
and bounding spans cannot be treated as continuous acoustic coverage.

Coverage lists producer, association, phase, status and support counts. A
representative result identifies its input interval with offsets from the
containing report's acoustic timestamp. Its result ID is scoped to the
producer stream. An unavailable current result and a valid non-supporting
result have different meanings. Periodic refinement uses fresh owned
classification evidence. END uses compact attributable Candidate and
Observation summaries through termination, including the qualifying result
once. Activity aggregates and global AS-002 continuation votes do not
establish ownership. Critical Path reports remain independent.

Diagnostic scripts and web views can use START evidence to inspect acoustic
overlap with earlier, ended Observations. The lead-in is separate from the
Observation interval and lifecycle statistics. Current Event/Track association
continues to use its existing algorithm.

### Sequence reconciliation (Ear ↔ Hub)

Distinguish three layers when debugging:

1. **Detector emissions** — START / PERIODIC / END on the Ear (serial diag /
   counters). May occur while MQTT is down.
2. **MQTT publish attempts** — Ear increments `sequence_number` only when it
   builds and publishes a payload. Refused L0 / missing measurements do **not**
   create a stored report; watch Ear logs for refuse / drop counters.
3. **Stored reports** — Observations keeps one row per unique `(node_id, sequence_number)`.
   Dedup returns success without a second row.

Reconciliation procedure: for a time window, list Ear serial/MQTT sequence
values, then `GET /api/v1/observations?node_id=…` and match
`identity.sequence_number` / `context.emission_kind`. Gaps mean publish
refuse or broker loss, not Hub rewriting sequences.

The simulator uses the same hierarchical envelope and topic as a registered
Ear. Scenario simulator observations may carry
`acoustic.classification.hints.simulated_source_id` as test-only ground truth.
`simulate_observation.py --include-l0` attaches deterministic L0 scene fixtures;
the baseline simulator still sends required empty L0 measurements.

`scripts/hub_event_track.py` is a read-only exploratory report with three
presentation levels over the same Hub snapshot and analysis objects:

- `summary` — operational overview (retained reports, unique/completed/open
  Observations, durations, per-device activity)
- `brief` — analytical findings (activity episodes, Event association,
  localization status, data quality, key findings)
- `list` — full diagnostics (installation distances, geometry, membership
  traces, per-report detail with `--details`)

`list`/`watch` fetch node installation metadata and report pairwise Ear site
distances as context (annotated `≤500m` / `>500m`;
`--allow-long-range-sim-ears` marks far `SIM-EAR-*` pairs `SIM eligible`
without changing the 500 m threshold or creating associations). They also print
one Hub regional weather block from
`GET /api/v1/weather` (Open-Meteo; informational only; coordinates are snapped to the configured grid). `record_id` returns one stored record and does not contact the supplier.
Per-Ear inactivity episodes default to a 30 s silence window. The tool
deliberately does not read `classification.hints.simulated_source_id` for
grouping or correlation.
Per-Ear inactivity episodes are time summaries only, not Events or claims that
the observations share a source. Cross-EAR Candidates/Events from this script
are experimental and script-local (not Hub-persisted). Watch mode re-fetches
observations and node metadata and recalculates the list-level report when new
observations arrive.

The scenario simulator keeps ground-truth source movement in the scenario
definition and may attach the scenario's ID to observations as test-only
metadata. Tracker logic must not consume that ID. It is reserved for
after-the-fact evaluation once the tracker produces predicted associations.
Event/track APIs, association logic, and the truth-versus-prediction evaluator
remain unimplemented.

### Existing Output and state messages

The current ESP-Output sends JSON state on `hello`, `health`, and
`keepalive`, including `protocol_version: 1`, `node_id`, `firmware_version`,
`hardware_revision`, `config_version`, `calibration_version`,
`classifier_version`, `uptime_s`, and the optional `wifi_rssi_dbm` signal
level. Health and keepalive may also include an optional compact `diag`
object when RAM diagnostics have something to report (for example
`wifi_disconnects`, `mqtt_disconnects`, `mqtt_reconnects`,
`mqtt_connect_attempts`, `mqtt_connect_failures`, `desired_failures`,
a one-shot `last_reset_reason` after boot, and an anomaly-only nested
`mem` object when heap/stack pressure is detected). Healthy memory
samples are omitted; unchanged memory anomalies are not re-attached until
the fingerprint changes or the condition clears and returns. Hello stays
lean and omits `diag`. Per-microphone transport error counters
(`read_errors`, `timeout_reads`, `empty_reads`, `missing_data`,
`clipped_samples`, plus `partial_reads` / `counters_capped`) are also
diagnostics-only on health/keepalive: they are omitted from hello. On
health/keepalive their inclusion of zero values is controlled by the
**firmware** option `show_zero_error_counters`
(`CONFIG_SP_MIC_SHOW_ZERO_ERROR_COUNTERS`, default `false`): when false,
zero-valued counters are omitted from the diagnostic payload to reduce
device-to-Hub traffic; when true, zeros are included. Counters greater
than zero remain available in diagnostics. This option is not a Hub or
map setting and is not itself a Reported State field; its effective value
is recorded in build metadata as
`config.sp.mic.show_zero_error_counters`. Counter collection, increment,
and reset are unchanged. Counters are RAM-only and clear on reboot; they
are not written to NVS. The Hub derives counter deltas from the last retained diag snapshot so
a hello that omits `diag` does not re-count cumulative totals. The Hub
derives `pending_configuration_change` by comparing reported state with
desired state (empty Desired string fields = no requirement); the device does
not report that flag. These messages are not wrapped in the version-1
observation envelope.

MQTT and Wi-Fi reconnect use independent exponential backoff in
`node_common` (`dbmap_backoff`); see [Health and availability](./health-and-availability.md).

Diagnostic defaults (enable flag, RSSI degraded threshold, counter saturate)
ship as firmware/Kconfig defaults. A future Desired configuration sync can
override them via `payload.diag` while bumping `config_version` (the revision
counter). Example Desired body:

```json
{
  "firmware_version": "0.1.20",
  "config_version": 3,
  "calibration_version": 0,
  "classifier_version": "",
  "payload": {
    "diag": {
      "enabled": true,
      "rssi_degraded_dbm": -80,
      "counter_saturate": 999
    }
  }
}
```

Until configuration sync is implemented on-device, only Kconfig defaults apply.
`dbmap_diag_apply_desired_payload()` is the merge hook for that future path.

The Output command contract is not yet implemented as a stable, versioned
schema. The current firmware supports a pilot relay and audio subset. Commands carry
`protocol_version: 1`. A command that omits `protocol_version`, or includes
any other value, is logged and ignored: the firmware does not drive GPIO/audio and
does not publish an acknowledgement.
`RELAY_1_ON` needs an integer `duration_s` from 1
through 3600, drives GPIO16 high for that many seconds, and blinks the onboard
GPIO2 LED during the interval. `RELAY_1_OFF` switches both outputs off
immediately. `AUDIO_PLAY_HTTPS` needs an `https://` `url` and starts Helix MP3
streaming to the MAX98357. `AUDIO_PLAY_FILE` needs a `path` under the LittleFS
`/media` mount (relative name or `/media/...`). `AUDIO_STOP` stops playback.
The firmware logs the received JSON and publishes the action
result to the acknowledgement and status topics. Commands without a supported
action or valid fields are rejected. GPIO16 is assumed active-high; verify
the relay module's electrical polarity before connecting it. The optional
`message_type: "output-test"` field selects a short double-pulse GPIO2 pattern
for testing. A missing field or any other value uses the standard alert blink
pattern.

The Output firmware synchronizes its UTC clock through SNTP and includes the
UTC receive time in command console logs. The NTP server is set by
`NTP_SERVER` in the builder environment (default `se.pool.ntp.org` if unset) at
firmware build time; the value is written into `CONFIG_DBMAP_NTP_SERVER`. If the
clock has not synchronized yet, the log identifies the timestamp as
unsynchronized.

The intended versioned command schema includes an absolute `expires_at_utc`
timestamp:

```json
{
  "protocol_version": 1,
  "message_type": "output-test",
  "action": "RELAY_1_ON",
  "duration_s": 5,
  "expires_at_utc": "2026-10-06T10:05:00Z"
}
```

`expires_at_utc` is the semantic validity deadline, independent of transport.
It must be an ISO 8601 timestamp with an explicit timezone. Device-side expiry
validation is now implemented; the firmware checks the timestamp and ignores
expired commands. The pilot acknowledgement and status payload looks like:

```json
{"node_id": "OUT-011", "action": "RELAY_1_ON", "result": "relay_1_on", "duration_s": 5}
```

Command, acknowledgement, and status payloads do not yet have a stable,
versioned schema. An acknowledgement reports that the firmware issued GPIO
operations; it does not independently confirm the relay's physical state.

### OTA update status (Output)

After a successful OTA image install (boot slot switched, before reboot), the
device publishes a QoS 1 `status` message and waits up to 5 seconds for MQTT
PUBACK. Missing MQTT or PUBACK timeout must not block the reboot. A minimal
pending record (previous version, target version, firmware id) is written once
to NVS so the outcome can be reported after boot if the pre-reboot publish was
lost. After the install report, firmware enters **OTA reboot pending**: Wi-Fi/MQTT
reconnects are frozen, expected teardown is not counted as a connectivity
incident, optional quick MQTT disconnect runs for at most 500 ms, then reboot.

```json
{
  "protocol_version": 1,
  "message_type": "ota_update",
  "event": "install_succeeded",
  "ota_phase": "installed_pending_reboot",
  "reboot_reason": "ota",
  "node_id": "OUT-011",
  "firmware_version": "0.1.4",
  "previous_firmware_version": "0.1.4",
  "target_firmware_version": "0.1.5",
  "firmware_id": "…"
}
```

`firmware_version` here is still the **running** (old) image. `reboot_reason`
is `ota` and is distinct from diag `last_reset_reason` (for example `SW` after
`esp_restart`). A software reset alone does not prove the reboot was OTA.

After reboot, once MQTT is up and a pending-verify image is marked valid, the
device publishes:

```json
{
  "protocol_version": 1,
  "message_type": "ota_update",
  "event": "boot_confirmed",
  "ota_phase": "boot_confirmed",
  "reboot_reason": "ota",
  "firmware_version": "0.1.5",
  "previous_firmware_version": "0.1.4",
  "target_firmware_version": "0.1.5"
}
```

Normal `hello` / `health` / `keepalive` continue to report the actual running
`firmware_version`. The Hub records `ota_install_reported` when the pre-reboot
status arrives, keeps a pending transition, and confirms with
`ota_boot_confirmed` when either the boot status or a later hello/health shows
the target version. Installed-pending-reboot is not the same as a confirmed
boot into the new image.

## Delivery and timing

MQTT uses MQTT 3.1.1 over TLS. The current QoS behavior is:

| Message | QoS |
| --- | --- |
| `hello` | 1 |
| Output `health` and `keepalive` | 0 |
| Output `status` | 1 |
| Ear `status` (OTA install / boot confirmation) | 1 |
| Output command subscription | 1 |
| Ear observation publication and hub subscription | 1 |
| `ack` | 1 in the current Output firmware |

The hub does not rely on retained observation messages and rejects them.
Commands must not be retained. Health/status messages are not a durable
history; QoS 0 messages may be lost. QoS 1 may deliver duplicates, so
consumers of durable observations must deduplicate by observation ID.

MQTT QoS describes delivery assurance; it does not describe whether a command
is still semantically valid. The command's `expires_at_utc` remains
authoritative for every transport. The current broker connection uses MQTT
3.1.1 and therefore has no MQTT 5 Message Expiry Interval. If the transport is
later upgraded to MQTT 5, the hub may additionally set Message Expiry Interval
from the command's remaining lifetime when publishing. Broker expiry is
defense in depth only: Output must still check `expires_at_utc`, since queued
or duplicated delivery must never make an expired command executable.

MQTT clients currently negotiate a 30-second keepalive. The existing
ESP-Output publishes hello and health/keepalive at approximately 30-second
intervals. An Ear duty-cycle/poll schedule, including the previously
considered 24-hour poll, is not implemented and remains to be specified with
the Ear firmware.

## Transport and authentication

- The broker accepts MQTT over TLS on port `8883`. The broker certificate is
  validated against the local CA by firmware and clients.
- Broker client certificates are not required. Current MQTT authentication is
  per-node username/password, not mutual TLS (mTLS).
- Node credentials are issued during HTTPS provisioning and scoped by broker
  ACL to that node's topics.
- The bootstrap API is reached through Nginx over HTTPS on port `8443` by default. Administrative API routes
  require `Authorization: Bearer <admin-token>`. Initial provisioning uses a
  one-time bootstrap token; the hub stores its hash and consumes it once.
- Never commit private CA keys, device credentials, bootstrap tokens, or local
  Wi-Fi secrets. See [Security Policy](../SECURITY.md).

## Configuration versions and state

The hub stores desired state and reported state separately.

| Version/state field | Meaning |
| --- | --- |
| `firmware_version` | Desired or reported firmware release identifier. |
| `esp_idf_version` | Running ESP-IDF version in hello and health payloads when supported by the firmware. |
| `config_version` | Desired or reported configuration revision. |
| `calibration_version` | Desired or reported calibration revision. |
| `classifier_version` | Desired or reported classifier revision. |
| `payload` | Extension object for desired or reported data. |

An administrator updates desired configuration/version fields with
`PUT /api/v1/nodes/{node_id}/desired` (not `firmware_id`). Changing Desired
firmware for OTA uses `POST /api/v1/nodes/{node_id}/firmware-selection`, which
sets both `firmware_id` and `firmware_version` from a catalog entry. Node APIs
return both `desired` and `reported` state and calculate
`pending_configuration_change` by comparing the version fields. Empty Desired
string fields (UI "Not set", for example `classifier_version=""`) mean **no
requirement** and do not create a pending mismatch; only explicit non-empty
Desired values are compared. Integer revision counters such as `config_version`
are always compared when present (including `0`). Nodes currently report
versions in their periodic messages. Desired configuration is stored by the hub
but is not yet delivered over MQTT, and firmware does not yet apply or
acknowledge configuration revisions. That synchronization behavior must be
defined before configuration delivery is treated as operational.

## HTTPS API surface

Nginx exposes these routes on the installation origin. Device, session, user, and group routes are served by Hub. Observation reports, Events, and Weather are served by Observations.

The current relevant endpoints are:

| Endpoint | Purpose | Authentication |
| --- | --- | --- |
| `GET /api/v1/session` | Identify the role associated with a local access token. | Admin or viewer access token |
| `GET /api/v1/devices/` | Read paginated device status and installation summaries with `device_id` and `hub_id`. | Admin or viewer access token |
| `POST /api/v1/nodes` | Create a node and issue its one-time bootstrap token. | Admin bearer token |
| `POST /api/v1/provision` | Consume the bootstrap token and issue per-node MQTT credentials, topics, and a one-time device API token. Ordinary calls require `provisioning_state=pending`. | One-time bootstrap token |
| `GET /api/v1/device/desired-firmware` | Read the authenticated device's Desired firmware id, version, and the app SHA-256/size when the Desired catalog entry matches the node type, hardware revision, and Desired `firmware_version` (candidates allowed when they are the Desired id). If id and version disagree, id/version are still returned but SHA/size are empty so the device will not OTA. ESP-Output calls this at boot and every 60 minutes. On version mismatch with a non-empty id, SHA, and size it starts one OTA attempt and aborts without switching slots if the downloaded app descriptor version differs from Desired. | Device API token. Not OPA. |
| `GET /api/v1/device/ota-image` | Download the app for the authenticated node's current Desired firmware only. The catalog entry must match the node type and registered hardware revision. No firmware id in the path or query. Rejects when Desired `firmware_version` does not match the catalog entry for `firmware_id`, and rejects images larger than the Output OTA slot (`0x1C0000`). Response includes `X-Content-SHA256`. | Device API token. Not OPA. |
| `GET /api/v1/devices/{device_id}` | Read one node's identity and desired/reported state. | Admin or viewer bearer token |
| `PUT /api/v1/nodes/{node_id}/desired` | Replace desired configuration/version fields. Does not change `firmware_id`. When `firmware_id` is set, rejects a `firmware_version` that does not match that catalog entry. Use `POST /api/v1/nodes/{node_id}/firmware-selection` to change Desired firmware for OTA. | Admin bearer token |
| `PUT /api/v1/devices/{device_id}/lifecycle` | Activate or deactivate the device, including broker authorization. | Admin bearer token |
| `PUT /api/v1/devices/{device_id}/installation` | Store mandatory WGS84 latitude/longitude and optional placement metadata. | Admin bearer token |
| `GET /api/v1/observations` | Read persisted observation reports as `{pagination, reports}` (shared pagination contract; collection key remains `reports`). | Admin or viewer bearer token |
| `GET /api/v1/weather` | Read one shared Weather record by `record_id`, or a grid cell for `latitude` and `longitude`. `record_id` does not contact the supplier. `ensure=true` may retrieve a missing hour for publication. Event Details does not set `ensure`. | Admin or viewer bearer token |
| `GET /api/v1/events` | Read persistent Events as `{pagination, events}`. Filters: `state` (`candidate` or `promoted`), `device_id`, `observation_id`, `analysis_ref`, and optional overlapping `interval_from` / `interval_until`. | Admin or viewer bearer token |
| `GET /api/v1/events/{event_id}` | Read one Event, including members and the opaque analysis object. | Admin or viewer bearer token |
| `POST /api/v1/events` | Create one Event. This is not idempotent; the publisher matches an existing Event and uses PUT. | Admin bearer token |
| `PUT /api/v1/events/{event_id}` | Revise one Event. Identical content is `unchanged`. Membership may grow. Promotion keeps `event_id`. Demotion and membership removal return 409. | Admin bearer token |
| `GET /api/v1/users` | List internal users as `{pagination, items}`. | Admin or viewer bearer token |
| `GET /api/v1/groups` | List groups as `{pagination, items}`. | Admin or viewer bearer token |

### Hub list pagination

Observation listing optionally accepts timezone-aware `received_from` (inclusive)
and `received_before` (exclusive). These filter by Hub reception time before
pagination. Keep them unchanged when following a snapshot across pages.

`GET /api/v1/devices/` follows the same list contract as users and groups.
Device rows sort by creation time and then `device_id`, in the requested
direction. Filters are `node_type`, `status`, `lifecycle_state`, `owner_id`,
`hub_id`, and case-insensitive `search` across the device ID, Hub ID, and
current owner name. In Local, the public `device_id` is the existing Local
node ID and `hub_id` names the serving Hub. Device-facing provisioning,
MQTT, and observation messages keep their existing technical identifiers.

The device, observation, user, group, Event & Track, and Local Hub Device Monitor event collections use this envelope shape where listed below:

```json
{
  "pagination": {
    "total_count": 0,
    "page": 1,
    "page_size": 200,
    "total_pages": 0,
    "order": "newest",
    "snapshot_id": null
  },
  "items": []
}
```

Defaults and limits: `page=1`, `page_size=200`, maximum `page_size=500`, `order` is `newest` or `oldest`. `total_count` / `total_pages` reflect the filtered snapshot. Empty results return `total_count=0`, `total_pages=0`, an empty collection, and `snapshot_id=null`.

Resource-specific differences:

| Resource | Collection key | Order key + tie-breaker | Snapshot boundary |
| --- | --- | --- | --- |
| Observations | `reports` (retained) | `received_time_utc`, `id` | Autoincrement `Observation.id` |
| Events | `events` | `updated_at`, `id` | Autoincrement `events.id` (excludes Events created later; a revision of an existing row remains visible) |
| Users | `items` | `created_at`, `user_id` | SQLite `rowid` (UUID PK is not monotonic) |
| Groups | `items` | `created_at`, `group_id` | SQLite `rowid` (UUID PK is not monotonic) |
| Local Hub Device Monitor events | `items` | `occurred_at`, `event_id` | Shared monotonic Device Monitor event sequence across Hub-observed and device-reported rows |

The Local Hub Device Monitor events endpoint uses `page_size=30` by default
and allows up to 500 items per page; the other list endpoints use the defaults
above. A Device Monitor snapshot excludes later inserted event rows from both
sources. Updates to an existing aggregated diagnostic row remain visible,
matching the retained Events collection behavior.

Pass `pagination.snapshot_id` from the first page on later requests so concurrent inserts do not duplicate or omit rows mid-traversal. Observations also accept deprecated `limit` as an alias for `page_size`.

### Event publication matching

`event_id` is assigned when an Event is created and does not change when membership grows or the state moves from `candidate` to `promoted`. `analysis_ref` stores the current analysis candidate or promoted id. Those analysis ids are not stable across snapshots, so they are not the persistent identity.

`scripts/observation_publish.py publish events` reads Observations from the analysis source and writes Events to the publication destination. `--target` selects the source. `--publish-target` selects the destination and defaults to the source. See [Observation publishing](observation-publish.md).

The script matches each analysis result to stored Events on the destination:

- Members are the existing device id and Observation id. dBmap passes the analysis `node_id` through as `device_id` because that is the Local device id. Observation reports are not copied.
- Matching uses `provenance.source_hub_id` as the source-installation scope. A stored Event participates only when that value equals the publication's source installation. The same device id, Observation id, or analysis reference from another installation does not update it, and the script does not invent a second device identifier.
- No intersecting Event and an unused analysis reference creates an Event.
- The same members, or stored members that are a subset of the new members, update that Event. A promoted Event is left unchanged when a later result is only a candidate.
- A shorter window whose members are a subset of a stored Event does not remove members, demote the Event, or delete anything.
- A partial member overlap, a match against more than one Event, or an analysis reference that points at a different Event is reported as a conflict. The script does not merge or create another Event for that result.

Repeating the same analysis therefore updates or leaves the same Event. It does not replace the whole table.

Matching is a read followed by one POST or PUT. It does not lock the destination. Two overlapping publisher executions can both see no matching Event and both create one. Sequential manual publication is the supported execution model. There is no general reconciliation or processing engine.

An Event list snapshot fixes which `events.id` values are included. It does not freeze the later contents of those rows. A revision of an included Event remains visible. An Event created after the snapshot starts is excluded. An interval filter omits an Event that has no endpoint when that bound is set.

The local web UI accepts an admin or viewer bearer token. Viewer access follows the GET routes marked for a viewer in the table above, including observations and Events. Write routes stay with the administrator. Device status
is derived from the most recent Hub keepalive: online within `DBMAP_DEVICE_ONLINE_WINDOW_S` (default 90 seconds),
otherwise offline. See the [local deployment guide](./local-deployment.md)
for configuring the two local tokens.

Track APIs, a general node polling endpoint, and configuration
delivery are not implemented.

### EAR runtime diagnostic snapshot

Managed EAR builds can attach `ear_p8: 1` to the existing health/keepalive
`diag` object. The marker applies to that message's snapshot. Omitted numeric
fields represent zero when the marker is present. A missing marker means the
message has no Package 8 snapshot. The legacy diagnostic path still decides
whether the base object exists. Hello carries no snapshot.

`ear_p8_seq` counts completed snapshot publications modulo 2³². Compare
snapshots within the same boot. The sequence stops advancing when the managed
loop stops publishing, including after OTA closes its lifecycle gate. The
snapshot combines completed EAR state with a locked sample from the mic task.

For each managed `start`, `periodic` and `end`, `obs_<kind>_attempts` counts actual
Observation Manager callback dispatches. A retry is another dispatch for the
same Observation. A completed dispatch increments one outcome:

- `obs_<kind>_publish_accepted` means ESP-MQTT returned a positive QoS 1 message
  ID. The client may have queued the message during a disconnect race without
  completing an initial write. PUBACK and Hub retention are separate.
- `obs_<kind>_mqtt_publish_failed` means the SDK was called and returned a
  nonpositive result. An initial write error can leave an outbox entry eligible
  for later transmission.
- `obs_<kind>_pre_mqtt_fail` means the callback returned without calling the SDK,
  including connection guards and report preparation failures.

Before saturation, the outcomes sum to attempts in each completed snapshot
within one manager lifetime. Detached OTA, Critical Path, and legacy RMS
publishes are outside these counters. Legacy publish rejection and disconnect
counters retain their original scope.

`mic_windows_published` counts PCM jobs stored in the mic slot.
`mic_pcm_pending` is its current occupancy. `mic_pcm_overwrites` counts
replacement of pending jobs, `mic_pcm_reset_discards` counts pending jobs cleared
on reset, and `mic_pcm_projection_failed` counts failed projection after a take.
`mic_pcm_legacy_takes` counts successful takes by the fallback PCM consumer.
Mic totals persist through an AE restart. `pcm_jobs_taken` counts successfully
projected AE jobs within `ae_epoch`, which advances at each successful AE start.
Use these as stage counters. Mic read failures can prevent a job from being
published, and the producer and AE counters have different reset boundaries.

`ae_analyze_ok` counts successful acoustic analysis calls. `ae_analyze_fail`
includes invalid input, analysis errors and missing aligned L0. Both can
increment for the same job when a later check fails. `sig_build_failed` counts
signature builder failures, `sig_publish_rejected` counts AE publisher time
validation failures, and `sig_accepted` counts successful AE publisher calls
that dispatch listeners.

CE, policy and OM fields expose existing occupancy, decisions, admission and
failure totals. Policy counts are poll decisions and can repeat for one
candidate. New mic totals, signature outcome totals and managed publish
accounting saturate at 2³² − 1. `ear_p8_saturated` indicates an increment could
not be represented. Existing copied module totals retain their original reset
and unsigned wrap behavior. Treat decreases as discontinuities in delta
calculations. Gauges describe sampled occupancy.


## Firmware collections and package validation

Local and Regional expose the same `/api/v1/firmware/catalog` API. Every request, including requests without query parameters, returns the
standard `items` and `pagination` envelope and catalog `counts`. Page
numbers start at 1, page size defaults to 200 and is bounded at 500, and
order is `newest` or `oldest`. Creation time and firmware ID determine
ordering. Reuse the integer snapshot ID when navigating pages. Filter by
`status=registered` or `status=candidate`. The counts cover both statuses
within the snapshot irrespective of the selected filter. Status transitions
or deletion can change a snapshot's membership; clients can start a fresh
snapshot to see the current catalog. The optional parameters are `page`, `page_size`, `order`, `snapshot_id` and `status`.

The optional Local builder uses `/api/v1/firmware/targets` and
`/api/v1/firmware/builds`. Both collections always return `items` and `pagination` with the same defaults and limits. Targets use the configured registry order (reversed for oldest); the registry is fixed during a builder process lifetime. Builds additionally support filtering by job status (`all`, `not_deleted`, `queued`, `running`,
`succeeded`, `failed`, or `deleted`), along with `active_count` and
`deleted_count`. Jobs are ordered by creation time and ID. The build snapshot
is an integer creation-time boundary in microseconds. Job states remain live
so polling can report progress and outcomes. The Local builder authorizes human requests through
`GET /api/v1/firmware/build-authorization` on its Hub. The Hub checks
authentication and the administrator OPA action `firmware.build.manage`.
See the [Firmware Builder OpenAPI contract](./firmware-builder-api.openapi.yaml)
for the Local-only build endpoints.

Both Hubs use the independently installable `sp-firmware` package
(`sensor_platform.firmware`) and the configured firmware target registry.
Validation checks sidecar and manifest metadata, SHA-256, CRC, supported flash
offsets, component hashes, firmware series and SDK family, and embedded
application identity for mapped series. A catalog upload permits a ZIP up to
128 MiB plus a matching metadata sidecar up to 64 KiB. Known provisioning
credentials in configuration metadata are rejected. The catalog paths and
device OTA paths retain their existing ownership and authentication.

Both Web applications use the shared `sp-firmware-web` catalog, upload,
and sub-tab components. Local also consumes the builder component. The reusable `sp-status-web` component
renders contextual operation feedback with severity, dismissible completed
messages and readable technical details. Resource summaries and background
loading status are independent of operation feedback.

The Local Hub Devices tab uses `sp-device-web` for its tab structure,
registration subtab, and presentation. The Local Hub Web host supplies device
data, authorization, firmware handling, and USB registration operations.

Local device-compatible firmware and deployment-attempt history are paginated with the same defaults and limits. Compatibility filtering precedes paging; deployment history sorts by start time and attempt ID.
