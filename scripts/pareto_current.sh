#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$("$ROOT_DIR/scripts/python_path.sh")"
cd "$ROOT_DIR"

PYTHONPATH=src "$PYTHON" -m cmb_wealth.cli pareto "$@"
