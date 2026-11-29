#!/bin/bash
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")/../../.." && pwd)
fixture="$(mktemp -d)"
chmod 755 "$fixture"
mkdir "$fixture/local" "$fixture/regional"
net="sp-peer-test-$$"
image_prefix=${SP_SECURITY_IMAGE_PREFIX:-sp-security-sprint1-check}
cleanup() {
  docker rm -f "$net-local" "$net-regional" "$net-opa-local" "$net-opa-regional" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -r -- "$fixture"
}
trap cleanup EXIT
docker network create "$net" >/dev/null
cp "$root/tests/sp_security/ingress/legacy.py" "$root/tests/sp_security/ingress/peer-check.py" "$fixture/"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=security-fixture \
  -addext 'subjectAltName=DNS:hub,DNS:hub-bootstrap,DNS:opa-local,DNS:opa-regional,IP:127.0.0.1' \
  -keyout "$fixture/test.key" -out "$fixture/test.crt" 2>/dev/null
cp "$fixture/test.crt" "$fixture/ca.crt"
chmod 644 "$fixture/test.key"
for kind in local regional; do
  policy="$root/policy/authz.rego"
  if [ "$kind" = regional ]; then policy="$root/regional/opa/policies/authz.rego"; fi
  docker run -d --name "$net-opa-$kind" --network "$net" --network-alias "opa-$kind" \
    -v "$fixture:/fixture:ro" -v "$policy:/fixture-policy.rego:ro" openpolicyagent/opa:1.21.1 \
    run --server --addr=https://0.0.0.0:8181 --tls-cert-file=/fixture/test.crt \
    --tls-private-key-file=/fixture/test.key /fixture-policy.rego >/dev/null
done
regional_env=(-e PROFILE=regional -e REGIONAL_DATABASE_URL=sqlite:////data/test.db -e REGIONAL_BOOTSTRAP_ADMIN_USERNAME=fixture-admin -e REGIONAL_BOOTSTRAP_ADMIN_PASSWORD=fixture-admin-password -e REGIONAL_BOOTSTRAP_MEMBER_1_USERNAME=fixture-member-one -e REGIONAL_BOOTSTRAP_MEMBER_1_PASSWORD=fixture-member-one-password -e REGIONAL_BOOTSTRAP_MEMBER_2_USERNAME=fixture-member-two -e REGIONAL_BOOTSTRAP_MEMBER_2_PASSWORD=fixture-member-two-password)
docker run --rm --network none -v "$fixture:/fixture:ro" -v "$fixture/regional:/data" \
  "${regional_env[@]}" regional-hub:latest python /fixture/legacy.py seed
docker run -d --name "$net-regional" -p 127.0.0.1::8443 --network "$net" --network-alias hub \
  -v "$fixture:/fixture:ro" -v "$fixture/regional:/data" "${regional_env[@]}" \
  -e REGIONAL_OPA_DECISION_URL=https://opa-regional:8181/v1/data/regional/authz/allow \
  -e REGIONAL_OPA_CA_FILE=/fixture/ca.crt -e REGIONAL_LOCAL_API_CA_FILE=/fixture/ca.crt \
  -e FIXTURE_PEER_API_URL=https://hub-bootstrap:8443 -e FIXTURE_PEER_API_TOKEN=fixture-local-peer \
  "$image_prefix:regional-hub" uvicorn app.main:app --host 0.0.0.0 --port 8443 \
  --ssl-certfile /fixture/test.crt --ssl-keyfile /fixture/test.key >/dev/null
docker run --rm --network none -v "$fixture:/fixture:ro" -v "$fixture/local:/data" \
  -e PROFILE=local -e SP_SECURITY_TEST_PEERS=1 -e DBMAP_DATABASE_URL=sqlite:////data/test.db \
  dbmap-hub-bootstrap:latest python /fixture/legacy.py seed
docker run -d --name "$net-local" -p 127.0.0.1::8443 --network "$net" --network-alias hub-bootstrap \
  -v "$fixture:/fixture:ro" -v "$fixture/local:/data" -v "$root/scripts:/scripts:ro" \
  -e DBMAP_DATABASE_URL=sqlite:////data/test.db -e DBMAP_MQTT_ENABLED=false -e DBMAP_DEVICE_MONITOR_ENABLED=false \
  -e DBMAP_HUB_ID=fixture-peer -e DBMAP_REGIONAL_HUB_ID=regional -e DBMAP_REGIONAL_TOKEN=fixture-local-peer \
  -e DBMAP_REGIONAL_HUB_TOKEN=fixture-peer-token -e REGIONAL_HUB_TOKEN=fixture-peer-token \
  -e DBMAP_ADMIN_TOKEN=fixture-administrator-credential-only -e SP_SECURITY_OUTBOUND_SOCKET=/data/outbound.sock \
  -e DBMAP_OPA_DECISION_URL=https://opa-local:8181/v1/data/dbmap/authz/allow -e DBMAP_OPA_CA_FILE=/fixture/ca.crt \
  "$image_prefix:hub-bootstrap" uvicorn app.main:app --host 0.0.0.0 --port 8443 \
  --ssl-certfile /fixture/test.crt --ssl-keyfile /fixture/test.key >/dev/null
if ! docker exec "$net-local" python /fixture/peer-check.py; then
  docker logs --tail 20 "$net-local"
  docker logs --tail 20 "$net-regional"
  exit 1
fi

if [ -n "${SP_BROWSER_ASSET:-}" ]; then
  SP_BROWSER_LOCAL="https://$(docker port "$net-local" 8443/tcp)" \
  SP_BROWSER_REGIONAL="https://$(docker port "$net-regional" 8443/tcp)" \
  SP_BROWSER_CA="$fixture/ca.crt" python3 "$root/tests/sp_security/ingress/browser.py"
fi
