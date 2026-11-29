#!/bin/bash
set -euo pipefail
fixture=$(mktemp -d)
chmod 755 "$fixture"
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$script_dir/../../.."
cp "$script_dir/start.py" "$script_dir/check.py" "$fixture/"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=ingress \
  -addext 'subjectAltName=DNS:ingress,DNS:hub,DNS:hub-bootstrap,IP:127.0.0.1' \
  -keyout "$fixture/nginx.key" -out "$fixture/nginx.crt" 2>/dev/null
cp "$fixture/nginx.crt" "$fixture/ca.crt"
image_prefix=${SP_SECURITY_IMAGE_PREFIX:-sp-security-sprint1-check}
trap 'rm -r -- "$fixture"' EXIT
for profile in local regional; do
  net="sp-s1-test-$profile-$$"
  hub_container="$net-hub"
  ingress_container="$net-proxy"
  cleanup() {
    docker rm -f "$hub_container" "$ingress_container" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
  }
  trap 'cleanup; rm -r -- "$fixture"' EXIT
  docker network create "$net" >/dev/null
  if [ "$profile" = local ]; then
    hub_image=hub-bootstrap
    prior_image=dbmap-hub-bootstrap:latest
    hub_alias=hub-bootstrap
    proxy_image=dbmap-nginx
    template="$PWD/nginx/default.conf.template"
    port_env=(-e DBMAP_HTTPS_PORT=8443 -e DBMAP_PUBLIC_BASE_PATH=)
    hub_env=(-e DBMAP_MQTT_ENABLED=false -e DBMAP_DEVICE_MONITOR_ENABLED=false -e DBMAP_ADMIN_TOKEN=fixture-administrator -e DBMAP_DATABASE_URL=sqlite:////fixture-data/sp-test.db)
  else
    hub_image=regional-hub
    prior_image=regional-hub:latest
    hub_alias=hub
    proxy_image=regional-nginx
    template="$PWD/regional/nginx/default.conf.template"
    port_env=(-e REGIONAL_HOSTNAME=ingress -e REGIONAL_HTTPS_PORT=443)
    hub_env=(-e REGIONAL_DATABASE_URL=sqlite:////fixture-data/sp-test.db -e REGIONAL_BOOTSTRAP_ADMIN_USERNAME=fixture-admin -e REGIONAL_BOOTSTRAP_ADMIN_PASSWORD=fixture-admin-password -e REGIONAL_BOOTSTRAP_MEMBER_1_USERNAME=fixture-member-one -e REGIONAL_BOOTSTRAP_MEMBER_1_PASSWORD=fixture-member-one-password -e REGIONAL_BOOTSTRAP_MEMBER_2_USERNAME=fixture-member-two -e REGIONAL_BOOTSTRAP_MEMBER_2_PASSWORD=fixture-member-two-password)
  fi
  docker run -d --name "$ingress_container" --network "$net" --network-alias ingress \
    -v "$fixture:/certs:ro" -v "$template:/etc/nginx/templates/default.conf.template:ro" \
    --tmpfs /var/log/nginx/dbmap "${port_env[@]}" "$proxy_image" >/dev/null
  proxy_ip=$(docker inspect -f "{{(index .NetworkSettings.Networks \"$net\").IPAddress}}" "$ingress_container")
  db_dir="$fixture/$profile-data"
  mkdir "$db_dir"
  docker run --rm --network none -v "$db_dir:/fixture-data" "${hub_env[@]}" "$prior_image" \
    python -c 'from app.db import init_db; init_db()'
  docker run -d --name "$hub_container" --network "$net" --network-alias "$hub_alias" \
    -v "$fixture:/fixture:ro" -v "$db_dir:/fixture-data" -e PROFILE="$profile" -e SP_SECURITY_CAPTURE_SOCKET_PEER=1 \
    -e SP_SECURITY_TRUSTED_PROXY_IPS="$proxy_ip" "${hub_env[@]}" "$image_prefix:$hub_image" \
    python /fixture/start.py >/dev/null
  if ! docker exec "$hub_container" python /fixture/check.py; then
    docker logs --tail 30 "$hub_container"
    docker logs --tail 10 "$ingress_container"
    exit 1
  fi
  docker stop "$hub_container" >/dev/null
  docker run --rm --network none -v "$db_dir:/fixture-data" "${hub_env[@]}" "$prior_image" \
    python -c 'from app.db import init_db; init_db()'
  echo "$profile prior-image schema startup succeeded after additive SP migration"
  cleanup
  trap 'rm -r -- "$fixture"' EXIT
done
