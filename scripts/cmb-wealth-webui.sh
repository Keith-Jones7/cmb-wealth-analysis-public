#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-local}"
PROJECT="${CMB_WEALTH_PROJECT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PYTHON="$("$PROJECT/scripts/python_path.sh")"
PORT="${CMB_WEALTH_WEB_PORT:-8791}"

case "$MODE" in
  local)
    HOST="127.0.0.1"
    ;;
  tailscale)
    HOST="$(/sbin/ifconfig | awk '/inet 100\./ {print $2; exit}')"
    if [[ -z "$HOST" ]]; then
      echo "No Tailscale 100.x address found" >&2
      exit 1
    fi
    ;;
  *)
    echo "Usage: $0 [local|tailscale]" >&2
    exit 2
    ;;
esac

cd "$PROJECT"
exec env PYTHONPATH="$PROJECT/src" "$PYTHON" -m cmb_wealth.webui --host "$HOST" --port "$PORT"
