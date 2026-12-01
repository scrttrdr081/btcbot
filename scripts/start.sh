#!/usr/bin/env bash
# Start the paper desk on one Linux machine without systemd.
# Requires DASHBOARD_PASSWORD. Reads .env from the repo root if present.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi
if [[ -z "${DASHBOARD_PASSWORD:-}" ]]; then
  echo "Set DASHBOARD_PASSWORD in the environment or in .env before starting." >&2
  exit 1
fi
export DATA_DIR="${DATA_DIR:-$ROOT/data}"
export LIVE_TRADING_ENABLED=false
mkdir -p "$DATA_DIR"
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  python3 -m venv "$ROOT/.venv"
  "$ROOT/.venv/bin/pip" install -e "$ROOT"
  "$ROOT/.venv/bin/pip" install supervisor
fi
export PATH="$ROOT/.venv/bin:$PATH"
exec supervisord -n -c "$ROOT/supervisord.conf"
