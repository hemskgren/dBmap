# Platform Firmware Map

Traceable index of **Sensor Platform**, **hardware**, **product**, and **ESP-IDF**
composition for dBmap firmware. [targets.json](targets.json) defines the build
targets consumed by the builder and Hub. Kconfig, compile-time definitions and
the project defaults govern firmware behavior.

| Build target | Firmware series | SDK policy | Pinned build container stage |
| --- | --- | --- | --- |
| `output-esp32` | 0.7.x (existing Output series) | 5.4.x | `baseline` · v5.4.4 |
| `ear-esp32-s3` | 0.8.x | 5.4.x | `baseline` · v5.4.4 |
| `ear-esp32-s3-idf6` | 0.9.x | 6.x | `candidate` · v6.1.1 |

ESP-IDF v6.1.1 is the primary EAR development track. Use `ear-esp32-s3-idf6`
for new 0.9.x work. ESP-IDF v5.4.4 remains supported for EAR 0.8.x
compatibility and rollback, and remains the Output SDK. Build target
selection stays explicit. The existing `baseline` and `candidate`
container-stage identifiers also preserve compatibility with the offline
A/B build procedures.

Both EAR targets build `firmware/esp-ear` using the existing EAR diagnostic
profiles. Each job gets a private source copy, sdkconfig, dependency inputs and
build output. The candidate uses the pinned offline MQTT and cJSON packages.
The standard 0.9.x EAR build uses unicast endpoints. EAR 0.8.x and Output retain their network defaults.

Build results and release metadata carry the application version and SDK
version. For the governed series, the catalog checks these against the ESP
application descriptor, chip and target. OTA also checks the selected
device's type and hardware revision. Reporting firmware includes its running
SDK version in hello and health. See the [offline build procedures](../../firmware-builder/comparison/README.md).

**First documented composition**

| Axis | Value |
| --- | --- |
| Product | dBmap EAR |
| Hardware profile | `esp32-s3-n16r8` |
| Builder target | `ear-esp32-s3-idf6` |
| Primary ESP-IDF | `v6.1.1` |

## Document map

| Path | Role |
| --- | --- |
| [schema.md](./schema.md) | Value classes and documentation rules |
| [platform/capabilities.md](./platform/capabilities.md) | Sensor Platform capabilities (product-independent) |
| [hardware/esp32-s3-n16r8.md](./hardware/esp32-s3-n16r8.md) | Hardware profile |
| [idf/v5.4.4.md](./idf/v5.4.4.md) | Active IDF pin and authority |
| [products/dbmap-ear/profile.md](./products/dbmap-ear/profile.md) | EAR product profile |
| [products/dbmap-ear/capacities.md](./products/dbmap-ear/capacities.md) | Verified capacities and limits with sources |
| [records/TEMPLATE-perf-record.md](./records/TEMPLATE-perf-record.md) | Performance evidence template |
| [records/](./records/) | Filled performance records (none migrated yet; see below) |

Normative Platform architecture: [Sensor Platform architecture](../sensor-platform-architecture.md),
[ADR 0001](../adr/0001-sensor-platform-architecture.md).

## Three levels (do not collapse)

1. **Sensor Platform** — generic infrastructure and invariants (episode registry
   model, sequence allocator, mic acquisition APIs, shared diag).
2. **Hardware profile** — board/chip capabilities and constraints (flash, PSRAM,
   clocks, I2S/mic wiring facts supported by repo sources).
3. **Product profile** — EAR policies and product modules (Obs Manager, CE, AE,
   RMS thresholds, reporting schemas).

EAR-specific settings stay in the product profile even when they are numerically
interesting. Do not move them into Platform documentation to appear “generic.”

## Value classes

Every numeric or status claim must use exactly one class from
[schema.md](./schema.md): `configured`, `architectural_limit`, `proposed`,
`measured`, or `verified_operating`. These are not interchangeable.

## Proposed architecture (not configured)

See [ADR 0003](../adr/0003-critical-observation-path-and-shared-evidence.md) (**Proposed**).
Firmware Map product docs may list matching rows with value class **`proposed`**
only. They are **not** implemented, configured, measured, or verified.

| Topic | Map / ADR status |
| --- | --- |
| Critical Observation Path | Lifecycle in source (detection disabled); ADR 0003 still Proposed |
| Critical active capacity (1 per EAR) | `proposed` — not configured |
| Critical overflow (Obs vs evidence capacity) | `proposed` in ADR 0003 — sizes unresolved; prefer overflow evidence (B) |
| Critical trigger latency | Completed-window MVP; measure four intervals — not measured |
| `context.origin` / `critical_path` | Hub schema + EAR payload accept `critical_path`; auto-detect still disabled |
| DoA / TDOA | Not implemented; any interval (e.g. 3 s) is `proposed` lab intent only |
| Analysis Scheduler / Resource Manager | Future Platform — not implemented |
| ESP-IDF migration | v6.1.1 is primary for EAR 0.9.x. v5.4.4 remains supported for EAR 0.8.x and Output. |

Stereo pair ΔRMS / Δpeak is **not** direction estimation
([AE types](../../firmware/products/dbmap/ear/audio_engine/include/ae_types.h)).

## Performance records

Use [records/TEMPLATE-perf-record.md](./records/TEMPLATE-perf-record.md). Reuse
existing UART/diag instrumentation; do not invent measurements.

**M3 migration status:** no existing L1/L2 diagnostic write-ups qualified for
migration into a filled record (missing git SHA, firmware/platform versions,
test date/duration, and/or device soak completeness). See
[records/README.md](./records/README.md).

## Maintenance rules

- Cite source file + symbol / Kconfig / builder key for every `configured` value.
- Prefer linking to diagnostics docs over copying large tables.
- When source and older docs disagree, record the discrepancy; do not silently
  “fix” it in the map.
- Keep ESP-IDF and hardware as separate comparison axes.
