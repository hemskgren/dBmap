#!/usr/bin/env bash
# Real dynsec test with synthetic identities, a disposable broker, and private storage.
set -euo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
python_bin="${O3_TEST_PYTHON:-$root/hub/.venv/bin/python}"
broker_image="${O3_TEST_BROKER_IMAGE:-dbmap-local-01-mosquitto:local}"
umask 077
fixture="$(mktemp -d)"
broker="dbmap-o3-auth-${fixture##*.}"
cleanup() {
  docker rm -f "$broker" >/dev/null 2>&1 || true
  rm -rf -- "$fixture"
}
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
  -addext subjectAltName=DNS:localhost -keyout "$fixture/broker.key" \
  -out "$fixture/broker.crt" >/dev/null 2>&1
cat > "$fixture/mosquitto.conf" <<'CONF'
persistence true
persistence_location /fixture/
plugin_load dynsec /usr/lib/mosquitto_dynamic_security.so
plugin_opt_config_file /fixture/dynamic-security.json
listener 8883 0.0.0.0
protocol mqtt
cafile /fixture/broker.crt
certfile /fixture/broker.crt
keyfile /fixture/broker.key
listener_allow_anonymous false
plugin_use dynsec
CONF
docker run --pull never -d --name "$broker" -p 127.0.0.1::8883 \
  --user "$(id -u):$(id -g)" -v "$fixture:/fixture" --entrypoint /bin/sh "$broker_image" -ec \
  'mosquitto_ctrl dynsec init /fixture/dynamic-security.json fixture-admin fixture-admin-password && exec mosquitto -c /fixture/mosquitto.conf' >/dev/null
address="$(docker port "$broker" 8883/tcp)"
export PYTHONPATH="$root/hub:$root/packages/sp-security/src:$root/packages/sp-device-management/src":$root/packages/sp-observation/src:$root/packages/sp-device-monitor/src
export DBMAP_DATABASE_URL=sqlite:///:memory:
"$python_bin" "$root/tests/integration/observation_authorization/check.py" "${address##*:}" "$fixture/broker.crt"
