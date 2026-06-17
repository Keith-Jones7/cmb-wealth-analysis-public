#!/usr/bin/env bash
set -euo pipefail

PROJECT="${CMB_WEALTH_PROJECT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
LAUNCH_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs/cmb-wealth"
UID_NUM="$(id -u)"

mkdir -p "$LAUNCH_DIR" "$LOG_DIR"

python3 - "$PROJECT" "$LOG_DIR" "$LAUNCH_DIR" <<'PY'
import pathlib
import sys

project = pathlib.Path(sys.argv[1])
log_dir = pathlib.Path(sys.argv[2])
launch_dir = pathlib.Path(sys.argv[3])
for name in ("local", "tailscale"):
    src = project / "launchagents" / f"ai.cmb-wealth.webui.{name}.plist.example"
    dst = launch_dir / f"ai.cmb-wealth.webui.{name}.plist"
    text = src.read_text(encoding="utf-8")
    text = text.replace("__PROJECT_DIR__", str(project))
    text = text.replace("__LOG_DIR__", str(log_dir))
    dst.write_text(text, encoding="utf-8")
PY

for label in ai.cmb-wealth.webui.local ai.cmb-wealth.webui.tailscale; do
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
done

launchctl bootstrap "gui/$UID_NUM" "$LAUNCH_DIR/ai.cmb-wealth.webui.local.plist"
launchctl bootstrap "gui/$UID_NUM" "$LAUNCH_DIR/ai.cmb-wealth.webui.tailscale.plist"
launchctl kickstart -k "gui/$UID_NUM/ai.cmb-wealth.webui.local"
launchctl kickstart -k "gui/$UID_NUM/ai.cmb-wealth.webui.tailscale"

echo "CMB Wealth Web UI local: http://127.0.0.1:8791/"
TAILSCALE_IP="$(/sbin/ifconfig | awk '/inet 100\./ {print $2; exit}')"
if [[ -n "$TAILSCALE_IP" ]]; then
  echo "CMB Wealth Web UI Tailscale: http://$TAILSCALE_IP:8791/"
fi
