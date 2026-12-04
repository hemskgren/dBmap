# ESP-IDF 6.1 migration assessment

Status: **local build comparison**. The production SDK pin and builder remain on ESP-IDF v5.4.4.

## Current pin

| Item | Value |
| --- | --- |
| Docker base | `espressif/idf:v5.4.4@sha256:9ce51d4ace496845678065dc86f8e55fb9c25fc9f01f45597042afa7ed546926` |
| Builder metadata | `idf_version: v5.4.4` for `ear-esp32-s3` and `output-esp32` |
| Host docs | Clone/export of `v5.4.4` |

## Parallel workstation SDKs

Use v5.4.4 at `$HOME/esp/esp-idf` with its existing tool directory
`$HOME/.espressif`. The separate comparison SDK is
[ESP-IDF v6.1.1](https://github.com/espressif/esp-idf/releases/tag/v6.1.1) at
`$HOME/esp/esp-idf-v6.1.1`, with tools, constraints, and Python environment
under `$HOME/.espressif-v6.1.1`.

To reproduce the separate installation on another workstation:

```bash
git clone --branch v6.1.1 --depth 1 --recurse-submodules --shallow-submodules \
  https://github.com/espressif/esp-idf.git "$HOME/esp/esp-idf-v6.1.1"
(
  export IDF_TOOLS_PATH="$HOME/.espressif-v6.1.1"
  cd "$HOME/esp/esp-idf-v6.1.1"
  ./install.sh esp32s3
)
```

Select either SDK in a terminal by sourcing its export script with the
corresponding tool directory. Clear the inherited IDF Python path before
activating either SDK. A direct switch from 6.1.1 without this step reused
the 6.1 Python environment and failed the 5.4.4 dependency check.

```bash
# Reference
unset IDF_PYTHON_ENV_PATH
export IDF_TOOLS_PATH="$HOME/.espressif"
. "$HOME/esp/esp-idf/export.sh"
idf.py --version

# 6.1 trial
unset IDF_PYTHON_ENV_PATH
export IDF_TOOLS_PATH="$HOME/.espressif-v6.1.1"
. "$HOME/esp/esp-idf-v6.1.1/export.sh"
idf.py --version
```

### Reproduce the EAR build comparison

From the repository root, prepare two clean source snapshots at the same
revision. Copy only the public Hub CA certificate, as the normal builder does.
The snapshots do not use the working tree's local `sdkconfig`, uncommitted
changes, or device provisioning values.

```bash
rev=c59ffa5f2097e54567f1a80550371cce7a3ead5e
run=$(mktemp -d)
for version in 54 61; do
    mkdir "$run/source$version"
    git archive "$rev" firmware | tar -x -C "$run/source$version"
    install -m 0644 shared/trust/ca.crt \
      "$run/source$version/firmware/esp-ear/main/root_ca.pem"
done
openssl x509 -in shared/trust/ca.crt -noout -fingerprint -sha256
```

Select the appropriate SDK, set `version=54` or `version=61` in the same shell
as `run`, then build using the existing EAR production logging overlay:

```bash
idf.py -C "$run/source$version/firmware/esp-ear" \
  -B "$run/build$version" -D "SDKCONFIG=$run/sdkconfig$version" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.log-production' \
  build size
```

After switching back using the reference activation above, repeat the build
with the original 5.4 source snapshot and fresh output paths:

```bash
idf.py -C "$run/source54/firmware/esp-ear" \
  -B "$run/build54-return" -D "SDKCONFIG=$run/sdkconfig54-return" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.log-production' \
  build size
```

Keep each SDK's CMake cache, generated
configuration, and managed component state separate. This comparison tests
the production build inputs on the host. Static linkage and OTA slot margin do
not establish #100 runtime limits or authorize B2 work.

### First workstation comparison

Tested on Ubuntu 26.04.1 LTS with CMake 4.2.3 and Ninja 1.13.2. Both SDKs used
Python 3.14.4 in separate virtual environments. The Xtensa compilers were
14.2.0 for v5.4.4 (commit `296b6eab9445fd720e71aecab961e2d3fbca9944`) and
15.2.0 for v6.1.1 (commit `051e4c4eb20346e043cdd47bc388fde75ff8af63`).
The reference target was EAR ESP32-S3/N16R8 with the production logging
overlay. The Output target was outside this comparison.

The v5.4.4 build linked. The v6.1.1 trial stopped at CMake configuration
because `node_common` requires the removed SDK component `mqtt`. The 6.1
component manager regenerated its copy of the lockfile from schema 2 to 3
in the scratch source tree. No managed component dependencies were added.

| v5.4.4 reference linked size | Bytes |
| --- | ---: |
| App binary | 1,146,400 |
| Flash-mapped code / data | 849,842 / 172,588 |
| Dedicated IRAM | 16,383 |
| Shared DIRAM total | 233,607 |
| Shared DIRAM instruction text | 85,219 |
| Shared DIRAM static data / BSS | 22,228 / 126,160 |
| OTA margin per 1,835,008-byte app slot | 688,608 |

Dedicated IRAM and shared DIRAM are separate size-report regions. The
dedicated figure does not describe the remaining capacity of the full
instruction linker region. The build figures describe linked allocations.
Runtime internal and DMA-capable heap, PSRAM, task stacks and deadlines
still require the measurements in [issue #100](https://github.com/hemskgren/dBmap/issues/100).

### Compatibility findings

- **Observed blocker:** replace the SDK-bundled MQTT dependency with
  `espressif/mqtt` in a separately approved migration. The existing
  `json` dependency also has no built-in provider on 6.1.1. Espressif routes
  it to `espressif/cjson`. Pin and lock both with a strategy that preserves
  the existing v5.4.4 and offline-builder behavior.
  [Espressif protocol migration guide](https://docs.espressif.com/projects/esp-idf/en/v6.1.1/esp32s3/migration-guides/release-6.x/6.0/protocols.html)
- **Verified from source:** EAR already uses the channel I2S API. The capture
  and shared TX code still name `i2s_port_t`, which was removed in 6.0.
  Migrate those declarations and review explicit driver and FreeRTOS
  includes during the port.
  [Espressif peripheral migration guide](https://docs.espressif.com/projects/esp-idf/en/v6.1.1/esp32s3/migration-guides/release-6.x/6.0/peripherals.html)
- **Unverified after configure:** vendored mDNS, TLS and MQTT behavior, OTA,
  and effective scheduler/PSRAM settings. IDF 6 changes the default placement
  of most FreeRTOS functions from IRAM to flash. Check that setting when
  making a resource or capture-timing comparison.
  [Espressif system migration guide](https://docs.espressif.com/projects/esp-idf/en/v6.1.1/esp32s3/migration-guides/release-6.x/6.0/system.html)

There is no v6.1.1 link map or app image from this trial. Size deltas and
v6.1.1 OTA margin are unavailable.

The fresh v5.4.4 build after switching back succeeded. Its generated
configuration and binary partition table matched byte-for-byte, and the
app size and every reported memory region matched the first build. The
two app binary hashes differ. This establishes a repeatable build and
resource baseline without claiming bit-for-bit reproducibility. Both
builds emitted the same two unused-variable warnings in
`ear_observation.c` under the production profile.

The workstation evidence archive is
`$HOME/esp/dbmap-idf-comparison-c59ffa5.tar.gz`. It includes the two reference
images and maps, configurations, build logs, and CA fingerprint.

## Offline container comparison

The follow-up builds both EAR images with `docker run --network none` from
the same product source and production profile. The [comparison images and
commands](../firmware-builder/comparison/README.md) pin their SDK bases and
package the checksummed MQTT 1.1.0 and cJSON 1.7.19~2 releases in the candidate
image. This retains the existing shared component names and the v5.4.4
bundled path. This comparison preceded the optional Firmware tab integration. See the [firmware map](firmware-map/README.md) for target selection and release policy.

Mandatory code changes use the common integer I2S port identifier and
select PSA SHA-256 for IDF 6's Mbed TLS 4, while preserving the original IDF 5
SHA-256 path. PSA failures abort OTA before boot selection. The firmware host
gate can use the candidate's pinned cJSON source. Both container builds
linked, and both host gates passed all 54 suites. All configuration
measurements below refer to the EAR production build.

| Linked result | A — v5.4.4 | B — v6.1.1 |
| --- | ---: | ---: |
| App image | 1,146,368 B | 1,168,496 B |
| Flash-mapped code | 849,842 B | 867,494 B |
| Flash-mapped data | 172,556 B | 185,948 B |
| Dedicated IRAM | 16,383 B | 16,384 B |
| Shared DIRAM total | 233,607 B | 225,998 B |
| Shared DIRAM instruction text | 85,219 B | 76,099 B |
| Shared DIRAM static data + BSS | 148,388 B | 149,899 B |
| OTA margin per 1,835,008-byte slot | 688,640 B | 666,512 B |

The partition tables were byte-identical. Candidate B grew by 22,128 app
bytes and linked 7,609 fewer shared DIRAM bytes. Static data and BSS grew
by 1,511 B as instruction use in shared DIRAM fell. These are build deltas
across the SDK, compiler, and required components. They do not measure free
internal or DMA-capable heap at runtime. Both builds retained the two existing
unused-variable warnings in the production Observation build.

OTA, network recovery and capture behavior have not been tested on target.
Baseline C remains pending separate optimization approval. See the
[#100 memory assessment](firmware-memory-assessment.md) for the runtime
comparison plan.

## Migration impact (expected)

| Area | Likely impact |
| --- | --- |
| I2S (`esp_driver_i2s` STD channel API) | Moderate — verify channel init/enable and clock config vs 6.1 docs |
| Wi-Fi / netif / event loop | Low–moderate — review deprecations in `esp_wifi` / `esp_netif` |
| MQTT (`esp-mqtt`) | Low if component API stable; re-run connect/reconnect tests |
| OTA / `app_update` / rollback | Moderate — confirm partition + `esp_ota_*` / app desc behaviour |
| mbedTLS / HTTPS Desired client | Moderate — cert bundle and TLS defaults often change across majors |
| Vendored `esp-ear/components/mdns` | Moderate — esp-protocols notes IDF v6 test layout; may need component bump |
| FreeRTOS / newlib | Low for current usage patterns |
| PSRAM / SPIRAM (S3 OCT) | Verify sdkconfig defaults still apply under 6.1 |

## Expected source-code changes

- Rebuild and fix compile breaks in `platform/mic`, `platform/node_common`, product Ear modules.
- Refresh vendored mdns or migrate to managed component compatible with 6.1.
- Re-validate sdkconfig.defaults (flash size, SPIRAM, MQTT, cert bundle).
- Update builder Dockerfile digest + `idf_version` checks **after** approval (keep 5.4.4 available).

## Docker / storage

- New image `espressif/idf:v6.1.x` is large (multi-GB with tools). Plan disk headroom beside the retained 5.4.4 image.
- Prefer a **separate** Compose service or profile (e.g. `firmware-build-idf61`) rather than replacing 5.4.4 until soak completes.

## Risks / benefits / rollback

| | |
| --- | --- |
| Benefits | Longer support window; newer driver fixes; alignment with Espressif current stable |
| Risks | Silent timing/I2S regressions; TLS/OTA edge cases; mdns breakage; dual-image CI cost |
| Rollback | Keep building/flashing 5.4.4 artifacts; leave Desired on known-good 0.8.x built with 5.4.4; remove 6.1 profile if needed |

## Recommendation

Complete EAR-004/005 hardware verification of Step 1 on **5.4.4**, then spike a 6.1.x patch release in an isolated builder profile before any catalog promotion.
