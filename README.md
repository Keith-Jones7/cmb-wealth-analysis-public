# CMB Wealth Analysis

招商银行 App 移动端理财产品公开数据抓取、评分、Pareto 剔除和组合优化工具。

这个公开仓库只包含代码和脱敏文档，不包含作者本地抓取的 SQLite、原始响应、全量报表、Telegram token、Hermes auth 或任何个人运行时配置。用户需要在自己的机器上运行抓取命令生成本地数据。

## 功能

- 拉取当前公开可见的招行理财产品池。
- 保存产品详情、销售状态字段、净值历史、最近净值表和历史表现到 SQLite。
- 基于收益、稳定性、数据充分性、流动性和费用做评分。
- 做同周期 Pareto 分析，剔除明显被支配的产品。
- 用 OR-Tools MIP 求解组合配置，支持总金额、流动性、风险、最多产品数、单产品上限和额度约束。
- 提供本地 Web UI：组合优化和全量产品筛选表格。

## 安装

```bash
git clone https://github.com/<your-account>/cmb-wealth-analysis-public.git
cd cmb-wealth-analysis-public

uv venv --python python3.11 .venv
uv pip install -e .
```

也可以不用 `uv`，直接用系统 Python 运行；缺少 OR-Tools 时优化器会退回贪心兜底，但推荐安装依赖。
开发和验证使用 `uv pip install -e ".[dev]"`。

## 快速开始

```bash
PYTHONPATH=src .venv/bin/python -m cmb_wealth.cli fetch --limit 20
PYTHONPATH=src .venv/bin/python -m cmb_wealth.cli summary
PYTHONPATH=src .venv/bin/python -m cmb_wealth.cli score
PYTHONPATH=src .venv/bin/python -m cmb_wealth.cli pareto
PYTHONPATH=src .venv/bin/python -m cmb_wealth.cli optimize --total 500000 --liquidity-1d 100000 --max-products 6
PYTHONPATH=src .venv/bin/python -m cmb_wealth.webui --host 127.0.0.1 --port 8792
```

全量抓取：

```bash
./scripts/fetch_all.sh
./scripts/score_current.sh
./scripts/pareto_current.sh
```

默认数据库路径：

```text
data/cmb_wealth.sqlite3
```

## Web UI

本地启动后打开：

```text
http://127.0.0.1:8792/
```

页面包含两个 Tab：

- `组合优化`：设置金额、流动性、最多产品数、风险、周期等约束并求解。
- `全量产品`：按代码、名称、发行方搜索，按周期和风险筛选，并按评分、收益、回撤、波动、净值点、额度等字段排序。

公开版默认使用 `8792`，避免与同机私有运行实例的 `8791` 冲突；也可通过
`--port` 或 `CMB_WEALTH_WEB_PORT` 覆盖。安装两个精确绑定的 LaunchAgent：

```bash
./scripts/install_webui_launchagents.sh
```

WebUI 只允许显式 loopback 或 Tailscale 地址，校验精确 `Host`；优化请求还要求
同源 `Origin`、JSON 和 `X-PUI-Request: 1`，请求体最多 64 KiB。所有响应带
`no-store`、CSP、反嵌入和 MIME 防护头，数据库按 SQLite 只读模式打开。
静态资源与页面遵循 `personal-webui-kit` 的 `apple-native-1 / design 0.3.2`。

“第 N 天可用”按“最短持有/开放等待期 + 赎回到账期”计算，不把“每日可赎”
直接当作 1 个自然日到账。工作日/交易日规则会换算为包含周末的保守自然日长度；
无法确认的规则和无法解析的剩余额度都会 fail closed，不参与对应约束分配。

## 验证与运行登记

```bash
./scripts/verify-webui.sh
```

仓库包含 `.agent-ops/manifest.yaml`，登记公开版独立的 `8792` 本机/Tailnet
WebUI、LaunchAgent、健康检查和真实迁移边界。公开仓库不承诺本地数据已有备份，
所以 Manifest 明确使用 `backup.strategy: none`。

## 数据说明

公开仓库不提交 `data/` 和 `reports/` 里的生成结果。原因：

- 避免发布个人本地运行数据和历史快照。
- 避免把大体积 SQLite/CSV 误提交到公开仓库。
- 让使用者自行确认数据来源、抓取频率和合规边界。

## 风险提示

本项目基于公开页面/API 可见信息做研究和辅助决策，不构成投资建议，不承诺收益。真实可买状态仍受登录用户风险测评、银行卡、地区、额度、合格投资者资格和 App 实时按钮状态影响。
