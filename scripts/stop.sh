#!/usr/bin/env bash
# Stop the supervisor started by scripts/start.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PIDFILE="$ROOT/data/supervisord.pid"
if [[ ! -f "$PIDFILE" ]]; then
  echo "No supervisor pid file at $PIDFILE" >&2
  exit 1
fi
kill "$(cat "$PIDFILE")"
echo "Stopped supervisor $(cat "$PIDFILE")."
