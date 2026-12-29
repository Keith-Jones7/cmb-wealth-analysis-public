#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
KIT_ROOT="${PERSONAL_WEBUI_KIT_ROOT:-$HOME/Projects/personal-webui-kit}"
PYTHON="$PROJECT_ROOT/.venv/bin/python"
LIVE=0

case "${1:-}" in
  "") ;;
  --live) LIVE=1 ;;
  *)
    echo "usage: $0 [--live]" >&2
    exit 2
    ;;
esac

if [ ! -x "$PYTHON" ]; then
  PYTHON="$(command -v python3)"
fi

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PROJECT_ROOT/src" \
  "$PYTHON" -m pytest -q "$PROJECT_ROOT/tests"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PROJECT_ROOT/src" \
  "$PYTHON" -m ruff check "$PROJECT_ROOT"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PROJECT_ROOT/src" \
  "$PYTHON" -m compileall -q "$PROJECT_ROOT/src" "$PROJECT_ROOT/tests"

/usr/bin/plutil -lint \
  "$PROJECT_ROOT/launchagents/ai.cmb-wealth-public.webui.local.plist.example" \
  "$PROJECT_ROOT/launchagents/ai.cmb-wealth-public.webui.tailscale.plist.example"
/bin/bash -n \
  "$PROJECT_ROOT/scripts/cmb-wealth-webui.sh" \
  "$PROJECT_ROOT/scripts/install_webui_launchagents.sh" \
  "$0"
"$PYTHON" -m json.tool "$PROJECT_ROOT/.personal-webui-kit.json" >/dev/null
command -v node >/dev/null 2>&1 || {
  echo "node is required to validate WebUI JavaScript" >&2
  exit 1
}
node --check "$PROJECT_ROOT/src/cmb_wealth/webui_static/pui.js"
node --check "$PROJECT_ROOT/src/cmb_wealth/webui_static/app.js"
node "$PROJECT_ROOT/tests/test_form_percent.mjs"

for asset in tokens.css primitives.css pui.js; do
  cmp \
    "$KIT_ROOT/src/personal_webui_kit/ui/$asset" \
    "$PROJECT_ROOT/src/cmb_wealth/webui_static/$asset"
done

if [ "$LIVE" -ne 1 ]; then
  printf 'static verification passed\n'
  exit 0
fi

LOCAL_URL="${CMB_WEALTH_LOCAL_URL:-http://127.0.0.1:8792}"
TAILNET_URL="${CMB_WEALTH_TAILNET_URL:-http://mac-mini:8792}"
for base_url in "$LOCAL_URL" "$TAILNET_URL"; do
  /usr/bin/curl --noproxy '*' --fail --silent --max-time 5 \
    "$base_url/healthz" | "$PYTHON" -m json.tool >/dev/null
done

[ -d "$KIT_ROOT/node_modules" ] || {
  echo "run npm install in $KIT_ROOT before browser verification" >&2
  exit 1
}

node "$KIT_ROOT/scripts/verify-webui.mjs" \
  --url "$LOCAL_URL/" \
  --output "$PROJECT_ROOT/.webui-reports/local-optimizer"
node "$KIT_ROOT/scripts/verify-webui.mjs" \
  --url "$LOCAL_URL/?view=products" \
  --output "$PROJECT_ROOT/.webui-reports/local-products"

AOC_ROOT="$HOME/Projects/agent-ops-console"
if [ -x "$HOME/.local/bin/uv" ] && [ -d "$AOC_ROOT" ]; then
  (
    cd "$AOC_ROOT"
    "$HOME/.local/bin/uv" run --frozen --no-sync python -B - <<'PY'
from agent_ops_console.registry import load_registry
from agent_ops_console.registry_audit import registry_diagnostics

diagnostics = registry_diagnostics(load_registry())
for key in ("manifest_errors", "manifest_warnings", "duplicate_binds"):
    if diagnostics[key]:
        raise SystemExit(f"Agent Ops {key}: {diagnostics[key]}")
PY
  )
fi

printf 'live WebUI verification passed\n'
