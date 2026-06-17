#!/usr/bin/env bash
set -euo pipefail

PROJECT="${CMB_WEALTH_PROJECT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$PROJECT"

./scripts/fetch_all.sh
