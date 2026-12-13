#!/usr/bin/env bash
# Manage host fail2ban for every enabled dBmap installation.
# SSH protection that is already enabled is left unchanged.
set -euo pipefail

SCRIPT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="${DBMAP_COMPOSE_ROOT:-$SCRIPT_ROOT}"
ETC="${DBMAP_FAIL2BAN_ETC:-/etc/fail2ban}"
SSH_CONFIG="${DBMAP_SSH_CONFIG:-/etc/ssh/sshd_config}"
LOGROTATE_DIR="${DBMAP_LOGROTATE_DIR:-/etc/logrotate.d}"
STATUS_FILE="${DBMAP_FAIL2BAN_STATUS_FILE:-/run/dbmap/fail2ban-status.json}"
COLLECTOR="${DBMAP_FAIL2BAN_COLLECTOR:-/usr/local/lib/dbmap/fail2ban_status.py}"
PLANNER=(python3 "$SCRIPT_ROOT/scripts/lib/fail2ban_host.py" --root "$ROOT" --etc "$ETC" --ssh-config "$SSH_CONFIG" --logrotate-dir "$LOGROTATE_DIR")
STATUS=(python3 "$SCRIPT_ROOT/scripts/lib/fail2ban_status.py" show --status-file "$STATUS_FILE")

usage() {
  cat <<EOF
Usage: scripts/fail2ban.sh <command>

Manage fail2ban for every installation enabled in the root .env.
There is no installation target.

Commands:
  dry-run        Print published ports, log paths, and whether sshd is already protected
  install        Write the dBmap jails and install the status collector
  status         Print the latest status snapshot
  status --json  Print that snapshot as JSON
  enable         Persistently enable the dBmap jails and reload fail2ban
  disable        Persistently disable the dBmap jails and reload fail2ban
  start          Temporarily start the dBmap jails
  stop           Temporarily stop the dBmap jails

dry-run and status do not need root. install, enable, disable, start, and stop
do. start and stop last until fail2ban reloads or restarts. enable and disable
remain in the jail files. An existing sshd jail is not started, stopped, or edited.
status reads /run/dbmap/fail2ban-status.json. It does not open the Fail2ban socket.
EOF
}

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    echo "Run as root: sudo $0 $1" >&2
    exit 1
  fi
}

reload_fail2ban() {
  if ! fail2ban-client --test; then
    echo "fail2ban configuration test failed; fail2ban was not reloaded." >&2
    exit 1
  fi
  systemctl enable fail2ban >/dev/null
  if systemctl is-active --quiet fail2ban; then
    fail2ban-client reload
  else
    systemctl start fail2ban
  fi
}

refresh_snapshot() {
  /usr/bin/python3 "$COLLECTOR" collect --root "$ROOT" --etc "$ETC" --ssh-config "$SSH_CONFIG" --status-file "$STATUS_FILE"
}

install_collector() {
  /usr/bin/python3 "$SCRIPT_ROOT/scripts/lib/fail2ban_status.py" install-files --root "$ROOT" --prefix /
  systemd-tmpfiles --create /etc/tmpfiles.d/dbmap-fail2ban-status.conf
  systemctl daemon-reload
  systemctl enable dbmap-fail2ban-status.timer
  systemctl restart dbmap-fail2ban-status.timer
}

if [[ $# -eq 0 || "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

action="$1"
shift
json=false
if [[ "$action" == status && $# -ge 1 && "$1" == --json ]]; then
  json=true
  shift
fi
if [[ $# -ne 0 || "$action" == --target || "$action" == --target=* ]]; then
  echo "This command covers every enabled installation and does not take a target." >&2
  usage >&2
  exit 2
fi

case "$action" in
  dry-run)
    "${PLANNER[@]}" plan
    ;;
  install)
    require_root install
    if ! command -v fail2ban-client >/dev/null 2>&1; then
      apt-get update -qq
      DEBIAN_FRONTEND=noninteractive apt-get install -y -qq fail2ban
    fi
    "${PLANNER[@]}" apply
    reload_fail2ban
    install_collector
    refresh_snapshot
    ;;
  status)
    if [[ "$json" == true ]]; then
      "${STATUS[@]}" --json
    else
      "${STATUS[@]}"
    fi
    ;;
  enable|disable)
    require_root "$action"
    if [[ "$action" == enable ]]; then
      "${PLANNER[@]}" set-enabled --enabled true
    else
      "${PLANNER[@]}" set-enabled --enabled false
    fi
    reload_fail2ban
    refresh_snapshot
    ;;
  start|stop)
    require_root "$action"
    while IFS= read -r jail; do
      [[ -n "$jail" ]] || continue
      fail2ban-client "$action" "$jail"
    done < <("${PLANNER[@]}" jail-names)
    refresh_snapshot
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
