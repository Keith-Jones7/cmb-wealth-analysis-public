from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .db import connect, init_db
from .optimizer import OptimizeRequest, optimize_portfolio, parse_quota_amount
from .scoring import score_products


DEFAULT_DB = Path("data/cmb_wealth.sqlite3")
DEFAULT_BUCKETS = ["T+1/活钱", "7-14天", "30天", "90天", "180天", "270天", "1年左右"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmb-wealth-webui")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.db, args.port))
    print(f"CMB Wealth Web UI: http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    return 0


def make_handler(db_path: str, port: int):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path in {"", "/"}:
                self._send_html(render_page(load_status(db_path, port)))
                return
            if parsed.path == "/api/status":
                self._send_json(load_status(db_path, port))
                return
            if parsed.path == "/api/products":
                self._send_json({"products": load_products(db_path)})
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path not in {"/optimize", "/api/optimize"}:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            try:
                if self.headers.get("Content-Type", "").startswith("application/json"):
                    form = json.loads(
                        self.rfile.read(int(self.headers.get("Content-Length") or "0")) or b"{}"
                    )
                else:
                    form = parse_qs(
                        self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode(
                            "utf-8"
                        ),
                        keep_blank_values=True,
                    )
                request = request_from_mapping(form)
                with connect(db_path) as conn:
                    result = optimize_portfolio(conn, request)
                self._send_json(result.to_dict())
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_html(self, body: str) -> None:
            payload = body.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_json(self, data: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def load_status(db_path: str, port: int) -> dict:
    with connect(db_path) as conn:
        init_db(conn)
        latest_run = conn.execute(
            "SELECT started_at, ended_at, status, product_count FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        nav_points = conn.execute("SELECT COUNT(*) FROM nav_points").fetchone()[0]
        buyable = conn.execute(
            "SELECT COUNT(*) FROM products WHERE public_buyable_estimate = 1"
        ).fetchone()[0]
    tailscale_ip = detect_tailscale_ip()
    return {
        "products": products,
        "public_buyable_estimate": buyable,
        "nav_points": nav_points,
        "latest_run": dict(latest_run) if latest_run else None,
        "urls": {
            "local": f"http://127.0.0.1:{port}/",
            "tailscale": f"http://{tailscale_ip}:{port}/" if tailscale_ip else "",
        },
    }


def load_products(db_path: str) -> list[dict]:
    with connect(db_path) as conn:
        manager_map = {
            (row["product_code"], row["saa_code"]): row["manager"] or ""
            for row in conn.execute("SELECT product_code, saa_code, manager FROM products")
        }
        items = score_products(conn, currency="元", min_nav_points=60)
    rows: list[dict] = []
    for item in items:
        row = item.as_row()
        key = (item.product_code, item.saa_code)
        row["manager"] = manager_map.get(key, "")
        row["quota_amount"] = parse_quota_amount(item.remaining_quota_text)
        row["maturity_like"] = item.maturity_like
        rows.append(row)
    return rows


def request_from_mapping(values: dict) -> OptimizeRequest:
    buckets = values.get("allowed_buckets") or []
    if isinstance(buckets, str):
        buckets = [buckets]
    if isinstance(buckets, list) and buckets and isinstance(buckets[0], list):
        buckets = buckets[0]
    pct = to_float(first(values, "max_product_pct"), 30)
    if pct > 1:
        pct = pct / 100
    return OptimizeRequest(
        total_amount=to_float(first(values, "total_amount")),
        liquidity_1d=to_float(first(values, "liquidity_1d")),
        liquidity_7d=to_float(first(values, "liquidity_7d")),
        liquidity_30d=to_float(first(values, "liquidity_30d")),
        liquidity_90d=to_float(first(values, "liquidity_90d")),
        max_products=int(to_float(first(values, "max_products"), 6)),
        max_product_pct=pct,
        min_allocation=to_float(first(values, "min_allocation"), 1000),
        max_risk_level=str(first(values, "max_risk") or "R2"),
        use_pareto_frontier=to_bool(first(values, "use_pareto_frontier")),
        max_drawdown_pct=optional_float(first(values, "max_drawdown_pct")),
        max_volatility_pct=optional_float(first(values, "max_volatility_pct")),
        allowed_buckets=tuple(str(item) for item in buckets),
    )


def render_page(status: dict) -> str:
    status_json = json.dumps(status, ensure_ascii=False).replace("</", "<\\/")
    buckets_json = json.dumps(DEFAULT_BUCKETS, ensure_ascii=False).replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__STATUS_JSON__", status_json).replace(
        "__BUCKETS_JSON__", buckets_json
    )


def first(form: dict, key: str) -> str:
    value = form.get(key)
    if isinstance(value, list):
        return str(value[0] if value else "")
    return str(value or "")


def to_float(value: object, default: float = 0.0) -> float:
    try:
        return float(str(value or "").replace(",", ""))
    except ValueError:
        return default


def optional_float(value: object) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    return to_float(text)


def to_bool(value: object) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def detect_tailscale_ip() -> str:
    try:
        output = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=2)
    except Exception:  # noqa: BLE001
        return ""
    for match in re.finditer(r"\binet\s+(100\.\d+\.\d+\.\d+)\b", output):
        return match.group(1)
    return ""


def escape(value: object) -> str:
    return html.escape(str(value or ""))


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>招行理财分析</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f5f6f8;
      --panel: #ffffff;
      --text: #1f2328;
      --muted: #67717d;
      --line: #d8dee4;
      --accent: #c93443;
      --accent-2: #2457a6;
      --ok: #18794e;
      --bad: #b42318;
      --soft: #eef1f4;
      --shadow: 0 1px 2px rgba(31, 35, 40, 0.05);
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #101214;
        --panel: #181b1f;
        --text: #e8eaed;
        --muted: #9aa3ad;
        --line: #30363d;
        --soft: #20242a;
        --shadow: none;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      letter-spacing: 0;
    }
    header {
      background: var(--panel);
      border-bottom: 1px solid var(--line);
      padding: 16px 22px 12px;
      position: sticky;
      top: 0;
      z-index: 5;
    }
    h1 { font-size: 20px; line-height: 1.2; margin: 0 0 10px; font-weight: 700; }
    .topline {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 18px;
      flex-wrap: wrap;
    }
    .status {
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      font-size: 13px;
    }
    .links {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      font-size: 13px;
    }
    .links a {
      color: var(--accent-2);
      text-decoration: none;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 5px 8px;
      background: var(--bg);
    }
    .tabs {
      display: flex;
      gap: 2px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
      padding: 0 22px;
    }
    .tab {
      appearance: none;
      border: 0;
      border-bottom: 2px solid transparent;
      background: transparent;
      color: var(--muted);
      padding: 12px 14px 10px;
      font: inherit;
      font-weight: 650;
      cursor: pointer;
    }
    .tab.active { color: var(--text); border-bottom-color: var(--accent); }
    main { padding: 18px 22px 36px; }
    .view { display: none; }
    .view.active { display: block; }
    .optimizer {
      display: grid;
      grid-template-columns: 360px minmax(0, 1fr);
      gap: 18px;
      align-items: start;
    }
    .panel {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 6px;
      box-shadow: var(--shadow);
    }
    .panel h2 {
      font-size: 15px;
      margin: 0;
      padding: 12px 14px;
      border-bottom: 1px solid var(--line);
    }
    form { padding: 14px; }
    .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .field { margin-bottom: 13px; min-width: 0; }
    label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 6px; }
    input, select {
      width: 100%;
      min-width: 0;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 9px 10px;
      background: var(--bg);
      color: var(--text);
      font: inherit;
    }
    .checks { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 6px; }
    .check { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--text); }
    .check input { width: auto; }
    .primary {
      width: 100%;
      border: 0;
      border-radius: 6px;
      padding: 11px 12px;
      background: var(--accent);
      color: #fff;
      font-weight: 700;
      cursor: pointer;
    }
    .secondary {
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 8px 10px;
      background: var(--panel);
      color: var(--text);
      cursor: pointer;
      font: inherit;
    }
    .summary {
      display: grid;
      grid-template-columns: repeat(4, minmax(130px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .metric {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 12px;
      box-shadow: var(--shadow);
    }
    .metric .value { font-size: 22px; line-height: 1.25; font-weight: 750; margin-top: 3px; }
    .table-wrap { overflow: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td {
      padding: 10px 12px;
      border-bottom: 1px solid var(--line);
      text-align: left;
      vertical-align: top;
      white-space: nowrap;
    }
    td.name { white-space: normal; min-width: 260px; }
    th {
      color: var(--muted);
      font-weight: 700;
      background: var(--soft);
      position: sticky;
      top: 0;
      z-index: 1;
    }
    tr:last-child td { border-bottom: 0; }
    .ok { color: var(--ok); font-weight: 700; }
    .bad { color: var(--bad); font-weight: 700; }
    .warn {
      color: var(--bad);
      border: 1px solid color-mix(in srgb, var(--bad) 35%, transparent);
      background: color-mix(in srgb, var(--bad) 8%, transparent);
      border-radius: 6px;
      padding: 10px 12px;
      margin-bottom: 12px;
      font-size: 13px;
    }
    .empty {
      color: var(--muted);
      padding: 22px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 6px;
    }
    .toolbar {
      display: grid;
      grid-template-columns: minmax(220px, 1.5fr) repeat(4, minmax(120px, 1fr)) auto;
      gap: 10px;
      align-items: end;
      margin-bottom: 12px;
    }
    .count { color: var(--muted); font-size: 13px; margin: 0 0 10px; }
    .subtle { color: var(--muted); font-size: 12px; }
    @media (max-width: 980px) {
      .optimizer { grid-template-columns: 1fr; }
      .summary { grid-template-columns: 1fr 1fr; }
      .toolbar { grid-template-columns: 1fr 1fr; }
    }
    @media (max-width: 620px) {
      header, main { padding-left: 14px; padding-right: 14px; }
      .tabs { padding: 0 14px; overflow-x: auto; }
      .summary, .grid2, .checks, .toolbar { grid-template-columns: 1fr; }
      th, td { padding: 9px 10px; }
    }
  </style>
</head>
<body>
  <header>
    <div class="topline">
      <div>
        <h1>招行理财分析</h1>
        <div class="status" id="statusLine"></div>
      </div>
      <div class="links" id="addressLinks"></div>
    </div>
  </header>
  <nav class="tabs" aria-label="views">
    <button class="tab active" data-tab="optimize">组合优化</button>
    <button class="tab" data-tab="products">全量产品</button>
  </nav>
  <main>
    <section class="view active" id="view-optimize">
      <div class="optimizer">
        <div class="panel">
          <h2>约束</h2>
          <form id="optimizeForm">
            <div class="field"><label>总金额</label><input name="total_amount" inputmode="decimal" value="500000"></div>
            <div class="grid2">
              <div class="field"><label>T+1 可用</label><input name="liquidity_1d" inputmode="decimal" value="100000"></div>
              <div class="field"><label>7天可用</label><input name="liquidity_7d" inputmode="decimal" value="0"></div>
              <div class="field"><label>30天可用</label><input name="liquidity_30d" inputmode="decimal" value="200000"></div>
              <div class="field"><label>90天可用</label><input name="liquidity_90d" inputmode="decimal" value="300000"></div>
            </div>
            <div class="grid2">
              <div class="field"><label>最多产品数</label><input name="max_products" inputmode="numeric" value="6"></div>
              <div class="field"><label>单产品上限 %</label><input name="max_product_pct" inputmode="decimal" value="30"></div>
              <div class="field"><label>最小投入</label><input name="min_allocation" inputmode="decimal" value="1000"></div>
              <div class="field"><label>风险上限</label><select name="max_risk"><option>R1</option><option selected>R2</option><option>R3</option></select></div>
            </div>
            <div class="grid2">
              <div class="field"><label>最大回撤 %</label><input name="max_drawdown_pct" inputmode="decimal"></div>
              <div class="field"><label>年化波动 %</label><input name="max_volatility_pct" inputmode="decimal"></div>
            </div>
            <div class="field">
              <label class="check"><input type="checkbox" name="use_pareto_frontier" checked> Pareto 前沿</label>
            </div>
            <div class="field">
              <label>周期</label>
              <div class="checks" id="bucketChecks"></div>
            </div>
            <button class="primary" type="submit">求解</button>
          </form>
        </div>
        <div id="optimizerResult"><div class="empty">尚未求解。</div></div>
      </div>
    </section>
    <section class="view" id="view-products">
      <div class="toolbar">
        <div class="field"><label>搜索</label><input id="productSearch" placeholder="代码、名称、发行方"></div>
        <div class="field"><label>周期</label><select id="bucketFilter"><option value="">全部</option></select></div>
        <div class="field"><label>风险</label><select id="riskFilter"><option value="">全部</option><option>R1</option><option>R2</option><option>R3</option></select></div>
        <div class="field"><label>排序字段</label><select id="sortField"></select></div>
        <div class="field"><label>方向</label><select id="sortDirection"><option value="desc">降序</option><option value="asc">升序</option></select></div>
        <button class="secondary" id="reloadProducts" type="button">刷新</button>
      </div>
      <p class="count" id="productCount"></p>
      <div class="panel table-wrap">
        <table>
          <thead>
            <tr>
              <th>产品</th><th>周期</th><th>风险</th><th>评分</th><th>预期年化</th>
              <th>近6月</th><th>回撤/波动</th><th>净值点</th><th>额度</th><th>申赎规则</th>
            </tr>
          </thead>
          <tbody id="productRows"></tbody>
        </table>
      </div>
    </section>
  </main>
  <script>
    const initialStatus = __STATUS_JSON__;
    const buckets = __BUCKETS_JSON__;
    let products = [];
    const sortFields = [
      ["total_score", "总分"],
      ["blended_annualized", "预期年化"],
      ["six_month_annualized", "近6月"],
      ["max_drawdown_pct", "最大回撤"],
      ["annualized_vol_pct", "年化波动"],
      ["nav_points", "净值点"],
      ["lock_days", "锁定天数"],
      ["quota_amount", "剩余额度"]
    ];

    document.querySelectorAll(".tab").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((tab) => tab.classList.remove("active"));
        document.querySelectorAll(".view").forEach((view) => view.classList.remove("active"));
        button.classList.add("active");
        document.getElementById(`view-${button.dataset.tab}`).classList.add("active");
      });
    });

    function init() {
      renderStatus(initialStatus);
      renderBuckets();
      renderSortFields();
      bindOptimizer();
      bindProducts();
      loadProducts();
    }

    function renderStatus(status) {
      const latest = status.latest_run?.ended_at || "-";
      document.getElementById("statusLine").innerHTML = [
        `产品 ${status.products}`,
        `公开可买 ${status.public_buyable_estimate}`,
        `净值点 ${status.nav_points}`,
        `最近抓取 ${escapeHtml(latest)}`
      ].map((item) => `<span>${item}</span>`).join("");
      const links = [];
      if (status.urls?.local) links.push(`<a href="${status.urls.local}">本机 ${status.urls.local}</a>`);
      if (status.urls?.tailscale) links.push(`<a href="${status.urls.tailscale}">Tailscale ${status.urls.tailscale}</a>`);
      document.getElementById("addressLinks").innerHTML = links.join("");
    }

    function renderBuckets() {
      document.getElementById("bucketChecks").innerHTML = buckets.map((bucket) =>
        `<label class="check"><input type="checkbox" name="allowed_buckets" value="${escapeHtml(bucket)}" checked> ${escapeHtml(bucket)}</label>`
      ).join("");
      const filter = document.getElementById("bucketFilter");
      buckets.forEach((bucket) => {
        const option = document.createElement("option");
        option.value = bucket;
        option.textContent = bucket;
        filter.appendChild(option);
      });
    }

    function renderSortFields() {
      const select = document.getElementById("sortField");
      sortFields.forEach(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        select.appendChild(option);
      });
    }

    function bindOptimizer() {
      document.getElementById("optimizeForm").addEventListener("submit", async (event) => {
        event.preventDefault();
        const target = document.getElementById("optimizerResult");
        target.innerHTML = `<div class="empty">求解中...</div>`;
        const payload = formPayload(new FormData(event.currentTarget));
        try {
          const response = await fetch("/api/optimize", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(payload)
          });
          const data = await response.json();
          if (!response.ok) throw new Error(data.error || "求解失败");
          target.innerHTML = renderOptimization(data);
        } catch (error) {
          target.innerHTML = `<div class="warn">${escapeHtml(error.message)}</div>`;
        }
      });
    }

    function bindProducts() {
      ["productSearch", "bucketFilter", "riskFilter", "sortField", "sortDirection"].forEach((id) => {
        document.getElementById(id).addEventListener("input", renderProducts);
      });
      document.getElementById("reloadProducts").addEventListener("click", loadProducts);
    }

    async function loadProducts() {
      document.getElementById("productRows").innerHTML = `<tr><td class="subtle" colspan="10">加载中...</td></tr>`;
      const response = await fetch("/api/products");
      const data = await response.json();
      products = data.products || [];
      renderProducts();
    }

    function formPayload(form) {
      const payload = {};
      for (const [key, value] of form.entries()) {
        if (key === "allowed_buckets") continue;
        payload[key] = value;
      }
      payload.allowed_buckets = form.getAll("allowed_buckets");
      payload.use_pareto_frontier = form.get("use_pareto_frontier") === "on";
      return payload;
    }

    function renderOptimization(data) {
      const warnings = (data.warnings || []).map((item) => `<div class="warn">${escapeHtml(item)}</div>`).join("");
      const constraints = data.constraints.map((item) => `
        <tr>
          <td>${escapeHtml(item.name)}</td>
          <td>${formatMoney(item.required)}</td>
          <td>${formatMoney(item.available)}</td>
          <td class="${item.ok ? "ok" : "bad"}">${item.ok ? "满足" : "未满足"}</td>
        </tr>
      `).join("");
      const rows = data.allocations.map((line) => `
        <tr>
          <td class="name"><strong>${escapeHtml(line.product_code)}</strong><br>${escapeHtml(line.name)}</td>
          <td>${escapeHtml(line.bucket)}<br><span class="subtle">${escapeHtml(line.term)}</span></td>
          <td>${formatMoney(line.amount)}<br><span class="subtle">${formatPct(line.weight_pct)}</span></td>
          <td>${formatPct(line.expected_return_pct)}<br><span class="subtle">${formatMoney(line.expected_income)}</span></td>
          <td>${formatPct(line.max_drawdown_pct)}<br><span class="subtle">${formatPct(line.volatility_pct)}</span></td>
          <td>${line.lock_days}</td>
          <td>${line.nav_points}</td>
          <td>${escapeHtml(line.remaining_quota_text || "-")}<br><span class="subtle">${escapeHtml(line.manager || "-")}</span></td>
        </tr>
      `).join("");
      return `
        ${warnings}
        <div class="summary">
          <div class="metric"><label>已分配</label><div class="value">${formatMoney(data.allocated_amount)}</div></div>
          <div class="metric"><label>预期年化</label><div class="value">${formatPct(data.expected_return_pct)}</div></div>
          <div class="metric"><label>预期年收益</label><div class="value">${formatMoney(data.expected_annual_income)}</div></div>
          <div class="metric"><label>候选产品</label><div class="value">${data.candidate_count}</div></div>
        </div>
        <div class="panel table-wrap" style="margin-bottom:16px">
          <h2>约束检查</h2>
          <table><thead><tr><th>约束</th><th>要求</th><th>当前</th><th>状态</th></tr></thead><tbody>${constraints}</tbody></table>
        </div>
        <div class="panel table-wrap">
          <h2>组合明细 <span class="subtle">${escapeHtml(data.method)}</span></h2>
          <table><thead><tr><th>产品</th><th>周期</th><th>金额</th><th>收益</th><th>回撤/波动</th><th>锁定天</th><th>净值点</th><th>额度/发行方</th></tr></thead><tbody>${rows}</tbody></table>
        </div>
      `;
    }

    function renderProducts() {
      const search = document.getElementById("productSearch").value.trim().toLowerCase();
      const bucket = document.getElementById("bucketFilter").value;
      const risk = document.getElementById("riskFilter").value;
      const sortField = document.getElementById("sortField").value || "total_score";
      const direction = document.getElementById("sortDirection").value === "asc" ? 1 : -1;
      let rows = products.filter((item) => {
        const text = `${item.product_code} ${item.saa_code} ${item.name} ${item.manager}`.toLowerCase();
        return (!search || text.includes(search)) &&
          (!bucket || item.bucket === bucket) &&
          (!risk || String(item.risk_level || "").startsWith(risk));
      });
      rows.sort((a, b) => compareValues(a[sortField], b[sortField]) * direction);
      document.getElementById("productCount").textContent = `${rows.length} / ${products.length}`;
      document.getElementById("productRows").innerHTML = rows.map((item) => `
        <tr>
          <td class="name"><strong>${escapeHtml(item.product_code)}</strong><br>${escapeHtml(item.name)}<br><span class="subtle">${escapeHtml(item.manager || "-")}</span></td>
          <td>${escapeHtml(item.bucket)}<br><span class="subtle">${escapeHtml(item.term)}</span></td>
          <td>${escapeHtml(item.risk_level)}</td>
          <td>${formatNumber(item.total_score, 2)}<br><span class="subtle">${formatNumber(item.stability_score, 2)}</span></td>
          <td>${formatPct(item.blended_annualized)}</td>
          <td>${formatPct(item.six_month_annualized)}</td>
          <td>${formatPct(item.max_drawdown_pct)}<br><span class="subtle">${formatPct(item.annualized_vol_pct)}</span></td>
          <td>${item.nav_points}<br><span class="subtle">${escapeHtml(item.first_nav_date)} - ${escapeHtml(item.last_nav_date)}</span></td>
          <td>${escapeHtml(item.remaining_quota_text || "-")}</td>
          <td class="name">${escapeHtml(item.buy_time_rule || "-")}<br><span class="subtle">${escapeHtml(item.redeem_way_rule || "")}</span></td>
        </tr>
      `).join("");
    }

    function compareValues(a, b) {
      const na = numeric(a);
      const nb = numeric(b);
      if (Number.isFinite(na) || Number.isFinite(nb)) return na - nb;
      return String(a || "").localeCompare(String(b || ""), "zh-CN");
    }

    function numeric(value) {
      if (value === null || value === undefined || value === "") return Number.NEGATIVE_INFINITY;
      const parsed = Number(String(value).replace(/,/g, ""));
      return Number.isFinite(parsed) ? parsed : Number.NEGATIVE_INFINITY;
    }

    function formatMoney(value) {
      const number = Number(value || 0);
      return number.toLocaleString("zh-CN", {maximumFractionDigits: 2, minimumFractionDigits: 2});
    }

    function formatPct(value) {
      if (value === null || value === undefined || value === "") return "-";
      return `${formatNumber(value, 4)}%`;
    }

    function formatNumber(value, digits) {
      const number = Number(value);
      if (!Number.isFinite(number)) return "-";
      return number.toFixed(digits);
    }

    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      }[char]));
    }

    init();
  </script>
</body>
</html>"""


if __name__ == "__main__":
    raise SystemExit(main())
