#!/bin/bash
set -e

if [ "${ROSTERMATE_LAUNCHER_LOCKED:-}" != "1" ]; then
  lock_dir="$HOME/Library/Application Support/RosterMate"
  mkdir -p "$lock_dir"
  if /usr/bin/lockf -s -t 0 -k "$lock_dir/launcher.lock" /usr/bin/env ROSTERMATE_LAUNCHER_LOCKED=1 "$0" "$@"; then
    exit 0
  else
    lock_status=$?
    if [ "$lock_status" -eq 75 ]; then
      exit 0
    fi
    exit "$lock_status"
  fi
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -d ".venv" ]; then
  echo "Virtuelt miljø mangler. Kør install.command først."
  exit 1
fi

source .venv/bin/activate
python3 auto_update.py
export ROSTERMATE_PORT="$(python3 port_config.py ensure)"
python3 app.py &
server_pid=$!

python3 tray.py --server-pid "$server_pid"
wait "$server_pid" 2>/dev/null || true
