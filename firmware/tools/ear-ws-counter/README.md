# EAR WS counter

The spare ESP32-S3 measures WS against its own crystal. The tool is a standalone
ESP-IDF v5.4.4 project for EAR #101. It has no product runtime, catalog, network
connection or dependency on EAR logging. Its output concerns clock rate.
Receiver continuity, driver loss paths and PCM ownership require other evidence.

## Build and identity

Build approval is separate from permission to flash, wire or measure. Verify the
exact spare board, flash capacity (the default here is 4 MB), console and input
pin before preparing a flash image. The default `-1` GPIO produces an unarmed
image that prints an error. GPIO 4 in the compile-verification build is an
unverified test value.

From the repository root, using the local pinned SDK checkout:

```bash
IDF_CHECKOUT=/path/to/esp-idf-v5.4.4
git -C "$IDF_CHECKOUT" rev-parse HEAD
. "$IDF_CHECKOUT/export.sh"
PROJECT="$PWD/firmware/tools/ear-ws-counter"
BUILD=/tmp/ear-ws-counter-qualified
idf.py -C "$PROJECT" -B "$BUILD" -D "SDKCONFIG=$BUILD/sdkconfig" menuconfig
idf.py -C "$PROJECT" -B "$BUILD" build
idf.py -C "$PROJECT" -B "$BUILD" size
sha256sum "$BUILD/sdkconfig" "$BUILD/ear-ws-counter.bin"
python -m esptool --chip esp32s3 image_info "$BUILD/ear-ws-counter.bin"
```

The expected SDK commit is `296b6eab9445fd720e71aecab961e2d3fbca9944`.
Select the verified GPIO under **EAR WS counter**. Archive the source revision
and any uncommitted source hash, generated configuration, image hash, app
descriptor and build size report. The USB metadata includes a per-boot tag, app
version, IDF version, embedded app ELF hash, GPIO, clock and counter settings.
Match it to the archived build.

Only after separate flash approval, confirm the spare's explicit USB path and
use the same build directory. This step may reset the **spare**.

```bash
idf.py -C "$PROJECT" -B "$BUILD" -p "$SPARE_PORT" flash
```

## Input and capture

Connect a verified 3.3 V WS test point to the spare's configured input and
connect ground to ground. Use short leads. Confirm the spare GPIO is exposed
and free of boot straps, flash, PSRAM, USB, and console functions. Keep BCLK, DIN,
and power rails unconnected. The EAR microphone and operational firmware stay
in place. Start UART logging before starting the spare so the boot metadata and
final record are present. Check the port is free. For an approved capture using
the spare UART console at 115200:

```bash
stty -F "$SPARE_PORT" 115200 raw -echo
timeout 65m cat "$SPARE_PORT" > ws-counter.log
```

Start the spare promptly after the capture is listening. Expect one `WS_META`
row, 3,661 `WS` rows, and `WS_END`. The process can time out normally after
collecting the end marker. Data columns after `WS` are sequence, timer ticks
before and after the count read, cumulative rising edges, cumulative high-limit
callbacks, and status. Default analysis covers rows 60–3660, about one hour.
Pressing reset starts another capture and causes a repeated metadata record
that the analyzer rejects.

The free-running counter uses the stock driver's overflow accumulator plus a
separate high-limit callback audit. Firmware requires the callback count to be
stable across the read and agree with the quotient of total edges and the
limit. It retries snapshots near either side of the wrap. This guards against
a hardware reset before ISR service and against sampling between the driver's
accumulator update and the audit callback. The host rejects ambiguous rows,
missing records, resets, suspect progression and invalid time brackets. These
checks are intended for a steady input in the **10–20 kHz** operating range.
They do not qualify the input or prove that arbitrary interrupt failures,
electrical glitches, or matching count errors are impossible.

## Qualification before an EAR measurement

1. Verify the exact spare board, input voltage, selected GPIO and independent
   XTAL source. Capture with the input held low by a known 3.3 V-compatible
   reference or ground. Expect zero edges and no valid rate at zero input.
2. Drive a gated, known **1,000,000 rising-edge** train near 16 kHz. Start
   from zero and let the tally settle after the train. Inspect the raw
   stationary tail for exactly 1,000,000 edges and 30 high-limit events.
   Repeat to exercise different wrap phases. The rate analyzer intentionally
   rejects the idle portions of this known-count test. A spare-generated
   finite train can screen the count path, subject to verifying its edge total.
3. Drive a continuous reference near 16 kHz throughout a capture and
   temperature conditions representative of the EAR run. Require a complete
   capture, clean selected rows, no count discontinuities, and agreement with
   the known reference count/rate within the uncertainty budget. If possible,
   cross-count the same drive on an independent frequency counter. Verify
   input thresholds, signal quality, and reference stability before relying on
   the result.
4. Qualify XTAL accuracy using the exact oscillator's documented tolerance over
   the conditions, or compare the spare against a calibrated generator,
   frequency counter or PPS reference. With a known continuous frequency
   `ref_hz`, the corrected timer frequency is
   `nominal_timer_hz * ref_hz / uncorrected_ws_hz` after count integrity is
   established. Include reference tolerance, bracket uncertainty and observed
   drift in the timebase uncertainty. Target a combined bound of 1,000 ppm or
   better for #101. A local loopback alone cannot establish absolute accuracy.
   Unless the specific board tolerance and known edge count are established,
   plan on a qualified pulse source or counter/time reference.

```bash
python3 firmware/tools/ear-ws-counter/analyze_ws.py ws-counter.log
python3 firmware/tools/ear-ws-counter/analyze_ws.py ws-counter.log \
  --timer-hz "$QUALIFIED_TIMER_HZ" --timebase-ppm "$TIMEBASE_BOUND_PPM"
python3 -m unittest discover -s firmware/tools/ear-ws-counter
```

The analyzer reports rate relative to the spare's nominal timer by default.
Qualified inputs yield absolute bounds including both timebase and endpoint
uncertainty. Suspect or explicitly excluded portions of a capture must be
documented. The tool does not share a hardware marker with the EAR or resolve
individual WS periods. Compare sustained rates over overlapping Hub intervals.
Keep capture attempts, PCM publications, analysis results and network delivery
separate. P5/P6 and the #100 resource report govern later EAR work.

## Optional standalone RMT screening image

Use a separate build directory and set `EAR_WS_SCREENING=1` for every
`idf.py` command for this image. The ordinary build leaves this variable
unset. The screening variant uses the same PCNT setup and adds stock RMT TX.
It emits screening records instead of the continuous WS-rate format.

```bash
SCREEN_BUILD=/tmp/ear-ws-screen-spare-verified
EAR_WS_SCREENING=1 idf.py -C "$PROJECT" -B "$SCREEN_BUILD" \
  -D "SDKCONFIG=$SCREEN_BUILD/sdkconfig" menuconfig
EAR_WS_SCREENING=1 idf.py -C "$PROJECT" -B "$SCREEN_BUILD" build
```

Set distinct board-verified input and output GPIOs under **EAR WS counter**.
After the owner confirms the spare and its flash target, use the same build
directory and environment for a spare-only flash. With owner approval, jumper
the spare's TX pin to its PCNT input, leave all EARs disconnected from the
spare, and capture the spare's console from startup.

The image drives TX low before starting PCNT and samples the held-low baseline
twice, checking the input level as well as the edge count. It then sends up to 25 bursts. Each burst uses 40 high/low symbols,
1,000 hardware loops, and a 2 MHz nominal RMT tick. The pinned driver uses
one hardware loop batch for 1,000 iterations (limit 1,023) and reports
completion after the final loop. The buffer fits within the 48-symbol RMT
block with room for EOF. Each burst is followed by 200 ms of settling before
reading the counter and wrap-event tally. For burst 1 expect 40,000 edges,
one wrap and remainder 7,233. After burst 25 expect 1,000,000 edges, 30 wraps
and remainder 16,990. Two final idle readings must remain at those values.

Preserve the console log, including `SCREEN_META`, `SCREEN_COLUMNS`, raw
`SCREEN` rows and `SCREEN_RESULT`. A passing log has two held-low rows,
25 completed burst rows and two final idle rows, all passing. An absent
final result is an incomplete run. The continuous-rate analyzer does not
accept this format. TX completion and PCNT counts screen counter integrity.
The shared oscillator and on-board loopback leave absolute timebase accuracy
unqualified.
