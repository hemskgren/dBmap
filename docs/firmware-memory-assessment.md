# Sensor Platform firmware memory assessment

This records candidates under [issue #100](https://github.com/hemskgren/dBmap/issues/100).
It does not change allocation policy, task sizing, protocols, or logging profiles.

## Comparison baselines

| Baseline | Build inputs | Runtime evidence |
| --- | --- | --- |
| A | ESP-IDF 5.4.4, EAR ESP32-S3/N16R8, production logging | Historical B1a mono UART evidence below is from a diagnostic image and is not a matched production run |
| B | ESP-IDF 6.1.1, same EAR profile, mandatory compatibility changes only | Build results belong in the [SDK assessment](firmware-esp-idf-6.1-migration-assessment.md). No integrated resource measurements yet |
| C | B plus one separately approved optimization at a time | Pending approval and a measured B baseline |

The historical mono runs and matched stereo runtime evidence are recorded in
[#101](https://github.com/hemskgren/dBmap/issues/101) and
[#100](https://github.com/hemskgren/dBmap/issues/100). Compare since-boot
minima separately from sampled largest free blocks. Wall time alone
cannot establish CPU use or capacity at higher microphone counts.

The v5.4.4 reference ELF also identifies static internal data worth tracking.
Examples are the analysis context (22,776 B), capture unique-value scratch
(16,384 B), background entries (12,032 B), and OTA read buffer (4,096 B).
These are linked symbol sizes, independent of dynamic heap peaks. The OTA
read buffer and the HTTP client buffer have distinct lifetimes and owners.
The sizes alone do not authorize shrinking or sharing them.

## Candidates

| Area | Configured or source-observed behavior | Candidate and validation |
| --- | --- | --- |
| Wi-Fi | Reference Kconfig sets 10 static RX buffers, dynamic RX/TX maxima of 32 each, and Wi-Fi/lwIP PSRAM allocation disabled. The general allocator reserves 32,768 B of internal memory for internal-capability allocations. Buffer counts are not measured bytes. | Vary buffers only after tracing peak occupancy and packet loss. Evaluate supported PSRAM placement for eligible buffers. Keep DMA-capable and cache-disabled paths valid. Compare reconnect, sustained traffic, latency, throughput and capture under contention. |
| FreeRTOS stacks | Explicit sizes include Desired 12,288 B, network dispatch 8,192 B, Observation 8,192 B, capture 6,144 B and connectivity supervisor 4,096 B. Configured sizes are distinct from used depth. | Reuse the existing high-water reporting and collect all relevant tasks through rare fault and OTA paths. Any reduction must retain workload-specific headroom. Report CPU utilization and elapsed wall time separately. |
| Optional components | A configured component list is broader than the linked program. Removed or disabled features can save flash without freeing meaningful runtime heap. | Rank linked archives and initialization allocations. Consider only demonstrably unused features, with product, provisioning, security, and recovery regression checks. |
| PCM and data ownership | P5/P6 already share a two-bank PCM lease and bounded per-DIN scratch. Driver input DMA, assembly scratch, and retained PCM serve different lifetimes. | Keep current ownership and exact assembly. Look for measured overlap or reuse opportunities first in short-lived serialization/network buffers. Avoid spare copies, extra queues, or extending PCM leases. |

## HTTPS, TLS, JSON and MQTT allocation lifecycle

The observations below come from the pinned SDK sources, the generated EAR
production configurations for A and B, and the platform call sites. Both
builds prefer internal memory for ordinary allocations up to 16,384 B and
reserve 32,768 B for internal-capability allocations. Ordinary malloc can
fall back to the other heap. The reserve and the threshold are allocator
settings. They do not measure free or reserved bytes at a particular instant.
Explicit capability allocations obey their requested capabilities.

| Allocation | Current placement and lifetime | Supported option, potential and validation |
| --- | --- | --- |
| HTTP request / response | Both SDKs allocate per-client RX and TX via ordinary malloc. Desired and provisioning use two 512 B buffers. OTA uses 4,096 B RX and 512 B TX. URL, header and transport objects allocate separately. The client owns these until cleanup. | Neither pinned client exposes a per-buffer capability option. Avoid a global threshold change for this use alone. A later C build could place large application-owned body storage explicitly using `heap_caps_malloc(MALLOC_CAP_SPIRAM \| MALLOC_CAP_8BIT)` if tracing justifies it. This would leave the HTTP client's own buffers in their existing allocator path. Check headers, partial reads, large replies and error cleanup. |
| Application body and copies | Desired uses a 768 B stack body and parses after client cleanup. Provisioning holds a serialized request through the write and uses a 1,024 B stack response. The POST setter borrows the request pointer. OTA streams into a separate 4,096 B static internal read buffer before hashing and writing. | The HTTP and application buffers overlap during transport. Size and ownership changes require call-path and error-path tests. Stack-to-heap relocation alone does not save the configured task stack. Keep OTA flash-write staging internal pending cache-off and timing qualification. Avoid copying or retaining request credentials beyond their existing lifetime. |
| TLS record buffers and handshake | Both generated configs select `MBEDTLS_INTERNAL_MEM_ALLOC`, 16,384 B incoming and 4,096 B outgoing content, hardware AES, and fixed TLS record buffers. mbedTLS allocates record storage plus framing, handshake, key and certificate objects. ESP-TLS wrapper allocations can use ordinary malloc independently. | Test native `CONFIG_MBEDTLS_EXTERNAL_MEM_ALLOC` in C first. Both SDK ports request PSRAM explicitly without internal fallback. The record payload budgets total 20 KiB per connection, before overhead and eligible handshake allocations. This is placement potential per active connection, never measured savings. The switch also affects MQTT TLS. Measure PSRAM/cache contention, handshake time, crypto staging and allocation failures. Test `CONFIG_MBEDTLS_DYNAMIC_BUFFER` independently to study idle retention and allocation churn. |
| Trust anchors and peer chain | The Hub root is embedded as read-only data. HTTPS supplies that root to ESP-TLS, which parses it and the peer chain for verification. Allocator-managed parsed certificate objects are internal in A/B. The embedded PEM and the parsed objects have distinct lifetimes. | External mbedTLS allocation can move supported parsed objects. A shared ESP-TLS global CA store is another supported option, with a persistent baseline cost and explicit initialization/lifetime requirements. Only compare if repeated parsing is significant. Verify root and hostname checks, mismatch rejection, certificate rotation and chain coverage. Keep the trust policy and secure fallback behavior. |
| HTTP task stack and connection lifetime | The client calls run on the caller's stack. Desired uses an internal 12,288 B FreeRTOS stack and can enter OTA flash operations. Provisioning runs in its caller context. Each current poll destroys its HTTP handle. | Keep the Desired/OTA task internal. External task allocation via supported FreeRTOS caps APIs requires a documented cache-off-safe call chain. Measure stack watermarks through the worst handshake and error paths before changing size. Controlled connection reuse may reduce handshakes and churn while increasing retained TLS memory and overlap across idle periods. Verify timeouts, endpoint changes, identity, retry cleanup and rollback. |
| cJSON | Stock allocation uses the ordinary allocator. Trees, strings and print scratch typically prefer internal memory because allocations are small. Serialization can temporarily overlap the tree and the output, and transport may hold further copies. Parse allocations need their own attribution. | Prefer explicitly allocated PSRAM for a bounded output buffer with `cJSON_PrintPreallocated` if measured peaks justify it. Include the buffer's retained cost and the library's sizing margin. `cJSON_InitHooks` is process-wide and changes which allocator owns every cJSON tree and string. It needs process-wide concurrency and deallocation review. Verify escaped text, numeric values, maximum payloads and malformed input. No byte savings have been measured. |
| MQTT client RX/TX and outbox | RX and TX are configured at 2,048 B each and normally prefer internal memory in A/B. The stock outbox stores copies for pending QoS retransmission. Queue metadata and default payload storage use the ordinary/default heap. Occupancy during reconnect is unknown. | Both pinned MQTT versions offer `CONFIG_MQTT_OUTBOX_DATA_ON_EXTERNAL_MEMORY` under `CONFIG_MQTT_USE_CUSTOM_CONFIG`. It moves outbox data only. Candidate MQTT 1.1.0 also offers `CONFIG_MQTT_BUFFERS_ON_EXTERNAL_MEMORY`, with 4 KiB configured buffer payload potential per client. Evaluate separately, keeping payload limits, PUBACK ordering, retry/expiration and backpressure behavior. Account for transient serialization and copies independently. |
| MQTT task stack | The retained task stack defaults to 6,144 B in both pinned versions. Its high-water headroom is a separate measurement. | MQTT 1.1.0 offers a native external-stack option. Its task control block stays internal and callbacks must be audited for flash/NVS and other cache-off operations before use. Prefer outbox and buffer placement first. Measure task timing, reconnect and callbacks under concurrent audio capture. |

Source references include Espressif's [external RAM guide](https://docs.espressif.com/projects/esp-idf/en/v5.4.4/esp32s3/api-guides/external-ram.html),
[mbedTLS allocator](https://github.com/espressif/esp-idf/blob/v6.1.1/components/mbedtls/port/esp_mem.c),
[HTTP client implementation](https://github.com/espressif/esp-idf/blob/v6.1.1/components/esp_http_client/esp_http_client.c),
and the candidate's [pinned MQTT package](https://components.espressif.com/components/espressif/mqtt/versions/1.1.0).

## Remove, Relocate, Reuse

### Remove unused features at build time

NVS stores the network profile and Hub endpoints. On both SDKs the existing
policy can skip starting mDNS when the profile is explicitly external and the
configured MQTT and HTTPS endpoints do not use `.local`. Local, missing or
unknown profiles, a missing MQTT host (which defaults to `hub.local`), and
`.local` endpoints keep mDNS available. The resolver can still start mDNS on
demand and fall back to lwIP one-shot mDNS. Skipping initialization can avoid
the configured 4,096 B internal mDNS task stack and its runtime objects while
it stays off. NVS cannot remove linked code or static data.

| Candidate | Observed in the unchanged A/B builds | Prerequisite for an approved C comparison |
| --- | --- | --- |
| Exclude the mDNS component | The EAR builds link mDNS through shared `node_common`. In A/B, `libmdns.a` contributes respectively 36,299/36,396 B of flash-mapped code and data and 2,411/2,171 B of static internal RAM. These are archive contributions, with generated map files processed by each pinned SDK's `esp_idf_size --archives`. They are independent of whether the task starts and are not measured removal deltas. | Consider only for a product build whose provisioning, default hostnames, recovery and endpoint changes work through unicast DNS or an approved IP endpoint. Gate the shared sources/dependency and the separate `CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES` capability if full exclusion is intended. The standard EAR 0.9.x target requires explicit unicast endpoints. Legacy `hub.local` installations use the compatibility track or an explicit mDNS-enabled build. Validate both HTTPS and MQTT resolution, name changes, TLS verification against the intended hostname or IP SAN, reconnection and OTA fallback. |
| Remove unused TLS server code | Both builds have `CONFIG_ESP_HTTPS_SERVER_ENABLE` off while mbedTLS is configured for server and client. Both ELF files still contain `mbedtls_ssl_handshake_server_step`. PSK verification, client/server ESP-TLS tickets and TLS 1.3 are already disabled in these builds. Presence of an option is separate from linked size and runtime use. | Try native `CONFIG_MBEDTLS_TLS_CLIENT_ONLY` in isolation after confirming there are no supported embedded server or enterprise-authenticator paths. Measure section deltas. Check whether server-side cache and certificate-selection code disappear as a consequence before trying individual switches. Verify Hub and broker handshakes, clock handling, error paths and rollback. |
| Omit unused public CA bundle | The full public bundle is selected in both EAR configurations. The standard bundle data and attach routine are in the discarded section lists in both linker maps and the final ELF files lack the bundle symbols. The configured bundle therefore gives no demonstrated EAR app-flash or internal RAM saving. Hub HTTPS and MQTT use the embedded Hub root explicitly. Output's public HTTPS audio path does attach the public bundle. | Treat this as a possible EAR build simplification only after tracing any enterprise or other optional trust path. Preserve the Output bundle where needed. Keep the product's Hub CA, chain and hostname checks, and confirm old/new certificate overlap, update, and rollback during root or leaf rotation. |
| Gate optional TLS features individually | A/B enable ALPN and the ESP-TLS digital-signature peripheral adapter. The product Hub client call sites do not configure ALPN or that adapter. A/B configuration alone cannot establish flash, heap, or timing savings. | Check application and SDK users, including Wi-Fi enterprise paths and the intended server/broker configurations. Confirm linked symbol removal after each native change. Keep required TLS protocols, cipher suites and trust policy through certificate rotation and both Local and Regional paths. Confirm invalid, expired or untrusted certificates are still rejected. |

The full mDNS/TLS decisions are product capabilities governed through the
firmware map if approved. Keep these separate from LOG profile selection and
preserve both production comparison artifacts. Source references include the
[NVS network store](../firmware/platform/node_common/nvs_store.c),
[mDNS policy](../firmware/platform/node_common/net_mdns_policy.c),
[resolver](../firmware/platform/node_common/net_resolve.c),
[shared component dependencies](../firmware/platform/node_common/CMakeLists.txt),
[Output audio client](../firmware/output_components/output_audio/audio_player.c),
[ESP-TLS](https://docs.espressif.com/projects/esp-idf/en/v6.1.1/esp32s3/api-reference/protocols/esp_tls.html),
and [ESP x509 Certificate Bundle](https://docs.espressif.com/projects/esp-idf/en/v5.4.4/esp32s3/api-reference/protocols/esp_crt_bundle.html).

### Relocate eligible allocations

Keep internal DMA buffers, capture-time scratch and cache-off execution
requirements on their current memory paths. Start with one native
networking change in C, such as the MQTT outbox data option. Compare actual
internal heap and contiguous DMA headroom at the same peak, and check
whether PSRAM/cache contention lengthens DIN servicing gaps. Moving mbedTLS
allocations is a separate trial affecting both HTTPS and MQTT.

### Reuse existing capacity and results

Reuse the existing body/serialization buffers and ownership boundaries
where lifetimes permit. A reused HTTP connection or parsed CA store trades
less repeated setup for a longer retained footprint. Compare overlap with
MQTT reconnect, response parsing and OTA before selecting either. Preserve
P5/P6 PCM ownership and avoid new buffers, tasks or copies to support
networking experiments.

## Validation before selecting an optimization

- Match source, SDK inputs, profile, hardware and workload. Use the same
  instrumentation for A and B, then compare one approved C change at a time.
- Reuse the existing diagnostics for internal/PSRAM heap, largest blocks and
  stack watermarks. Existing reporting does not provide a complete DMA-capable
  heap ledger. A separately reviewed measurement should sample free, minimum
  free and largest allocatable blocks for internal, internal DMA-capable and
  PSRAM capabilities together. Track temporary allocation peaks separately
  from linked static allocations and distinguish fragmentation from total free.
  Sample `INTERNAL|8BIT`, `INTERNAL|DMA` and `SPIRAM|8BIT` using the capability
  allocator. Report each ledger separately because internal and DMA bytes can
  overlap. Record opening baselines, phase-local lows and largest free blocks,
  with boot-wide minima separately. Attribute instrumented phase peaks with
  short heap tracing or equivalent bounded diagnostics. Exclude credentials
  and payload contents from evidence.
- Use monotonic phase boundaries around client allocation, TCP/TLS handshake,
  headers, transfer, certificate/object cleanup, idle and reconnect. Include
  successful and rejected HTTPS, provisioning, OTA writes, MQTT reconnect with
  QoS 1 backlog and simultaneous active capture. Compare elapsed handshake and
  processing times, CPU, peak live allocations and their overlap. Use identical
  load for A/B and identify the overhead of tracing separately.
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
