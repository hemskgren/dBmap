#!/bin/sh
set -eu

package_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$1"
python3 "$package_dir/stamp.py" "$package_dir/src/security.js" "$1/security.js"
