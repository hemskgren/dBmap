#!/usr/bin/env bash
set -euo pipefail

REGIONAL_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$REGIONAL_DIR"
INSTALL_ENV="$REGIONAL_DIR/../deployments/regional/.env"
ENV_FILE=""
if [[ -f "$INSTALL_ENV" ]]; then
  ENV_FILE="$INSTALL_ENV"
elif [[ -f .env ]]; then
  ENV_FILE=".env"
fi

if [[ -n "$ENV_FILE" ]]; then
  while IFS='=' read -r key value; do
    case "$key" in
      REGIONAL_CA_SOURCE_CERT_PATH|REGIONAL_CA_SIGNING_KEY_PATH|REGIONAL_CA_SERIAL_PATH|REGIONAL_CA_CERT_PATH|DBMAP_INSTALLATION_HOSTNAME|DBMAP_LAN_IP|REGIONAL_NGINX_CERT_PATH|REGIONAL_NGINX_KEY_PATH|REGIONAL_HUB_CERT_PATH|REGIONAL_HUB_KEY_PATH|REGIONAL_OPA_CERT_PATH|REGIONAL_OPA_KEY_PATH|REGIONAL_WEB_CERT_PATH|REGIONAL_WEB_KEY_PATH)
        value="${value#"${value%%[![:space:]]*}"}"
        if [[ "$value" == \"*\" ]]; then
          value="${value#\"}"
          value="${value%%\"*}"
        elif [[ "$value" == \'*\' ]]; then
          value="${value#\'}"
          value="${value%%\'*}"
        else
          value="${value%%[[:space:]]#*}"
          while [[ "$value" == *[[:space:]] ]]; do
            value="${value%?}"
          done
        fi
        printf -v "$key" '%s' "$value"
        ;;
    esac
  done < "$ENV_FILE"
fi

CA_CERT_SOURCE="${REGIONAL_CA_SOURCE_CERT_PATH:-../shared/trust/ca.crt}"
CA_KEY="${REGIONAL_CA_SIGNING_KEY_PATH:-../shared/ca/ca.key}"
CA_SERIAL="${REGIONAL_CA_SERIAL_PATH:-../shared/ca/ca.srl}"
CA_CERT_TARGET="${REGIONAL_CA_CERT_PATH:-../deployments/regional/shared/trust/ca.crt}"
HOSTNAME="${DBMAP_INSTALLATION_HOSTNAME:-regional.local}"
BIND_IP="${DBMAP_LAN_IP:-127.0.0.1}"
NGINX_CERT="${REGIONAL_NGINX_CERT_PATH:-../deployments/regional/shared/nginx/certs/nginx.crt}"
NGINX_KEY="${REGIONAL_NGINX_KEY_PATH:-../deployments/regional/shared/nginx/certs/nginx.key}"
HUB_CERT="${REGIONAL_HUB_CERT_PATH:-../deployments/regional/shared/hub/certs/hub.crt}"
HUB_KEY="${REGIONAL_HUB_KEY_PATH:-../deployments/regional/shared/hub/certs/hub.key}"
OPA_CERT="${REGIONAL_OPA_CERT_PATH:-../deployments/regional/shared/opa/certs/opa.crt}"
OPA_KEY="${REGIONAL_OPA_KEY_PATH:-../deployments/regional/shared/opa/certs/opa.key}"
WEB_CERT="${REGIONAL_WEB_CERT_PATH:-../deployments/regional/shared/web/certs/web.crt}"
WEB_KEY="${REGIONAL_WEB_KEY_PATH:-../deployments/regional/shared/web/certs/web.key}"

if [[ ! -r "$CA_CERT_SOURCE" || ! -r "$CA_KEY" ]]; then
  echo "Existing CA certificate/key are required. Initialize the repository CA first; the signing key remains host-only." >&2
  exit 1
fi
if ! openssl x509 -in "$CA_CERT_SOURCE" -noout -ext basicConstraints | grep -q 'CA:TRUE'; then
  echo "The configured CA certificate is not a CA." >&2
  exit 1
fi

mkdir -p \
  "$(dirname "$CA_CERT_TARGET")" \
  "$(dirname "$CA_SERIAL")" \
  "$(dirname "$NGINX_CERT")" "$(dirname "$NGINX_KEY")" \
  "$(dirname "$HUB_CERT")" "$(dirname "$HUB_KEY")" \
  "$(dirname "$OPA_CERT")" "$(dirname "$OPA_KEY")" \
  "$(dirname "$WEB_CERT")" "$(dirname "$WEB_KEY")"
cp "$CA_CERT_SOURCE" "$CA_CERT_TARGET"
chmod 644 "$CA_CERT_TARGET"

append_san() {
  local current="$1" host="$2"
  [[ -z "$host" || "$host" == "0.0.0.0" ]] && { printf '%s' "$current"; return; }
  if [[ "$host" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
    printf '%sIP:%s' "${current:+$current,}" "$host"
  elif [[ "$host" =~ ^[A-Za-z0-9.-]+$ ]]; then
    printf '%sDNS:%s' "${current:+$current,}" "$host"
  else
    echo "Unsupported certificate hostname or bind address: $host" >&2
    exit 1
  fi
}

issue_cert() {
  local name="$1" san="$2" cert="$3" key="$4"
  local csr="${cert%.crt}.csr"
  openssl req -newkey rsa:2048 -nodes -keyout "$key" -out "$csr" \
    -subj "/CN=${name}" \
    -addext "subjectAltName=${san}" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth"
  openssl x509 -req -in "$csr" -CA "$CA_CERT_SOURCE" -CAkey "$CA_KEY" \
    -CAserial "$CA_SERIAL" -CAcreateserial -out "$cert" -days 825 -copy_extensions copy
  rm -f "$csr"
  chmod 600 "$key"
}

nginx_san=""
nginx_san="$(append_san "$nginx_san" "$HOSTNAME")"
nginx_san="$(append_san "$nginx_san" "$BIND_IP")"
nginx_san="$(append_san "$nginx_san" "127.0.0.1")"
nginx_san="$(append_san "$nginx_san" "localhost")"
issue_cert nginx "$nginx_san" "$NGINX_CERT" "$NGINX_KEY"
issue_cert hub "DNS:hub,DNS:localhost" "$HUB_CERT" "$HUB_KEY"
issue_cert opa "DNS:opa" "$OPA_CERT" "$OPA_KEY"
issue_cert web "DNS:web" "$WEB_CERT" "$WEB_KEY"

for cert_path in "$NGINX_CERT" "$HUB_CERT" "$OPA_CERT" "$WEB_CERT"; do
  service_cert_dir="$(dirname "$cert_path")"
  cp "$CA_CERT_TARGET" "$service_cert_dir/ca.crt"
  chmod 644 "$service_cert_dir/ca.crt"
done

echo "Regional leaf certificates written under deployments/regional/shared/<service>/certs."
echo "Regional CA trust certificate written to $CA_CERT_TARGET."
echo "The CA signing key was used only on the host and was not copied into runtime paths."
