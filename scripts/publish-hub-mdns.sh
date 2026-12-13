#!/usr/bin/env sh
# Publish this installation's LAN hostname. DBMAP_MDNS_ENABLED=false skips it.
set -u

SCRIPT_ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
ROOT="${DBMAP_COMPOSE_ROOT:-$SCRIPT_ROOT}"
TARGET=""
HUB_IP=""

usage() {
  echo "Usage: $0 [--target NAME] [hub-lan-ipv4]" >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --target)
      TARGET="${2:-}"
      if [ -z "$TARGET" ]; then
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
      HUB_IP="$1"
      shift
      break
      ;;
  esac
done
if [ $# -gt 0 ]; then
  usage
  exit 2
fi

if [ -n "$TARGET" ]; then
  resolved="$(python3 "$SCRIPT_ROOT/scripts/lib/installation.py" --root "$ROOT" resolve --target "$TARGET")" || exit $?
else
  resolved="$(python3 "$SCRIPT_ROOT/scripts/lib/installation.py" --root "$ROOT" resolve)" || exit $?
fi
eval "$resolved"

MDNS_ENABLED="$(printf '%s' "${INSTALLATION_SETTING_DBMAP_MDNS_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
case "$MDNS_ENABLED" in
  false|0|no|off)
    echo "Warning: mDNS was not published: DBMAP_MDNS_ENABLED is disabled for ${INSTALLATION_NAME}." >&2
    exit 0
    ;;
esac

HOSTNAME="${INSTALLATION_SETTING_DBMAP_INSTALLATION_HOSTNAME:-}"
HOSTNAME="${HOSTNAME%.}"
if [ -z "$HOSTNAME" ]; then
  echo "Warning: mDNS was not published: set DBMAP_INSTALLATION_HOSTNAME for ${INSTALLATION_NAME}." >&2
  exit 0
fi

if [ -z "$HUB_IP" ]; then
  HUB_IP="${INSTALLATION_SETTING_DBMAP_LAN_IP:-}"
fi
if [ -z "$HUB_IP" ]; then
  echo "Warning: ${HOSTNAME} was not published: pass the LAN IPv4 address or set DBMAP_LAN_IP." >&2
  exit 0
fi
case "$HUB_IP" in
  *[!0-9.]* | '' | *.*.*.*.*)
    echo "Warning: ${HOSTNAME} was not published: '$HUB_IP' is not a valid IPv4 address." >&2
    exit 0
    ;;
esac
if ! printf '%s\n' "$HUB_IP" | awk -F. 'NF == 4 { for (i = 1; i <= 4; i++) if ($i !~ /^[0-9]+$/ || $i > 255) exit 1; exit 0 } { exit 1 }'; then
  echo "Warning: ${HOSTNAME} was not published: '$HUB_IP' is not a valid IPv4 address." >&2
  exit 0
fi
if ! command -v avahi-publish >/dev/null 2>&1; then
  echo "Warning: ${HOSTNAME} was not published: avahi-publish is unavailable on this host." >&2
  exit 0
fi

echo "Publishing ${HOSTNAME} as $HUB_IP; stop this process to withdraw the record."
if ! avahi-publish -a -R "$HOSTNAME" "$HUB_IP"; then
  echo "Warning: Avahi could not publish ${HOSTNAME}; the installation remains available by IP." >&2
  exit 0
fi
