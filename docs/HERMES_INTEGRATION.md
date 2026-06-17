# Hermes 集成说明

Hermes 集成是可选项。核心 CLI/Web UI 不依赖 Hermes。

目标：

- Telegram 只保留基础入口：`/status`、`/web`、`/score`、`/pareto`。
- 复杂约束、目标函数和最多产品数等参数在 Web UI 中设置。
- 定时调度只做数据拉取，不做推送。

## 安装 profile 文件

```bash
./scripts/install_hermes_profile_files.sh /path/to/telegram-bot-token.txt
```

默认 profile 名是 `cmb-wealth`，也可以覆盖：

```bash
CMB_WEALTH_PROFILE=my-profile ./scripts/install_hermes_profile_files.sh /path/to/token.txt
```

脚本会安装：

- `~/.hermes/profiles/<profile>/profile.yaml`
- `~/.hermes/profiles/<profile>/SOUL.md`
- `~/.hermes/profiles/<profile>/.env`

Telegram bot token 只写入 profile 运行时 `.env`，不会写入项目仓库。

## 安装每日抓取 cron

```bash
./scripts/install_fetch_cron.sh
```

默认创建：

```text
Name: cmb-wealth-fetch-daily
Schedule: 30 7 * * *
Mode: no-agent
Deliver: local
Profile: cmb-wealth
Script: cmb-wealth-fetch-cron.sh
```

脚本只运行抓取并写本地日志，不推送 Telegram。

## Web UI LaunchAgent

macOS 上可以安装本机/Tailscale 两个 LaunchAgent：

```bash
./scripts/install_webui_launchagents.sh
```

Tailscale LaunchAgent 会在启动时自动探测当前 `100.x` 地址。
