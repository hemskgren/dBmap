#!/usr/bin/env bash
# Remove one Compose deployment's containers, networks, and named volumes.
# The project name comes from the selected checkout's env file, not from an
# inherited COMPOSE_PROJECT_NAME in the shell.
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
deployment=""
confirm=false
env_file=""
compose_file=""
project_directory=""

usage() {
  echo "Usage: scripts/maintenance/reset-deployment.sh [--yes] [--env-file FILE --compose-file FILE --project-directory DIR] local|regional" >&2
  echo "Without --yes, print the selected project and exit without changing Docker." >&2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --yes)
      confirm=true
      shift
      ;;
    --env-file)
      env_file="${2:?--env-file requires a path}"
      shift 2
      ;;
    --compose-file)
      compose_file="${2:?--compose-file requires a path}"
      shift 2
      ;;
    --project-directory)
      project_directory="${2:?--project-directory requires a path}"
      shift 2
      ;;
    local|regional)
      if [ -n "$deployment" ]; then
        echo "Select only one deployment." >&2
        exit 2
      fi
      deployment="$1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unrecognised argument: $1" >&2
      usage
      exit 2
      ;;
  esac
done

if [ -z "$deployment" ]; then
  usage
  exit 2
fi

overrides=0
[ -n "$env_file" ] && overrides=$((overrides + 1))
[ -n "$compose_file" ] && overrides=$((overrides + 1))
[ -n "$project_directory" ] && overrides=$((overrides + 1))
if [ "$overrides" -ne 0 ] && [ "$overrides" -ne 3 ]; then
  echo "Pass --env-file, --compose-file, and --project-directory together, or omit all three." >&2
  exit 2
fi

if [ "$overrides" -eq 0 ]; then
  if [ "$deployment" = "local" ]; then
    env_file="$root/.env"
    compose_file="$root/compose.yaml"
    project_directory="$root"
  else
    env_file="$root/regional/.env"
    compose_file="$root/regional/compose.yaml"
    project_directory="$root/regional"
  fi
fi

for path in "$env_file" "$compose_file" "$project_directory"; do
  if [ ! -e "$path" ]; then
    echo "Missing path: $path" >&2
    exit 2
  fi
done

# Last COMPOSE_PROJECT_NAME assignment in the selected file. Comments and the
# process environment are ignored.
configured="$(
  awk '
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
    {
      line=$0
      sub(/^[[:space:]]*export[[:space:]]+/, "", line)
      split(line, parts, "=")
      if (parts[1] == "COMPOSE_PROJECT_NAME") {
        value=substr(line, index(line, "=") + 1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
        if ((value ~ /^".*"$/) || (value ~ /^'\''.*'\''$/)) {
          value=substr(value, 2, length(value) - 2)
        }
        found=value
      }
    }
    END { if (found != "") print found }
  ' "$env_file"
)"

if [ -n "$configured" ]; then
  raw="$configured"
elif [ "$deployment" = "regional" ] && [ "$overrides" -eq 0 ]; then
  raw="regional"
else
  raw="$(basename "$project_directory")"
fi

project="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')"
if ! printf '%s' "$project" | grep -Eq '^[a-z0-9][a-z0-9_-]*$'; then
  echo "Compose project name '$raw' is not usable." >&2
  exit 2
fi

echo "Deployment: $deployment"
echo "Compose project: $project"
echo "Compose file: $compose_file"
echo "Env file: $env_file"
if [ "$confirm" != true ]; then
  echo "No Docker resources were changed. Re-run with --yes to remove this project's containers, networks, and named volumes."
  exit 0
fi

# The supported wrapper rejects volume deletion. This maintenance command is the
# explicit exception. It still uses a clean environment so inherited Compose and
# DBMAP variables cannot retarget the reset.
instance="$project"
hub_variable="DBMAP_HUB_ID"
if [ "$deployment" = "regional" ]; then
  hub_variable="REGIONAL_HUB_ID"
fi
hub_id="$(
  awk -v key="$hub_variable" '
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
    {
      line=$0
      sub(/^[[:space:]]*export[[:space:]]+/, "", line)
      split(line, parts, "=")
      if (parts[1] == key) {
        value=substr(line, index(line, "=") + 1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
        if ((value ~ /^".*"$/) || (value ~ /^'\''.*'\''$/)) {
          value=substr(value, 2, length(value) - 2)
        }
        found=value
      }
    }
    END { if (found != "") print found }
  ' "$env_file"
)"

args=(
  --project-name "$project"
  --project-directory "$project_directory"
  --env-file "$env_file"
  -f "$compose_file"
)
if [ "$deployment" = "local" ]; then
  args+=(--profile operations --profile firmware-build)
fi

clean_env=(env -i "PATH=${PATH:-}" "HOME=${HOME:-}")
for key in USER LOGNAME DOCKER_HOST DOCKER_CONTEXT DOCKER_CERT_PATH DOCKER_TLS_VERIFY DOCKER_CONFIG SSH_AUTH_SOCK; do
  if [ -n "${!key:-}" ]; then
    clean_env+=("$key=${!key}")
  fi
done
clean_env+=(
  "DBMAP_DEPLOYMENT_ROLE=$deployment"
  "DBMAP_DEPLOYMENT_INSTANCE=$instance"
  "DBMAP_DEPLOYMENT_PROJECT=$project"
  "DBMAP_DEPLOYMENT_HUB_ID=$hub_id"
)
"${clean_env[@]}" docker compose "${args[@]}" down -v

remaining="$(docker volume ls --format '{{.Name}}' | grep -E "^${project}_" || true)"
if [ -n "$remaining" ]; then
  echo "Named volumes still present for $project:" >&2
  printf '%s\n' "$remaining" >&2
  exit 1
fi
echo "Removed named volumes for Compose project $project."
echo "Host files outside Compose volumes were left in place, including .env, certificates, and shared/simulator/sim-ear-*.json."
