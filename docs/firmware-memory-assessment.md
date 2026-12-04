# Sensor Platform firmware memory assessment

This records candidates under [issue #100](https://github.com/hemskgren/dBmap/issues/100).
It does not change allocation policy, task sizing, protocols, or logging profiles.

## Comparison baselines

| Baseline | Build inputs | Runtime evidence |
| --- | --- | --- |
| A | ESP-IDF 5.4.4, EAR ESP32-S3/N16R8, production logging | Historical B1a mono UART evidence below is from a diagnostic image and is not a matched production run |
| B | ESP-IDF 6.1.1, same EAR profile, mandatory compatibility changes only | Build results belong in the [SDK assessment](firmware-esp-idf-6.1-migration-assessment.md). No integrated resource measurements yet |
| C | B plus one separately approved optimization at a time | Pending approval and a measured B baseline |

The B1a since-boot minimum free internal heap was 4,531 B on EAR-002 and
4,835 B on EAR-003. The smallest sampled largest internal blocks were 22,528 B
and 20,480 B, respectively. These samples and minima describe different times.
DMA-capable heap and its largest block were not measured. Maximum PCM
analysis wall time was about 111 ms and 262 ms respectively. These values
do not establish CPU use or capacity at higher microphone counts.
[EAR #101 B1a](https://github.com/hemskgren/dBmap/issues/101#issuecomment-7351368569)

The v5.4.4 reference ELF also identifies static internal data worth tracking.
Examples are the analysis context (22,776 B), capture unique-value scratch
(16,384 B), background entries (12,032 B), and OTA read buffer (4,096 B).
These are linked symbol sizes, independent of dynamic heap peaks. The OTA
read buffer and the HTTP client buffer have distinct lifetimes and owners.
The sizes alone do not authorize shrinking or sharing them.

## Candidates

| Area | Configured or source-observed behavior | Candidate and validation |
| --- | --- | --- |
| cJSON | The hello, health, and Observation builders can hold an object tree while allocating a serialized string. Parsing also creates a tree. Per-message heap peaks have not been measured. | Trace allocations separately for encode and decode while the transport is active. Evaluate a bounded reusable serialization buffer first, then a targeted streaming writer or token parser only if the tree is a significant peak. Verify escaping, numeric handling, schema, malformed input, maximum payloads and concurrent ownership. A fixed buffer can retain scarce RAM between messages. |
| MQTT | The reference client sets a 2,048 B buffer size, and the bundled client defaults its output buffer to the same size, with a default 6,144 B task stack. The stock outbox copies queued messages for retransmission. Actual concurrent queue occupancy and the retained allocation by capability are unknown. | Record outstanding QoS 1 bytes, item count, buffer lifetimes and stack high-water marks. Evaluate asymmetric buffer sizes or an approved outbox budget only after measuring. Validate reconnect, PUBACK tracking, fragmentation of large publishes and loss behavior. Preserve QoS semantics. |
| HTTPS/TLS | Desired Check creates and cleans up an HTTP client per poll. Reference Mbed TLS uses internal allocation with nominal 16,384 B input and 4,096 B output TLS content lengths. OTA supplies a 4,096 B HTTP buffer. These settings are not measured concurrent heap totals. | Measure allocations at client creation, handshake, body read, completed request and cleanup, including overlap with MQTT reconnect. Evaluate dynamic allocation or amortized connection reuse if supported. Reuse can lower handshake churn while raising the steady-state footprint. Verify certificate validation, idle timeout, retries, endpoint changes, and OTA rollback. |
| Wi-Fi | Reference Kconfig sets 10 static RX buffers, dynamic RX/TX maxima of 32 each, and Wi-Fi/lwIP PSRAM allocation disabled. The general allocator reserves 32,768 B of internal memory for internal-capability allocations. Buffer counts are not measured bytes. | Vary buffers only after tracing peak occupancy and packet loss. Evaluate supported PSRAM placement for eligible buffers. Keep DMA-capable and cache-disabled paths valid. Compare reconnect, sustained traffic, latency, throughput and capture under contention. |
| FreeRTOS stacks | Explicit sizes include Desired 12,288 B, network dispatch 8,192 B, Observation 8,192 B, capture 6,144 B and connectivity supervisor 4,096 B. Configured sizes are distinct from used depth. | Reuse the existing high-water reporting and collect all relevant tasks through rare fault and OTA paths. Any reduction must retain workload-specific headroom. Report CPU utilization and elapsed wall time separately. |
| Optional components | A configured component list is broader than the linked program. Removed or disabled features can save flash without freeing meaningful runtime heap. | Rank linked archives and initialization allocations. Consider only demonstrably unused features, with product, provisioning, security, and recovery regression checks. |
| PCM and data ownership | P5/P6 already share a two-bank PCM lease and bounded per-DIN scratch. Driver input DMA, assembly scratch, and retained PCM serve different lifetimes. | Keep current ownership and exact assembly. Look for measured overlap or reuse opportunities first in short-lived serialization/network buffers. Avoid spare copies, extra queues, or extending PCM leases. |

## Validation before selecting an optimization

- Match source, SDK inputs, profile, hardware and workload. Use the same
  instrumentation for A and B, then compare one approved C change at a time.
- Reuse the existing diagnostics for internal/PSRAM heap, largest blocks and
  stack watermarks. Existing reporting does not provide a complete DMA-capable
  heap ledger. A separately reviewed measurement should sample free, minimum
  free and largest allocatable blocks for internal, internal DMA-capable and
  PSRAM capabilities together. Track temporary allocation peaks separately
  from linked static allocations and distinguish fragmentation from total free.
- Attribute peaks across boot, steady capture, status serialization, QoS 1
  backlog/reconnect, HTTPS handshake and OTA. Include disconnection and
  recovery. Restrict allocator tracing to focused diagnostic runs and measure
  its own impact.
- Test each microphone count from 1 to 4. Report per-DIN servicing and queue
  pressure, processing deadlines, heap and stack, linked flash and OTA slot
  margin, CPU and wall time, and functional regression including AS-001/AS-002.
  Mono data does not qualify dual-DIN acquisition. Keep B2 separate.

Source references: [resource diagnostics](../firmware/platform/node_common/diag.c),
[MQTT client setup](../firmware/platform/node_common/hub_mqtt.c),
[Desired Check](../firmware/platform/node_common/hub_desired.c),
[OTA](../firmware/platform/node_common/hub_ota.c),
[health JSON](../firmware/platform/node_common/health.c), and
[Observation payload](../firmware/products/dbmap/ear/ear_observation/observation_payload.c).
