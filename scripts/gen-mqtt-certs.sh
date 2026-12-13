#!/usr/bin/env bash
set -euo pipefail

SCRIPT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="${DBMAP_COMPOSE_ROOT:-$SCRIPT_ROOT}"
ROTATE_CA=false
TARGET=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --rotate-ca)
      ROTATE_CA=true
      shift
      ;;
    --target)
      TARGET="${2:-}"
      if [[ -z "$TARGET" ]]; then
        echo "Usage: $0 [--rotate-ca] [--target NAME]" >&2
        exit 2
      fi
      shift 2
      ;;
    --target=*)
      TARGET="${1#--target=}"
      shift
      ;;
    *)
      echo "Usage: $0 [--rotate-ca] [--target NAME]" >&2
      exit 2
      ;;
  esac
done
resolve_args=(--root "$ROOT" resolve)
if [[ -n "$TARGET" ]]; then
  resolve_args+=(--target "$TARGET")
fi
resolved="$(python3 "$SCRIPT_ROOT/scripts/lib/installation.py" "${resolve_args[@]}")" || exit $?
eval "$resolved"
if [[ "$INSTALLATION_ROLE" != "local" ]]; then
  echo "Local certificate generation does not apply to ${INSTALLATION_NAME}." >&2
  exit 1
fi
if [[ "$INSTALLATION_ENV_EXISTS" != "true" ]]; then
  echo "Environment file is missing: ${INSTALLATION_ENV_FILE}" >&2
  exit 1
fi
SHARED="$INSTALLATION_RUNTIME_SHARED"
LEGACY_CERTS="$ROOT/mqtt/certs"
TRUST_DIR="$INSTALLATION_CA_TRUST"
CA_DIR="$INSTALLATION_CA_KEY_DIR"
LAN_IP="${INSTALLATION_SETTING_DBMAP_LAN_IP:-}"
PUBLIC_API_HOST="${INSTALLATION_SETTING_DBMAP_PUBLIC_API_HOST:-}"
PUBLIC_API_URL="${INSTALLATION_SETTING_DBMAP_PUBLIC_API_URL:-}"
INSTALLATION_HOSTNAME="${INSTALLATION_SETTING_DBMAP_INSTALLATION_HOSTNAME:-}"
LOCAL_MQTT_HOST="${INSTALLATION_SETTING_DBMAP_LOCAL_MQTT_HOST:-}"
PUBLIC_MQTT_HOST="${INSTALLATION_SETTING_DBMAP_PUBLIC_MQTT_HOST:-}"
if [[ -z "$LOCAL_MQTT_HOST" ]]; then
  echo "Set DBMAP_LOCAL_MQTT_HOST in ${INSTALLATION_ENV_FILE} before generating certificates." >&2
  exit 1
fi
public_mqtt_lower=$(printf '%s' "$PUBLIC_MQTT_HOST" | tr '[:upper:]' '[:lower:]')
public_mqtt_lower=${public_mqtt_lower%.}
if [[ "$public_mqtt_lower" == local || "$public_mqtt_lower" == *.local ]]; then
  echo "DBMAP_PUBLIC_MQTT_HOST must not use the .local namespace." >&2
  exit 1
fi
if [[ -z "$LAN_IP" ]]; then
  echo "Set DBMAP_LAN_IP in ${INSTALLATION_ENV_FILE} before generating certificates." >&2
  exit 1
fi
if [[ ! "$LAN_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
  echo "DBMAP_LAN_IP must be an IPv4 address." >&2
  exit 1
fi

SERVICES=(nginx hub mosquitto web opa firmware-builder observations operations)

mkdir -p "$TRUST_DIR" "$CA_DIR"
for service in "${SERVICES[@]}"; do
  mkdir -p "$SHARED/$service/certs"
done

migrate_legacy_ca() {
  if [[ -e "$TRUST_DIR/ca.crt" || -e "$CA_DIR/ca.key" ]]; then
    return 0
  fi
  if [[ ! -e "$LEGACY_CERTS/ca.crt" && ! -e "$LEGACY_CERTS/ca.key" ]]; then
    return 0
  fi
  if [[ -e "$LEGACY_CERTS/ca.crt" && -e "$LEGACY_CERTS/ca.key" ]]; then
    cp "$LEGACY_CERTS/ca.crt" "$TRUST_DIR/ca.crt"
    cp "$LEGACY_CERTS/ca.key" "$CA_DIR/ca.key"
    if [[ -e "$LEGACY_CERTS/ca.srl" ]]; then
      cp "$LEGACY_CERTS/ca.srl" "$CA_DIR/ca.srl"
    fi
    echo "Migrated local CA from $LEGACY_CERTS into $SHARED."
    return 0
  fi
  echo "Legacy CA certificate/key pair is incomplete in $LEGACY_CERTS; restore both or use --rotate-ca." >&2
  exit 1
}

if [[ "$ROTATE_CA" == true ]]; then
  rm -f "$TRUST_DIR/ca.crt" "$CA_DIR/ca.key" "$CA_DIR/ca.srl"
  rm -f "$LEGACY_CERTS/ca.crt" "$LEGACY_CERTS/ca.key" "$LEGACY_CERTS/ca.srl"
else
  migrate_legacy_ca
fi

if [[ -e "$TRUST_DIR/ca.crt" && ! -e "$CA_DIR/ca.key" ]] || [[ ! -e "$TRUST_DIR/ca.crt" && -e "$CA_DIR/ca.key" ]]; then
  echo "CA certificate/key pair is incomplete in $TRUST_DIR and $CA_DIR; restore both or use --rotate-ca." >&2
  exit 1
fi
if [[ -e "$TRUST_DIR/ca.crt" ]] && ! openssl x509 -in "$TRUST_DIR/ca.crt" -noout -ext basicConstraints | grep -q 'CA:TRUE'; then
  echo "Existing CA is unsuitable for TLS verification; regenerate it with --rotate-ca." >&2
  exit 1
fi

if [[ ! -e "$TRUST_DIR/ca.crt" ]]; then
  openssl req -x509 -newkey rsa:2048 -days 3650 -nodes \
    -keyout "$CA_DIR/ca.key" \
    -out "$TRUST_DIR/ca.crt" \
    -subj "/CN=dBmap-local-ca" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign"
fi

append_san() {
  local -n san_ref=$1
  local host=$2
  [[ -z "$host" ]] && return 0
  local entry
  if [[ "$host" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
    entry="IP:${host}"
  elif [[ "$host" =~ ^[A-Za-z0-9.-]+$ ]]; then
    entry="DNS:${host}"
  else
    echo "Certificate host '${host}' must be a DNS name or IPv4 address." >&2
    exit 1
  fi
  case ",${san_ref}," in
    *",${entry},"*) return 0 ;;
  esac
  san_ref="${san_ref:+${san_ref},}${entry}"
}

# service_dir leaf_basename san [cn]
issue_cert() {
  local service=$1
  local name=$2
  local san=$3
  local cn=${4:-$name}
  local out_dir="$SHARED/$service/certs"
  mkdir -p "$out_dir"
  openssl req -newkey rsa:2048 -nodes \
    -keyout "$out_dir/${name}.key" \
    -out "$out_dir/${name}.csr" \
    -subj "/CN=${cn}" \
    -addext "subjectAltName=${san}" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth"
  openssl x509 -req -in "$out_dir/${name}.csr" -CA "$TRUST_DIR/ca.crt" -CAkey "$CA_DIR/ca.key" \
    -CAserial "$CA_DIR/ca.srl" -CAcreateserial -out "$out_dir/${name}.crt" -days 825 -copy_extensions copy
  openssl x509 -in "$out_dir/${name}.crt" -noout -ext subjectAltName
  rm -f "$out_dir/${name}.csr"
  chmod 644 "$out_dir/${name}.crt"
  chmod 600 "$out_dir/${name}.key"
}

# External HTTPS. DNS:nginx is the internal probe identity. 127.0.0.1 is the
# in-container health check. The installation hostname is the LAN/mDNS name.
if ! PUBLIC_CERT_NAME="$(
  python3 - "$PUBLIC_API_HOST" "$PUBLIC_API_URL" <<'PY'
import sys
from urllib.parse import urlsplit

host, url = sys.argv[1], sys.argv[2]

def norm(value: str) -> str:
    return value.strip().rstrip(".").lower()

def local(value: str) -> bool:
    name = norm(value)
    return name == "local" or name.endswith(".local")

if host and local(host):
    raise SystemExit("DBMAP_PUBLIC_API_HOST must not use the .local namespace")
url_host = ""
if url:
    parsed = urlsplit(url.strip())
    url_host = parsed.hostname or ""
    if parsed.scheme != "https" or not url_host or parsed.query or parsed.fragment or local(url_host):
        raise SystemExit("DBMAP_PUBLIC_API_URL must be an HTTPS base URL outside the .local namespace")
if host and url_host and norm(host) != norm(url_host):
    raise SystemExit("DBMAP_PUBLIC_API_HOST must match the public API URL hostname")
print(norm(url_host or host))
PY
)"; then
  exit 1
fi
NGINX_SAN="DNS:nginx,DNS:localhost,IP:127.0.0.1,IP:${LAN_IP}"
append_san NGINX_SAN "$INSTALLATION_HOSTNAME"
append_san NGINX_SAN "$PUBLIC_CERT_NAME"
append_san NGINX_SAN "$LOCAL_MQTT_HOST"
issue_cert nginx nginx "$NGINX_SAN"

# Internal Hub API. Nginx verifies DNS:hub; the health check uses localhost.
issue_cert hub hub "DNS:hub,DNS:localhost"

# Broker. Internal clients use mosquitto; the entrypoint bootstrap uses 127.0.0.1.
MOSQUITTO_SAN="DNS:mosquitto,IP:127.0.0.1,IP:${LAN_IP}"
append_san MOSQUITTO_SAN "$LOCAL_MQTT_HOST"
append_san MOSQUITTO_SAN "$PUBLIC_MQTT_HOST"
issue_cert mosquitto mosquitto "$MOSQUITTO_SAN"

issue_cert web web "DNS:web"
issue_cert opa opa "DNS:opa"
issue_cert firmware-builder firmware-builder "DNS:firmware-builder"
# Internal observations service. Nginx verifies DNS:observations; the health check uses localhost.
issue_cert observations observations "DNS:observations,DNS:localhost"
issue_cert operations operations "DNS:operations,DNS:localhost"

# Copy public CA into each service certs dir so Compose can use a single read-only
# directory mount. Docker cannot overlay a file onto a :ro directory mountpoint.
for service in "${SERVICES[@]}"; do
  cp "$TRUST_DIR/ca.crt" "$SHARED/$service/certs/ca.crt"
  chmod 644 "$SHARED/$service/certs/ca.crt"
done

chmod 600 "$CA_DIR/ca.key" \
  "$SHARED/nginx/certs/nginx.key" \
  "$SHARED/hub/certs/hub.key" \
  "$SHARED/mosquitto/certs/mosquitto.key" \
  "$SHARED/web/certs/web.key" \
  "$SHARED/opa/certs/opa.key" \
  "$SHARED/firmware-builder/certs/firmware-builder.key" \
  "$SHARED/observations/certs/observations.key" \
  "$SHARED/operations/certs/operations.key"
chmod 644 "$TRUST_DIR/ca.crt"

echo "Wrote dBmap TLS material under $SHARED"
echo "Public CA: $TRUST_DIR/ca.crt (also copied into each shared/<service>/certs/ for mounts)"
echo "CA private key stays host-only at $CA_DIR/ca.key (not mounted into containers)."
