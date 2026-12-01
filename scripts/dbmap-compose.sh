#!/usr/bin/env bash
# Supported dBmap Compose entry point. Identity comes from the selected target,
# not from the caller's working directory or inherited Compose variables.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 "$root/scripts/lib/dbmap_compose.py" "$@"
