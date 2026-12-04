#!/usr/bin/env bash
set -euo pipefail

source_root=${DBMAP_BUILD_SOURCE:-/source}
output=${DBMAP_BUILD_OUTPUT:-/out}
ca=${DBMAP_BUILD_CA:-/certs/ca.crt}

test -f "$source_root/firmware/esp-ear/CMakeLists.txt"
openssl x509 -in "$ca" -noout -fingerprint -sha256
mkdir "$output/source"
cp -R "$source_root/firmware" "$output/source/firmware"
project="$output/source/firmware/esp-ear"
install -m 0644 "$ca" "$project/main/root_ca.pem"
if [[ -n ${DBMAP_COMPONENTS:-} ]]; then
    cp -R "$DBMAP_COMPONENTS/mqtt" "$DBMAP_COMPONENTS/json" "$project/components/"
fi

defaults="sdkconfig.defaults;sdkconfig.defaults.log-production"
cmake_args=()
if [[ -n ${DBMAP_BUILD_VARIANT:-} ]]; then
    # Match the experimental variant to the pinned toolchain in the map.
    python - "$source_root/docs/firmware-map/targets.json" "$DBMAP_BUILD_VARIANT" "$(idf.py --version | tail -n 1)" <<'PYMAP'
import json
import sys
with open(sys.argv[1]) as source:
    firmware_map = json.load(source)
variant = firmware_map["comparison_variants"][sys.argv[2]]
target = firmware_map["targets"][variant["target"]]
toolchain = firmware_map["firmware_series"][target["series"]]
version = firmware_map["toolchains"][toolchain]["version"]
if variant["mdns"] is not False or sys.argv[3] != f"ESP-IDF {version}":
    raise SystemExit("Unicast comparison requires its mapped ESP-IDF version.")
PYMAP
    defaults="$defaults;$output/unicast.defaults"
    printf '%s\n' '# CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES is not set' > "$output/unicast.defaults"
    cmake_args+=(-D DBMAP_MDNS=OFF)
fi

cd "$project"
export IDF_COMPONENT_MANAGER=0
idf.py --version
idf.py -B "$output/build" -D "SDKCONFIG=$output/sdkconfig" \
    -D "SDKCONFIG_DEFAULTS=$defaults" "${cmake_args[@]}" build size
