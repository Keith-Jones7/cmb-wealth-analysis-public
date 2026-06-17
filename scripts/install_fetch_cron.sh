#!/usr/bin/env bash
set -euo pipefail

PROJECT="${CMB_WEALTH_PROJECT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PROFILE_NAME="${CMB_WEALTH_PROFILE:-cmb-wealth}"
HERMES_BIN="${HERMES_BIN:-hermes}"
PROFILE_SCRIPTS="$HOME/.hermes/profiles/$PROFILE_NAME/scripts"
mkdir -p "$PROFILE_SCRIPTS"

install -m 0755 "$PROJECT/scripts/cmb-wealth-fetch-cron.sh" "$PROFILE_SCRIPTS/cmb-wealth-fetch-cron.sh"

if "$HERMES_BIN" -p "$PROFILE_NAME" cron list --all | grep -q "Name:      cmb-wealth-fetch-daily"; then
  echo "Cron job cmb-wealth-fetch-daily already exists; installed script only."
else
  "$HERMES_BIN" -p "$PROFILE_NAME" cron create \
    --name cmb-wealth-fetch-daily \
    --deliver local \
    --no-agent \
    --script cmb-wealth-fetch-cron.sh \
    --workdir "$PROJECT" \
    --profile "$PROFILE_NAME" \
    "30 7 * * *"
fi
