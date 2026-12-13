#!/usr/bin/env bash
# Write a new installation environment file. An existing file is left unchanged.
set -euo pipefail

SCRIPT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="${DBMAP_COMPOSE_ROOT:-$SCRIPT_ROOT}"
TARGET=""
LAN_IP=""

usage() {
  echo "Usage: $0 [--target NAME] <hub-lan-ipv4>" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      TARGET="${2:-}"
      if [[ -z "$TARGET" ]]; then
        usage
        exit 2
      fi
      shift 2
      ;;
    --target=*)
      TARGET="${1#--target=}"
      shift
      ;;
    --)
      shift
      break
      ;;
    -*)
      usage
      exit 2
      ;;
    *)
      LAN_IP="$1"
      shift
      break
      ;;
  esac
done
if [[ $# -gt 0 || -z "$LAN_IP" || ! "$LAN_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
  usage
  exit 2
fi

resolve_args=(--root "$ROOT" resolve)
if [[ -n "$TARGET" ]]; then
  resolve_args+=(--target "$TARGET")
fi
resolved="$(python3 "$SCRIPT_ROOT/scripts/lib/installation.py" "${resolve_args[@]}")" || exit $?
eval "$resolved"

if [[ "$INSTALLATION_ROLE" != "local" ]]; then
  echo "Local secret initialization does not apply to ${INSTALLATION_NAME}." >&2
  exit 1
fi
if [[ "$INSTALLATION_ENV_IS_ROOT" == "true" ]]; then
  echo "Refusing to write installation secrets into the root enablement file ${INSTALLATION_ENV_FILE}." >&2
  exit 1
fi
if [[ -e "$INSTALLATION_ENV_FILE" ]]; then
  echo "$INSTALLATION_ENV_FILE already exists; refusing to overwrite it." >&2
  INSTALLATION_ENV_FILE="$INSTALLATION_ENV_FILE" INIT_LAN_IP="$LAN_IP" python3 - <<'PY'
import os
import sys
from pathlib import Path

path = Path(os.environ["INSTALLATION_ENV_FILE"])
supplied = os.environ.get("INIT_LAN_IP", "")
values = {}
for raw in path.read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    values[key.strip()] = value.strip().strip("'\"")

def present(key):
    return bool(values.get(key, "").strip())

generated = (
    "DBMAP_LAN_IP",
    "DBMAP_ADMIN_TOKEN",
    "DBMAP_VIEWER_TOKEN",
    "DBMAP_MQTT_HUB_PASSWORD",
    "DBMAP_OBSERVATIONS_MQTT_PASSWORD",
    "DBMAP_DYNSEC_ADMIN_PASSWORD",
)
identity = (
    "COMPOSE_PROJECT_NAME",
    "DBMAP_HUB_ID",
    "SP_SECURITY_DOMAIN",
    "DBMAP_INSTALL_DIR",
    "DBMAP_INSTALLATION_HOSTNAME",
    "DBMAP_HTTPS_PORT",
    "DBMAP_MQTT_PUBLISH_PORT",
    "DBMAP_LOCAL_MQTT_HOST",
    "DBMAP_LOCAL_MQTT_PORT",
)
print("Existing keys are reported by name only.", file=sys.stderr)
for key in generated:
    state = "present" if present(key) else "missing"
    print(f"  {key}: {state}", file=sys.stderr)
if present("DBMAP_LAN_IP") and values.get("DBMAP_LAN_IP") != supplied:
    print(
        "  DBMAP_LAN_IP does not match the address given to this command.",
        file=sys.stderr,
    )
missing = [key for key in identity if not present(key)]
if missing:
    print("Identity settings still needed before the first start:", file=sys.stderr)
    for key in missing:
        print(f"  {key}", file=sys.stderr)
else:
    print("Identity settings used at first start are present.", file=sys.stderr)
PY
  exit 1
fi

umask 077
mkdir -p "$(dirname "$INSTALLATION_ENV_FILE")"
cat > "$INSTALLATION_ENV_FILE" <<EOF
DBMAP_LAN_IP=$LAN_IP
DBMAP_ADMIN_TOKEN=$(openssl rand -hex 32)
DBMAP_VIEWER_TOKEN=$(openssl rand -hex 32)
DBMAP_MQTT_HUB_PASSWORD=$(openssl rand -hex 32)
DBMAP_OBSERVATIONS_MQTT_PASSWORD=$(openssl rand -hex 32)
DBMAP_DYNSEC_ADMIN_PASSWORD=$(openssl rand -hex 32)
EOF
chmod 0600 "$INSTALLATION_ENV_FILE"
echo "Wrote generated secrets to $INSTALLATION_ENV_FILE (mode 0600). Keep this file private and backed up."
