#!/bin/sh
set -eu

package_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$1"
python3 "$package_dir/stamp.py" \
  "$package_dir/src/map.js" \
  "$1/map.js" \
  "$package_dir/vendor/leaflet"
rm -rf "$1/leaflet"
cp -a "$package_dir/vendor/leaflet" "$1/leaflet"
