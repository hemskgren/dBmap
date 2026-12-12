# Sensor Platform architecture

Long-term architectural reference for this repository.

**Normative decisions:** [ADR 0001](./adr/0001-sensor-platform-architecture.md).  
**This document** summarizes structure, terminology, ownership, and what is implemented versus planned. It does not claim that future capabilities already exist.

---

## 1. High-level architecture

```mermaid
flowchart TB
  subgraph platform [Shared Sensor Platform]
    DevMgmt[Device management]
    ObsIntel[Observation and intelligence]
    SharedLibs[Drivers acquisition DSP connectivity libs]
  end

  subgraph products [Product modules]
    DBmap[dBmap]
    Nose[N.O.S.E. future]
    Mon[MON future]
  end

  subgraph profiles [Deployment profiles same artifacts]
    Community[Community]
    Enterprise[Enterprise]
  end

  SharedLibs --> DevMgmt
  SharedLibs --> products
  DevMgmt --> ObsIntel
  products --> ObsIntel
  platform --> Community
  platform --> Enterprise
  products --> Community
  products --> Enterprise
```

**Implemented today:** Local Hub for device identity, lifecycle, health, keepalive, configuration, and desired state. Local Observations, a separate process, receives EAR observation reports on its own MQTT connection and stores them. It also owns admission statistics, Map Objects, persistent Events, and shared Weather records. See [Observations service](./architecture/observations-service.md). Ear and Output firmware share `node_common`. Admin and viewer bearer tokens authorize the HTTPS APIs. Operations and the firmware builder are optional Compose profiles. The Regional installation runs a Regional Hub, web UI, OPA, and Nginx. It does not run Observations.

**Not implemented:** N.O.S.E., MON/Modbus, Community sharing services, Enterprise tenancy, ordinary-user OIDC login, a Track resource, automatic creation of Events from incoming reports, and a standalone Devices container. `identity.track_id` on a report is stored metadata. It is not a Track.

---

## 2. Terminology and ownership

### 2.1 Core terms

| Term | Definition | Ownership |
| --- | --- | --- |
| **Sensor Platform** | Shared codebase and versioned components for device lifecycle and observation infrastructure | Platform |
| **Product** | Domain application on the platform (dBmap, future N.O.S.E., MON) | Product team / module |
| **Deployment profile** | Community or Enterprise configuration of the **same** versioned artifacts | Ops / install config |
| **Device** | Registered node with Hub-scoped identity | Platform (device management) |
| **Observation** | One device report episode (identity + context + product measurement schemas) | Platform envelope; product schemas |
| **Track** | Continuity of a source or pattern on one device across Observation episodes | A device may send `identity.track_id`. Observations stores that value with the report. There is no Track resource or Track API. |
| **Event** | A stored correlation of member Observations, with state `candidate` or `promoted` | Observations persists Events. Manual analysis and publication write them. Incoming reports do not. |

### 2.2 Observation identity (protocol v1)

| Field | Role today |
| --- | --- |
| `observation_id` | Report episode UUID (START/PERIODIC/END share one id) |
| `sequence_number` | Per-node MQTT dedup key with `node_id` |
| `track_id` | Optional continuity UUID. Observations stores it with the report and does not mint a Track. |
| `termination_reason` | Includes `natural`, `invalid_hold`, `ota_reboot`, and `report_rotation` |

`report_rotation` means the **Observation report episode** ended for reporting budget/interval reasons. Physical continuity is indicated by a stable `track_id`, not inferred from the reason alone.

### 2.3 Schema families

| Schema | Family | Status |
| --- | --- | --- |
| Observation envelope (`protocol_version`, `identity`, `context`, `spatial`, …) | **Platform** | Implemented |
| Acoustic `measurements` L0, `signature` L1, `dynamics` L2 | **dBmap** | Implemented (Ear publishes; Observations stores) |
| `assessment` `ear_hyp_v1` / `ear_hyp_v2`, `evidence` `ear_ev_v1` / `ear_ev_v2`, `debug` `ear_dbg_v1` | **dBmap** | The observation store accepts both assessment schemas. Firmware does not have to emit them for the store to accept a report. |
| Future `nose_*` / `mon_*` schemas | Product-specific | Not defined |

Current Ear payloads are acoustic. The observation envelope does not yet accept a non-acoustic product schema in place of L0/L1/L2.

### 2.4 Current services

| Capability | Current implementation |
| --- | --- |
| Devices | Hub owns identity, registry, lifecycle, installation metadata, health, keepalive, configuration, desired state, and device APIs. There is no standalone Devices container. |
| Observation reports | Local Observations receives EAR reports on its own MQTT connection and is the report store. Hub does not subscribe to those reports. Admission statistics are Observations counters, separate from device-reported counters on Hub. |
| Events | Observations stores Events with state `candidate` or `promoted`. `scripts/observation_publish.py publish events` writes them from a manual analysis run. A promoted Event cannot return to `candidate`. |
| Tracks | Not a stored resource. `identity.track_id` remains report metadata. `scripts/hub_event_track.py` summarizes observation lifecycles. It does not create Events or Tracks. |
| Weather | Observations stores shared Weather records. An Event reference points at a record. The measurement is not a field inside the Event analysis document. |
| Map Objects | Observations stores temporary Map Objects. The Local Map can show device markers and a published analysis layer when `SP_MAP_ENABLED=true`. Event details can focus that layer by persistent Event id. Publication does not create a permanent Events layer. |
| Infrastructure monitoring | The optional `operations` Compose profile owns infrastructure and Docker runtime diagnostics. Hub remains functional when Operations is absent. |
| Regional | The Regional installation runs Regional Hub, web, OPA, and Nginx. It does not run Observations and does not receive Local reports automatically. |

### 2.5 Responsibility matrix

| Concern | Platform | dBmap | N.O.S.E. / MON |
| --- | --- | --- | --- |
| Provision, OTA, MQTT health, node identity | Own | Use | Use |
| Observation ingest, persistence, generic APIs | Own | Publish product schemas | Publish product schemas |
| Event record and report storage | Observations stores reports, admission statistics, Events, Weather, and Map Objects | Acoustic scoring and publication stay in the dBmap tool | Publish product schemas when those products exist |
| Track service | Not built. `track_id` is report metadata | Do not treat `track_id` as a Track | Same |
| Acoustic DSP (RMS, FFT, L0–L2) | Shared **libs** | Product use | Must not depend |
| VMA / aircraft / drone / explosion meaning | No | Own | No |
| Modbus / building infrastructure meaning | Driver libs when needed | No | MON owns |
| Community sharing / Enterprise tenants | Optional platform capabilities | Consume | Consume |

---

## 3. Sensor component categories

Dependency rule: **lower layers must not import product interpretation.**

```mermaid
flowchart BT
  drv[Hardware and communication drivers]
  acq[Sensor acquisition]
  dsp[Generic signal processing]
  conn[Device connectivity and lifecycle]
  obs[Observation transport and infrastructure]
  prod[Product interpretation and workflows]

  drv --> acq
  acq --> dsp
  dsp --> obs
  conn --> obs
  obs --> prod
```

| Category | May contain | Must not contain |
| --- | --- | --- |
| Drivers | I2S, UART/Modbus (when real), GPIO | Hypothesis labels, warning policy |
| Acquisition | Buffers, windows, polling cadence | Product event names |
| Signal processing | RMS, FFT, spectral scalars | “probable helicopter”, VMA identity |
| Connectivity / lifecycle | Wi-Fi, MQTT, provision, OTA, health | Product UX rules |
| Observation transport | Envelope, episode, and sequence. The device publishes. Observations ingests the report. | Product-only required fields for all node kinds |
| Product modules | Domain hypotheses, workflows, product UI | Forced deps on unrelated product stacks |

dBmap `ear_observation` requires Platform `mic` plus product `ear_acoustic` to publish an Ear report. Platform `observation` does not require acoustic code.

---

## 4. Community versus Enterprise

| | Community | Enterprise |
| --- | --- | --- |
| Code / images | Same versioned builds | Same |
| Difference | Config, modules, IdP, policy, branding, optional share services | Config, tenants, IdP, policy, private-only default |
| Standalone private Hub | Supported | Supported |
| Requires Community cloud | **No** | **No** |

Identity direction (future): stable internal user UUID; multiple external IdPs; organization membership; roles; explicit share grants; Enterprise tenant isolation. See [Identity and operating modes](./identity-and-operating-modes.md) for **current** behaviour (admin/viewer tokens; user tables without ordinary login).

---

## 5. Decisions and current limits

### Decided (this ADR)

1. One shared codebase; products consume platform capabilities.
2. Community and Enterprise are profiles, not forks or long-lived branches.
3. Product interpretation must not leak into generic sensor components.
4. Observation envelope is multi-product; L0/L1/L2 and `ear_*` schemas are dBmap-specific.
5. Identity/tenancy/sharing direction is documented; **not** implemented here.
6. Logical module boundaries before microservices; no premature registries/plugins/Modbus frameworks.

### Not implemented

These are absent from the current system. The sentences do not schedule them.

- A Track resource or Track API. Reports may still include `identity.track_id`.
- Automatic processing that creates or updates Events from incoming reports. Publication remains a manual tool.
- Observations on the Regional installation.
- Ordinary-user OIDC login, Community sharing, and Enterprise tenancy.
- N.O.S.E. and MON products, including a Modbus driver.
- A schema-pluggable observation measurement path for a non-acoustic device. Current Ear reports use the acoustic payload.
- A shared multi-engine bus or platform module runtime. On-device Audio Engine and Candidate Engine code exists for Ear firmware. That on-device candidate is not an Observations Event. Design: [ADR 0002](./adr/0002-audio-and-candidate-engine.md) and [audio and candidate engine](./architecture/audio-and-candidate-engine.md).

---

## 6. Evolution principles

1. **Preserve** existing Ear firmware and protocol v1 clients.
2. **Logical** Hub/firmware module ownership before new processes.
3. **Same** container/firmware tags for Community and Enterprise; differ by config and policy.
4. **Optional** services (today: Compose profiles) stay optional.
5. **No** Community dependency for private installs.

---

## 7. Firmware ownership

| Layer | Path | Owns |
| --- | --- | --- |
| Platform | `firmware/platform/` | `node_common`, `mic` (I2S RX + generic audio metrics/reported values), `observation` (seq, episode registry, generic gate helpers) |
| dBmap Ear | `firmware/products/dbmap/ear/` | `ear_acoustic` (L0–L2), `ear_observation` (activity policy + acoustic Observation JSON) |

Future product observation modules (`nose/`, `monitor/`) are not present. Platform must not depend on product modules. The historical layout note is [firmware Sensor Platform Step 1](./firmware-sensor-platform-step1.md).

---

## Related documents

| Doc | Role |
| --- | --- |
| [ADR 0001](./adr/0001-sensor-platform-architecture.md) | Normative decisions |
| [Firmware Map](./firmware-map/README.md) | Platform × hardware × product × IDF capacities and performance evidence index (docs only; does not replace Kconfig/`#define`) |
| [ADR 0003](./adr/0003-critical-observation-path-and-shared-evidence.md) | Proposed Critical Observation Path — lifecycle slice in source; auto-detect deferred |
| [Firmware Sensor Platform Step 1](./firmware-sensor-platform-step1.md) | Historical layout record |
| [ESP-IDF 6.1 migration assessment](./firmware-esp-idf-6.1-migration-assessment.md) | Historical toolchain evaluation |
| [Protocol](./protocol.md) | Wire contract (Observation v1) and the current HTTPS routes |
| [Identity and operating modes](./identity-and-operating-modes.md) | Current identity behaviour |
| [Observations service](./architecture/observations-service.md) | Current Observations boundary |
| [Connectivity](./connectivity.md) | MQTT/HTTPS topology |
| [Local deployment](./local-deployment.md) | How to run the Local installation |
| [Platform readiness review](./platform-readiness-review.md) | Historical Hub/Output readiness checklist |
