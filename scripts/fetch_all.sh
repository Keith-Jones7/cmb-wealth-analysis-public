#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$("$ROOT_DIR/scripts/python_path.sh")"
LOG_DIR="$ROOT_DIR/logs"
mkdir -p "$LOG_DIR"

STAMP="$(date '+%Y%m%d-%H%M%S')"
LOG_FILE="$LOG_DIR/fetch-$STAMP.log"

cd "$ROOT_DIR"
echo "writing log to $LOG_FILE"
PYTHONPATH=src "$PYTHON" -m cmb_wealth.cli fetch --sleep 0.03 "$@" 2>&1 | tee "$LOG_FILE"
