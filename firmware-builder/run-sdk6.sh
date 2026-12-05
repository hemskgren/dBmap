#!/usr/bin/env bash
set -e

unset IDF_PYTHON_ENV_PATH
export IDF_PATH=/opt/dbmap/sdk6/idf
export IDF_TOOLS_PATH=/opt/dbmap/sdk6
export IDF_COMPONENT_MANAGER=0
export FIRMWARE_CJSON_DIR=/opt/dbmap-components/json/cJSON
. "$IDF_PATH/export.sh" >/tmp/dbmap-sdk6-activate.log 2>&1 || {
    cat /tmp/dbmap-sdk6-activate.log >&2
    exit 1
}
exec "$@"
