# Offline EAR SDK comparison

This build-only pair uses the shared firmware source tree. ESP-IDF v6.1.1
is the primary EAR development track. ESP-IDF v5.4.4 remains the supported
compatibility and rollback baseline. Both comparison
images use the existing EAR production diagnostic overlay on ESP32-S3/N16R8.

## Prepare images

From the repository root, using Docker BuildKit:

```bash
docker build --target baseline -t dbmap-idf-comparison:5.4.4 firmware-builder
docker build --target candidate -t dbmap-idf-comparison:6.1.1 firmware-builder
```

The Dockerfile pins the official base images by digest and checksums the two
Espressif registry archives used by 6.1.1. MQTT 1.1.0 and cJSON 1.7.19~2 are
installed in the candidate image as local components with the existing
CMake names `mqtt` and `json`. Their manifests require only ESP-IDF, which
is already pinned by the base image. v5.4.4 uses its bundled components.
Network access is needed to prepare the images on a machine without cached
inputs. Export ready images with `docker save` and import them on a disconnected
machine with `docker load`.

## Firmware tab service image

The `service` stage combines both pinned SDK environments. It uses the same
dependency archives and keeps each build in a private job directory. Compose
supplies the map context. To build the optional image without starting services:

```bash
docker build --build-context firmware_map=docs/firmware-map --target service \
  -t dbmap-firmware-builder:local firmware-builder
```

The build-only comparison below preserves equivalent production inputs for A
and B. The Firmware tab applies the series policy, so its v6.1.1 release is
0.9.x even though the comparison B retained the shared source's 0.8.0 label.

## Build both offline

Use a committed revision containing the mandatory SDK compatibility changes.
The archive below excludes untracked local test files and device configuration.
Supply the public Hub CA only. A fresh output directory per version contains
the scratch source, generated configuration, build artifacts and linker map.

```bash
rev=$(git rev-parse HEAD)
run=$(mktemp -d)
mkdir "$run/source" "$run/a" "$run/b"
git archive "$rev" firmware firmware-builder/comparison docs/firmware-map | tar -x -C "$run/source"
printf '%s\n' "$rev" > "$run/source-revision.txt"

(
    set -e
    for pair in a:5.4.4 b:6.1.1; do
        out=${pair%:*}
        version=${pair#*:}
        docker run --rm --pull never --network none \
          --user "$(id -u):$(id -g)" -e HOME=/tmp \
          -v "$run/source:/source:ro" -v "$run/$out:/out" \
          -v "$PWD/shared/trust/ca.crt:/certs/ca.crt:ro" \
          "dbmap-idf-comparison:$version" bash /source/firmware-builder/comparison/build-ear.sh \
          > "$run/$out/build.log" 2>&1
    done
)
```

The runner disables Component Manager resolution. It does not read the
workstation environment file or run a firmware broker, flash, or target test.
The comparison covers EAR. Qualification of Output on v6.1.1 is separate.

[SDK results](../../docs/firmware-esp-idf-6.1-migration-assessment.md) ·
[Memory assessment and A/B/C definitions](../../docs/firmware-memory-assessment.md)

For the existing host-only EAR test gate, use the v5.4.4 SDK's bundled
cJSON source. To test the candidate's cJSON, point `FIRMWARE_CJSON_DIR`
at the directory containing `cJSON.c` and `cJSON.h` from the saved offline
candidate build:

```bash
FIRMWARE_CJSON_DIR="$run/b/source/firmware/esp-ear/components/json/cJSON" \
  bash firmware/scripts/run_firmware_fast_gate.sh --host-only
```

## EAR unicast comparison for #100

The normal EAR 0.9.x Firmware tab target now defaults to unicast-only.
This comparison runner explicitly enables mDNS in A/B to retain the
historical baselines. Only the comparison variant below turns it off.

The firmware map defines `ear-idf6-unicast` as a comparison variant for the
pinned EAR 0.9.x toolchain. Pass `-e DBMAP_BUILD_VARIANT=ear-idf6-unicast` to
the v6.1.1 comparison container and use a new output directory. When using an
already-built comparison image, append
`bash /source/firmware-builder/comparison/build-ear.sh` to use the current
runner from the source snapshot. Run once with the variant absent for the
matched comparison. Both runs use the Production logging overlay. The
variant is kept outside the production builder and firmware catalog.

The comparison excludes the ESP mDNS component and lwIP multicast DNS
queries. Normal builds retain the NVS-based runtime policy. The unicast
image requires endpoints reachable by unicast DNS or a certificate-valid
IP address. A stock `hub.local` configuration requires mDNS. Check
bootstrap and recovery provisioning using a unicast HTTPS endpoint, a
unicast broker endpoint returned by provisioning, and a certificate that
matches the configured names. Include DNS failure/recovery, boot with
existing NVS and re-provisioning. Only compare results on a separately
approved target. Keep this experiment distinct from TLS and PSRAM changes.

Matched v6.1.1 Production builds measured the following linked sizes in
bytes. The reference column is a repeat comparison. The retained A and B
artifacts are kept separately.

| Metric | mDNS included | Unicast only | Reduction |
| --- | ---: | ---: | ---: |
| App binary | 1,168,544 | 1,126,624 | 41,920 |
| Flash-mapped code and data | 1,053,482 | 1,011,622 | 41,860 |
| Static internal data and BSS | 149,899 | 147,723 | 2,176 |

The unicast linker map contains no `libmdns.a`, and the generated
configuration disables lwIP mDNS queries. Host checks covered IPv4
resolution, the `.local` resolver rejection, and HTTPS provisioning
and Desired URL construction. Full provisioning, MQTT recovery,
certificate verification, and capture timing require a target run.

Like the original A/B comparison, these compile-only images keep the
source version label. The mapped 0.9.x target governs SDK eligibility.
Production builder jobs assign the actual release version.
