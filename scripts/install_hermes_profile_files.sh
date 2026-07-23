#!/usr/bin/env bash
set -euo pipefail

PROJECT="${CMB_WEALTH_PROJECT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PROFILE_NAME="${CMB_WEALTH_PROFILE:-cmb-wealth}"
PROFILE_DIR="$HOME/.hermes/profiles/$PROFILE_NAME"
HERMES_BIN="${HERMES_BIN:-hermes}"
PYTHON_BIN="${HERMES_PYTHON:-python3}"
BOT_TOKEN_FILE="${1:-}"

if ! command -v "$HERMES_BIN" >/dev/null 2>&1; then
  echo "Hermes command not found: $HERMES_BIN" >&2
  exit 1
fi

if [[ ! -d "$PROFILE_DIR" || ! -f "$PROFILE_DIR/config.yaml" ]]; then
  "$HERMES_BIN" profile create "$PROFILE_NAME" \
    --no-skills \
    --description "招行理财产品数据、筛选和组合优化助手：负责公开数据解释、约束组合分析、Web UI 引导和本地命令协作；不自动购买。"
fi

install -m 0644 "$PROJECT/hermes/profile/profile.yaml" "$PROFILE_DIR/profile.yaml"
install -m 0644 "$PROJECT/hermes/profile/SOUL.md" "$PROFILE_DIR/SOUL.md"

"$HERMES_BIN" -p "$PROFILE_NAME" config set model.provider openai-codex
"$HERMES_BIN" -p "$PROFILE_NAME" config set model.default gpt-5.5
"$HERMES_BIN" -p "$PROFILE_NAME" config set model.base_url https://chatgpt.com/backend-api/codex
"$HERMES_BIN" -p "$PROFILE_NAME" config set agent.reasoning_effort xhigh
"$HERMES_BIN" -p "$PROFILE_NAME" config set terminal.cwd "$PROJECT"

if [[ -n "$BOT_TOKEN_FILE" ]]; then
  if [[ ! -f "$BOT_TOKEN_FILE" ]]; then
    echo "Bot token file not found: $BOT_TOKEN_FILE" >&2
    exit 1
  fi
  TOKEN="$(tr -d '[:space:]' < "$BOT_TOKEN_FILE")"
  if [[ ! "$TOKEN" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
    echo "Bot token file does not look like a Telegram bot token" >&2
    exit 1
  fi
  umask 077
  {
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN"
    printf 'CMB_WEALTH_PROJECT=%s\n' "$PROJECT"
    printf 'CMB_WEALTH_WEB_URL=http://127.0.0.1:8792/\n'
  } > "$PROFILE_DIR/.env"
fi

"$PYTHON_BIN" - "$PROFILE_DIR/config.yaml" "$PROJECT/scripts/cmb-wealth-command.sh" <<'PY'
import pathlib
import sys

try:
    import yaml
except ImportError as exc:
    raise SystemExit("PyYAML is required to update Hermes quick_commands") from exc

config_path = pathlib.Path(sys.argv[1])
command = sys.argv[2]
data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
data["quick_commands"] = {
    "start": {
        "type": "exec",
        "description": "显示招行理财助手帮助",
        "telegram_menu": True,
        "command": command,
    },
    "status": {
        "type": "exec",
        "description": "查看招行理财数据状态",
        "telegram_menu": True,
        "command": command,
    },
    "web": {
        "type": "exec",
        "description": "返回招行理财 Web UI 地址",
        "telegram_menu": True,
        "command": command,
    },
    "score": {
        "type": "exec",
        "description": "重新生成评分报告",
        "telegram_menu": True,
        "command": command,
    },
    "pareto": {
        "type": "exec",
        "description": "重新生成 Pareto 分析",
        "telegram_menu": True,
        "command": command,
    },
}
config_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
PY

if [[ -n "$BOT_TOKEN_FILE" ]]; then
  "$HERMES_BIN" -p "$PROFILE_NAME" gateway start
else
  echo "No Telegram bot token file supplied; skipped gateway start."
fi

echo "Installed cmb-wealth profile files under $PROFILE_DIR"
echo "Configured $PROFILE_NAME model=openai-codex/gpt-5.5 reasoning=xhigh"
