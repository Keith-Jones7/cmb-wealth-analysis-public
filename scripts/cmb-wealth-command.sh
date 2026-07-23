#!/usr/bin/env bash
set -euo pipefail

PROJECT="${CMB_WEALTH_PROJECT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PYTHON="$("$PROJECT/scripts/python_path.sh")"
TAILSCALE_URL="$("$PYTHON" - <<'PY'
import re
import subprocess

try:
    text = subprocess.check_output(['/sbin/ifconfig'], text=True, timeout=2)
except Exception:
    text = ''
match = re.search(r'\binet\s+(100\.\d+\.\d+\.\d+)\b', text)
print(f"http://{match.group(1)}:8792/" if match else "")
PY
)"

COMMAND="${HERMES_COMMAND:-}"
ARGS="${HERMES_COMMAND_ARGS:-}"

run_cli() {
  PYTHONPATH="$PROJECT/src" "$PYTHON" -m cmb_wealth.cli "$@"
}

case "$COMMAND" in
  start|help|"")
    cat <<'OUT'
CMB Wealth 命令：
/status
/web
/score
/pareto

复杂约束和组合优化请打开 Web UI 操作。普通消息会进入 cmb-wealth Hermes Agent 对话。
OUT
    ;;
  status)
    run_cli summary
    ;;
  web|webui)
    echo "CMB Wealth Web UI:"
    echo "本机: http://127.0.0.1:8792/"
    if [[ -n "$TAILSCALE_URL" ]]; then
      echo "Tailscale: $TAILSCALE_URL"
    fi
    ;;
  score)
    run_cli score
    ;;
  pareto)
    run_cli pareto
    ;;
  optimize)
    if [[ -z "$ARGS" ]]; then
      echo "建议用 Web UI 设置约束：http://127.0.0.1:8792/"
      exit 0
    fi
    # shellcheck disable=SC2086
    run_cli optimize $ARGS
    ;;
  *)
    echo "未知 CMB Wealth 命令：/${COMMAND}"
    exit 1
    ;;
esac
