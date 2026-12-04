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

cd "$project"
export IDF_COMPONENT_MANAGER=0
idf.py --version
idf.py -B "$output/build" -D "SDKCONFIG=$output/sdkconfig" \
    -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.log-production' build size
