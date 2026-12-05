# EAR #101 B2 diagnostic readiness

The reference is EAR-004 0.9.3, ESP-IDF 6.1.1 at
`051e4c4eb20346e043cdd47bc388fde75ff8af63`, and the repository baseline
`cd00bbbde7b5c7711e438ae19799d1ef31d0dff8`. The historical B1 mono/stereo
residual measures capture-attempt cadence. B2 compares physical frame
identity at the wire, driver return, retained PCM, and Audio Engine intake.
See [#101](https://github.com/hemskgren/dBmap/issues/101) and the
[P6 accounting contract](../ear-usb-console.md#p6-frame-bounded-pcm-acceptance).

## Build and logs

Use the existing PCM verification profile for the short comparison. Full
diagnostics also enables the capture ledger and retains its existing AE
signature and Observation decision logs. Both profiles default to physical
microphone operation. Enable `CONFIG_SP_MIC_I2S_TEST_SEQUENCE=y` explicitly
in a fresh, isolated bench configuration, with PCM retention enabled. For
example, after setting target and applying the normal profile defaults in
the pinned offline build directory, use `idf.py menuconfig` to enable
**Verify deterministic I2S DATA (bench receiver only)**, then build and
save the effective sdkconfig. Keep this option out of the fleet artifact
catalog. The option makes no inference from a microphone waveform. Keep
the normal profile with the flag disabled for EAR-002/EAR-003.

Collect unfiltered UART from startup. Retain the boot identity, image SHA,
SDK revision, effective profile, actual microphone count and pins, and the
wire capture time interval. All software counters are cumulative within a
boot. No telemetry schema is changed.

| Record | Interpretation |
| --- | --- |
| `capture_diag driver` | Per DIN driver-reported bytes, whole frames after known partial-frame prefix alignment (including complete frames later rejected by capture), read calls and wall duration, maximum read-start interval, RX queue eviction callbacks. The 32-bit eviction counter saturates. Existing DIN logs still report read errors, timeouts, partials, fragments and discards. |
| `capture_diag attempt_timing` | Wall time between attempt starts and measured elapsed time from immediately before the delay call to the next loop start. Includes tick quantization and scheduling. A maximum read-start interval can also include peer servicing, capture work, logging and delay. These are elapsed times. |
| `capture_diag occupancy` | An ESP-IDF 6.1.1 RX buffer occupancy sample at attempt entry. The reported peak is a maximum of samples. An unavailable observation has no percentage. |
| `i2s_test driver`, `i2s_test pcm` | Per-channel counts and first error context. Driver checks the returned scratch. PCM checks each stored sample in the existing bank, including samples carried from an earlier read. Ordinals in these logs are per-stage checked sample offsets, starting at zero. |
| `i2s_test pcm_span`, `i2s_test ae_span` | Endpoints and counts by channel and window sequence every fifth window. Match within a boot and use existing producer, AE take, pending replacement and ownership diagnostics for intervening jobs. The AE endpoints are read from the projected job under its existing lease. |

Error codes 1–6 are format, channel, forward gap, recent duplicate, reorder
and same-position alignment. Expected and observed payloads accompany the
first error at each stage and channel. Expected index is unavailable
(`4294967295`) before a valid starting word. A short forward gap is counted
when observed. A subsequent late arrival is recorded separately. Duplicate
classification uses a 64-index history and modular ordering assumes a
separation below half the sequence range. Repeats outside the history
appear as reorder. Wire evidence can resolve the actual history. Driver
stereo alignment compares the two slots in each complete frame. PCM
alignment compares each existing bank position with the corresponding
channel 0 position, including across DINs.

## Effective I2S and DMA configuration audit

The Local Hub `GET /api/v1/nodes/{node_id}` was read once for EAR-001
through EAR-004 on 5 December 2026. Reported states last seen between
20:28:00 and 20:28:29 UTC showed all four online on `esp32-s3-n16r8`.
EAR-001/002/003 on 0.8.0 reported one live and available INMP441 each
and EAR-004 on 0.9.3 reported two. All reported 16,000 Hz, six
240-frame descriptors and 4,096 bytes of application scratch. The saved
EAR-004 0.9.3 boot log confirms GPIO4/5/6 for BCLK/WS/DIN0, one active DIN,
and a 2,048-byte read. Historical mono UART confirms 1,024-byte reads.
The Hub fields report configured and running software state. The saved
B1b and oscilloscope checks supply physical WS evidence for mono/stereo
and an approximately 1.02 MHz SCK check for the reference. Physical
slot timing, straps and continuity still need wire verification.

The table describes the implemented live mapping and distinguishes the
observed configurations from later bench work. GPIO values are the board
defaults. DIN1 is inactive for one and two microphones.

| Live mics | DIN0 / I2S0 RX master, GPIO6 | DIN1 / I2S1 RX slave, GPIO7 | DMA payload ring total | Coverage |
| --- | --- | --- | ---: | --- |
| 1 | Mono LEFT, mic 0, 4 B/frame | Inactive | 5,760 B | Operational EAR-001/002/003, B1 mono cadence and WS on EAR-002. Planned B2 mono deterministic. |
| 2 | Stereo BOTH, mic 0 left, mic 1 right, 8 B/frame | Inactive | 11,520 B | Operational EAR-004 0.9.3, stereo P6 history and B1b clock check. Planned B2 stereo on a separate receiver. |
| 3 | Stereo BOTH, mics 0/1, 8 B/frame | Mono LEFT, mic 2, 4 B/frame | 17,280 B | Implemented and covered by host mapping/assembly and multi-mic tests. Planned physical DIN1, servicing and phase verification. |
| 4 | Stereo BOTH, mics 0/1, 8 B/frame | Stereo BOTH, mics 2/3, 8 B/frame | 23,040 B | Implemented and covered by host mapping/assembly and multi-mic tests. Planned physical verification on both DIN1 slots. |

For every row, I2S0 drives BCLK and WS on GPIO4 and GPIO5. I2S1 receives
the same two clocks where enabled. The SP default is MCLK GPIO `-1` (no
external MCLK output). The 6.1.1 driver sets two physical slots even
when mono stores only LEFT. At 16,000 Hz, `data_bit_width=32` and
`slot_bit_width=32`, so the wire always carries 64 BCLK cycles per WS
period and nominal BCLK is 1,024,000 Hz. Mono uses
`I2S_SLOT_MODE_MONO`/`I2S_STD_SLOT_LEFT`. Stereo uses
`I2S_SLOT_MODE_STEREO`/`I2S_STD_SLOT_BOTH`. The Philips format has a
one-BCLK shift, a 32-BCLK-wide WS half-period and MSB-first data. SP sets
the slot width and mask explicitly and uses the SDK Philips defaults for
WS polarity, alignment, endianness and bit order. SP passes the sample
rate from effective configuration, falling back to its 16 kHz Kconfig
default. The SDK supplies clock source, MCLK multiple 256 and the
6.1.1 slave BCLK division setting of 8. Physical BCLK frequency requires
independent measurement.

The INMP441 is an I2S slave with native signed 24-bit two's-complement
data, MSB first. Its [TDK datasheet, pp. 11–12](https://product.tdk.com/system/files/dam/doc/product/sw_piezo/mic/mems-mic/data_sheet/inmp441.pdf#page=11)
requires 64 SCK cycles per WS period, specifies L/R low for left
(WS low) and high for right (WS high), and specifies high impedance
outside the 24 data bits. The nominal 1.024 MHz SCK and 16 kHz WS are
within the datasheet Table 3 limits of 0.5–3.2 MHz and 7.8–50 kHz.
Two microphones on one DIN must have opposite
L/R straps. The datasheet shows a 100 kΩ DATA pull-down for the
high-impedance intervals. The receiver discards the low eight bits of
each raw word, whose physical values can depend on that line termination.
The bench TX sends zeros there by protocol. The driver supplies
little-endian 32-bit words. `sp_inmp441_extract_sample()` casts a word to
signed int32 and uses the target's arithmetic right shift by eight to
sign-extend the value in bits 31…8. Retained PCM is planar signed
int32 in the native 24-bit amplitude range, with no resampling or scaling
in this conversion. The microphone supplies the actual 24-bit pattern.
The subtraction of software byte ordinals alone cannot confirm physical
alignment or I2S phase.

The DMA descriptor count, descriptor frame count, DMA destination and
interrupt priority selection are inherited from
`I2S_CHANNEL_DEFAULT_CONFIG`. In pinned 6.1.1 the first two are six
and 240, with automatic interrupt priority selection (0). See the
[pinned channel defaults](https://github.com/espressif/esp-idf/blob/051e4c4eb20346e043cdd47bc388fde75ff8af63/components/esp_driver_i2s/include/driver/i2s_common.h#L22)
and [STD slot setup](https://github.com/espressif/esp-idf/blob/051e4c4eb20346e043cdd47bc388fde75ff8af63/components/esp_driver_i2s/i2s_std.c#L144). The driver
computes DMA payload bytes using active receive slots times four bytes
times 240 frames. Each enabled DIN produces a nominal EOF every 15 ms
(66.67/s per DIN, 133.33/s combined for two DINs). This is arithmetic from
configured frame count and rate. IRQ dispatch and servicing cadence
remain target measurements. The payload totals above exclude
descriptors, queue and synchronization objects, alignment and allocation
overhead. The ESP32-S3 descriptor layout adds six 12-byte descriptors
per DIN, or 72 bytes of DMA-capable storage before allocator overhead.

Each DIN has a five-pointer receive-completion queue and the driver's
current-buffer pointer/byte offset. The ring contains six DMA buffers.
The queue spans up to 75 ms and the current DMA buffer contributes up
to another 15 ms of unread payload in the driver's occupancy estimate.
These are references into the same ring. The total nominal buffering is
90 ms per DIN, with practical service headroom reduced by current
offset and the pressure policy described below. The per-read request is
256 complete frames (16 ms at 16 kHz), 1,024 bytes for mono or 2,048
for stereo. This request can span DMA descriptors. SP passes a 50 ms timeout with one DIN and 20 ms
per read with two. The driver converts that value to ticks for its
internal waits. The measured wall time can exceed one such wait across
a multi-buffer read.

ESP-IDF allocates the DMA payload and descriptors in DMA-capable internal
RAM. Driver bookkeeping uses SDK allocation policy, with internal
allocations required for cache-safe operation. The reference has
`CONFIG_I2S_ISR_IRAM_SAFE` disabled. Application read scratch is 4,096
bytes total of static internal RAM. With PCM retention there are two
16,000-frame banks per live channel in PSRAM, 128,000/256,000/384,000/
512,000 bytes for one through four microphones. No extra PCM buffer was
added for B2. DMA descriptor time and queue capacity are independent of
the PCM window length.

On 6.1.1 the first periodic capture summary adds one
`capture_diag driver_config` line per DIN using the already initialized
driver's channel information. It reports controller, role, data/slot
widths, mode, mask, Philips shift, nominal BCLK, allocated DMA payload
and the exact timeout passed to the read path. The existing startup line
still reports pins, rate, descriptor values and request sizes. The new
line uses the driver's allocated payload total instead of recomputing it.

### Driver and 20 ms pause

The delay dates to `722483a` (initial ESP32-S3 Ear support). The source
comment explains its purpose as yielding for MQTT, OTA and health. It is
unconditional at the end of each capture task iteration, including early
returns from the capture function. RX remains enabled and DMA continues
receiving while the task is delayed. At the configured 100 Hz RTOS tick,
20 ms requests two ticks. The actual elapsed interval and wake-up latency
must be collected on the target using the new elapsed diagnostics. With no
scheduler tracing, the measurement combines tick phase and any post-wake
scheduling latency.

ESP-IDF 6.1.1 defaults provide six 240-frame descriptors per RX DIN. At
16 kHz a descriptor represents 15 ms and the ring represents 1,440 frames
or 90 ms. Slot words are 32 bits.

| Per DIN at 16 kHz | Frames | Mono bytes | Stereo bytes | Nominal time |
| --- | ---: | ---: | ---: | ---: |
| Descriptor | 240 | 960 | 1,920 | 15 ms |
| Ring (6 descriptors) | 1,440 | 5,760 | 11,520 | 90 ms |
| Completion queue (5 descriptor pointers) | 1,200 | 4,800 | 9,600 | 75 ms |
| Driver pressure threshold (4 queued completions) | 960 | 3,840 | 7,680 | 60 ms |

Queue figures express the span of the referenced buffers. A 20 ms service
pause crosses one or two completions depending on phase. Its relevance
depends on occupancy and other service delays at the boundary. The timings
and ring capacity alone cannot establish tail abandonment or eviction.

The capture profile registers `on_recv_q_ovf` before enabling RX. The stock
driver calls it when the completion queue is full and the ISR removes an
older queue entry. The callback only increments a per-DIN saturating
counter, protected by an ISR-compatible critical section. Its event data
describes the newly completed DMA buffer. The callback cannot identify the
evicted buffer's frame IDs.

The information-only `i2s_channel_tune_rate(rx, NULL, &info)` API
returns `water_mark` in 6.1.1 without requesting a clock change. It combines
queued descriptor bytes with unread current-buffer bytes and is sampled
once per attempt. It has no exact queue high-water guarantee and its
occupancy estimate can include a full current-buffer allowance before the
first read. The driver can reject the query, for example on external-MCLK
channels. Such attempts are counted as unavailable.

In the 6.1.1 `components/esp_driver_i2s/i2s_common.c`,
`i2s_channel_read()` (near line 1681) selects a new descriptor at one or
fewer free queue entries even when the current descriptor has unread
bytes. No public API exposes that decision or the bytes bypassed.
If wire-to-driver divergence remains ambiguous, propose a separate
approval for a diagnostic-only container SDK overlay:

1. In the RX read function, preserve the current pointer and byte offset
   before the pressure branch. On successful dequeue under pressure with
   a non-null current pointer and an incomplete offset, increment a
   per-handle tail count and add `buf_size - old_offset`. Do this before
   resetting the offset. Keep queue eviction separate.
2. Expose a snapshot via a read-only accessor serialized with the same
   driver read lock, with an explicit unsupported result when the hook
   is absent. Optionally add a first-event timestamp, old offset and
   sampled queue depth. Use fixed counters and a bounded snapshot.
3. Build from the existing pinned image digest with a reviewed patch
   checked against the exact SDK revision. Keep both image identities,
   patch checksum, configuration and a clean comparison build in the
   evidence. The expected overhead is a branch on descriptor acquisition,
   one fixed counter block per handle and a few operations on events.
   Measure it before relying on timing comparisons.

Production retains its existing behavior. An eviction-only Production
counter would have no per-read cost and a short synchronized increment
on overflow, but fleet exposure should wait for measured ISR cost and
evidence that it is useful as a health signal. Existing profile defaults
leave FreeRTOS runtime stats disabled. A separate bench build can evaluate
the ESP Timer runtime stats clock and bounded task snapshots for CPU
utilization. The 32-bit microsecond clock wraps in about 71.6 minutes.
Account for per-switch instrumentation and task snapshot cost. Current
measurements describe wall time. CPU utilization requires task runtime data.

## Spare TX plan and receiver wiring

Device roles pending physical confirmation and approval:

- **EAR-001** receives deterministic data with physical microphones
  disconnected. Confirm its actual module, GPIO assignments, clock/master
  role and configured microphone count. Establish mono mode first.
- **EAR-002/EAR-003** retain physical microphones for short diagnostic
  regression. Use the same profile with deterministic checking disabled.
- **EAR-004** remains the existing stereo 0.9.3 reference. Preserve its
  wiring and image.
- **Spare ESP32-S3** temporarily runs a standalone 6.1.1 I2S STD TX slave.
  Keep generator firmware separate from the EAR image and restore its EAR
  role after bench work if required. The WS counter from [PR #129](https://github.com/hemskgren/dBmap/pull/129)
  can cross-check WS, independently of DATA decoding.

This proposed pin assignment uses the [documented EAR defaults](../device-wiring-and-pinout.md).
Confirm free 3.3 V GPIOs and actual routing on both boards before wiring.

| EAR-001 | Direction | Spare ESP32-S3 | Analyzer at receiver |
| --- | --- | --- | --- |
| GND | Common | GND | GND |
| BCLK GPIO4 | EAR output | BCLK input GPIO4 | CH0 |
| WS GPIO5 | EAR output | WS input GPIO5 | CH1 |
| DIN0 GPIO6 | EAR input | DATA output GPIO6 | CH2 |
| DIN1 GPIO7, later 3/4-channel fixture only | EAR input | Independent clock-synchronous DATA output, proposed GPIO7 | CH3 |

Connect no power rails between separately powered boards. Disconnect the
microphone DATA drivers before attaching the spare's DATA output. Leave
MCLK disconnected for the proposed STD slave setup and verify actual
configurations. Use the same EAR BCLK and WS for any later second DATA
source. Qualify whether the spare can drive two independent synchronized
DIN streams before using such a fixture. A DIN0 mono/stereo success covers
only that DIN.

Configure Philips I2S, MSB first, one BCLK delay after WS transition,
32-bit slots, WS low for left and high for right, 64 clocks per WS period.
Nominal WS is 16 kHz and BCLK is 1.024 MHz. Transmit both slots even with a
mono-left receiver. Per slot transmit this word:

`(0x400000 | (channel << 20) | (frame_index & 0xfffff)) << 8`

Channels 0/1 are DIN0 left/right and channels 2/3 are DIN1 left/right.
Both slots have the same frame index, incremented once per WS period.
The two high payload bits are 01 and the low byte of the wire word is zero.
Keep the sequence continuous across TX writes and rollover. Preload
sequential complete frames before enabling TX and account for partial TX
writes by bytes actually accepted. Use a fixed periodic producer and
report submitted frames and failures in aggregate. Accepted TX writes
establish software delivery to the driver. Inspect DATA independently to
exclude underruns, repeated buffers and slot/word misalignment.

Use a 3-channel or better logic analyzer with simultaneous digital sampling.
Aim for at least 10 MS/s at this clock and verify sample edges and decoding
against captured waveforms. Determine the sustained buffer or streaming
capacity before selecting a run length. A single-channel oscilloscope can
spot-check clock and signal integrity but cannot decode the whole bus
independently. Record the exact analyzer-covered interval and use that
interval for physical continuity findings.

## Proposed short test sequence

1. **Offline** validate the decoder against synthetic known missing,
   duplicate, reordered, channel-swapped and rolled-over sequences. Confirm
   the fixture can isolate DATA and the receiver is a matching S3 target.
2. **Wire qualification, seconds.** In an approved bench session, verify
   clocks, slots and consecutive wire IDs. A start close to rollover can
   exercise wrap without a minute-long trace. Discard startup transients
   from the accepted interval and record where steady transmission begins.
3. **Capture localization, 5–15 s to start.** Collect concurrent wire
   trace and UART over several 1 s assembly windows, including an
   inter-attempt pause and a sampled PCM/AE span. Match IDs modulo wrap,
   then reconcile bytes, carry, frame totals, DMA evictions and timing.
   Repeat with stereo after mono, keeping the clock role and receiver
   implementation fixed.
4. **Normal load, up to a few minutes if needed.** Run AE with the same
   source and normal intended bench load on an isolated bench endpoint.
   Compare PCM endpoint/span evidence against AE intake and the existing
   ownership, replacement and generation counters. Use physical microphones
   separately to check the logging/profile behavior and timing under
   representative audio. No long soak is needed to localize a reproduced
   first divergence. A clean interval only qualifies the interval checked.

Interpret the first divergence in the shared interval:

| Earliest affected boundary | Next comparison |
| --- | --- |
| Wire | Inspect TX refill, bit and slot alignment, and electrical integrity before attributing the result to EAR RX. |
| Driver return, with a continuous wire interval | Compare eviction increments and sampled occupancy against timing. If those leave two plausible loss paths, review the SDK overlay proposal. |
| Stored PCM, with continuous driver words | Reconcile buffer fragments, carry, peer alignment and publication for that window. |
| AE intake, with a matching stored PCM span | Inspect pending replacements, omissions and ownership/generation diagnostics. |
| No sequence divergence, with an attempt cadence residual | Reconcile simultaneous wire edges, driver and PCM totals, carry, window accounting and elapsed time. |

The checker latches one first error per stage and channel per boot. For a
steady-state first-error trial, arm a preloaded TX slave before the EAR starts
clocking. If startup consumes that latch, retain the startup evidence and
use a fresh boot for another first-error trial. Aggregate deltas still describe
the later interval.

## Resource assessment

Matched early 6.1.1 PCM verification builds, before adding the one-time
configuration log, linked 344 bytes of capture timing/pressure state and
lock, plus 776 bytes when deterministic checking was enabled. App images
were 1,147,552 bytes with physical microphones and 1,149,488 bytes with
deterministic checking enabled. The compiled `measure_window` stack frame
grew from 1,632 to 1,664 bytes across that pair, with a 32-byte checker
frame. These are compiler and linker figures. They exclude nested library
calls, interrupt stack use and measured task stack high-water marks.
The existing 6,144-byte capture task stack allocation is unchanged.

New transport work is two timer reads and fixed accounting per driver read,
one occupancy snapshot per active DIN per attempt where supported, and
a short ISR counter update on an eviction. At 16 kHz, the test checker
processes about 32,000 slot observations per second per channel across the
two checkpoints, plus alignment comparisons on the other channels.
No diagnostic PSRAM, PCM copies, capture-path allocation, new tasks or new
queues are added. Measure the effect on read intervals, elapsed delay,
queue events and stack headroom on target, with deterministic mode enabled
and disabled. There is no measured target CPU or timing overhead yet.

## Offline validation

The pinned 6.1.1 release builder completed both final configurations
below for `ear-esp32-s3-idf6` / `esp32-s3-n16r8` with application version
0.9.3. Each gate reported 81 passing checks and zero profile mismatches.
A fresh Production configuration leaves deterministic checking and
capture diagnostics disabled. A fresh Full diagnostics configuration
enables capture diagnostics and leaves deterministic checking disabled.
Both retain unicast defaults and leave FreeRTOS runtime statistics off.
Repository-wide Ruff, the standalone checker test, shell syntax and Git
whitespace checks passed.

| Offline app image | Bytes | SHA-256 |
| --- | ---: | --- |
| PCM verification, deterministic DATA enabled | 1,150,448 | `3d58ff267dee4f6d1c6193a7522f0520219e21f073b7405d4142e4d6b2205b1d` |
| Full diagnostics, physical microphones | 1,153,376 | `4aedcd0ba2940bd74bf9901bcc1e71cea13bfd9f8987c5354b5cde3a5ef50ea4` |

These offline artifacts are for approved bench use. They have not been
published to the firmware catalog. Hardware compatibility, physical
continuity and target overhead require the short bench checks above.
