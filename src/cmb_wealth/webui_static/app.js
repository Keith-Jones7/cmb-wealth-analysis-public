(() => {
  "use strict";

  const root = document.documentElement;
  const PAGE_SIZE = 40;
  const defaultLiquidityConstraints = [
    { days: 1, amount: 100000 },
    { days: 30, amount: 200000 },
    { days: 90, amount: 300000 },
  ];
  const sortFields = [
    ["total_score", "综合评分"],
    ["blended_annualized", "预期年化"],
    ["six_month_annualized", "近 6 月"],
    ["max_drawdown_pct", "最大回撤"],
    ["annualized_vol_pct", "年化波动"],
    ["nav_points", "净值观测"],
    ["lock_days", "资金可用天数"],
    ["quota_amount", "剩余额度"],
  ];

  let products = [];
  let productsTotal = 0;
  let productsLoaded = false;
  let productsLoadPromise = null;
  let productsRequestSequence = 0;
  let productSearchTimer = null;

  const byId = (id) => document.getElementById(id);

  function setText(id, value) {
    const element = byId(id);
    if (element) element.textContent = String(value ?? "—");
  }

  async function requestJson(url, options = {}, timeoutMs = 15000) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(url, {
        credentials: "same-origin",
        ...options,
        headers: {
          Accept: "application/json",
          ...(options.headers || {}),
        },
        signal: controller.signal,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      return payload;
    } finally {
      window.clearTimeout(timeout);
    }
  }

  function formatCount(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number.toLocaleString("zh-CN") : "—";
  }

  function formatShortTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value || "—";
    const now = new Date();
    const sameDay =
      date.getFullYear() === now.getFullYear() &&
      date.getMonth() === now.getMonth() &&
      date.getDate() === now.getDate();
    const time = new Intl.DateTimeFormat("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(date);
    if (sameDay) return `今天 ${time}`;
    const day = new Intl.DateTimeFormat("zh-CN", {
      month: "numeric",
      day: "numeric",
    }).format(date);
    return `${day} ${time}`;
  }

  function fetchState(status) {
    const value = String(status || "").toLowerCase();
    if (["ok", "success", "complete", "completed"].includes(value)) {
      return { label: "完成", tone: "success" };
    }
    if (["running", "pending"].includes(value)) {
      return { label: "进行中", tone: "warning" };
    }
    if (["error", "failed", "failure"].includes(value)) {
      return { label: "失败", tone: "danger" };
    }
    return { label: value || "未知", tone: "warning" };
  }

  function renderStatus(status) {
    setText("hero-products", formatCount(status.products));
    setText("buyable-products", formatCount(status.public_buyable_estimate));
    setText("nav-points", formatCount(status.nav_points));
    const latest = status.latest_run || {};
    const latestTime = latest.ended_at || latest.started_at;
    const imported = latest.product_count ? ` · ${formatCount(latest.product_count)} 款入库` : "";
    setText(
      "latest-run-copy",
      latestTime ? `最近抓取 ${formatShortTime(latestTime)}${imported}` : "暂无抓取记录",
    );
    const state = fetchState(latest.status);
    setText("fetch-status", state.label);
    const dot = byId("fetch-status-dot");
    if (dot) dot.className = `status-dot ${state.tone}`;
    renderBuckets(status.buckets || []);
  }

  function renderBuckets(buckets) {
    const checks = byId("bucket-checks");
    const filter = byId("bucket-filter");
    if (!checks || !filter || checks.childElementCount) return;
    checks.innerHTML = buckets
      .map(
        (bucket) => `
          <label class="bucket-check">
            <input type="checkbox" name="allowed_buckets" value="${escapeHtml(bucket)}" checked />
            <span>${escapeHtml(bucket)}</span>
          </label>`,
      )
      .join("");
    buckets.forEach((bucket) => {
      const option = document.createElement("option");
      option.value = bucket;
      option.textContent = bucket;
      filter.appendChild(option);
    });
  }

  function renderLiquidityDefaults() {
    const target = byId("liquidity-constraints");
    if (!target || target.childElementCount) return;
    defaultLiquidityConstraints.forEach((item) => addLiquidityRow(item.days, item.amount));
  }

  function addLiquidityRow(days = "", amount = "") {
    const target = byId("liquidity-constraints");
    if (!target) return;
    const row = document.createElement("div");
    row.className = "liquidity-row";
    row.innerHTML = `
      <input
        name="liquidity_days"
        type="number"
        inputmode="numeric"
        min="1"
        step="1"
        aria-label="可用资金天数"
        placeholder="天数"
        value="${escapeHtml(days)}"
      />
      <input
        name="liquidity_amount"
        type="number"
        inputmode="decimal"
        min="0"
        step="1000"
        aria-label="可用资金金额"
        placeholder="金额"
        value="${escapeHtml(amount)}"
      />
      <button class="remove-constraint" type="button" aria-label="删除这条可用资金约束">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"></path></svg>
      </button>`;
    row.querySelector(".remove-constraint")?.addEventListener("click", () => row.remove());
    target.appendChild(row);
  }

  function focusLastLiquidityRow() {
    const rows = document.querySelectorAll(".liquidity-row");
    const row = rows[rows.length - 1];
    if (!row) return;
    const inputs = [...row.querySelectorAll("input")];
    (inputs.find((input) => !input.value) || inputs[0])?.focus();
  }

  function bindLiquidityControls() {
    byId("add-liquidity-constraint")?.addEventListener("click", () => {
      addLiquidityRow();
      focusLastLiquidityRow();
    });
    document.querySelectorAll("[data-add-liquidity-days]").forEach((button) => {
      button.addEventListener("click", () => {
        addLiquidityRow(button.dataset.addLiquidityDays || "");
        focusLastLiquidityRow();
      });
    });
  }

  function renderSortFields() {
    const select = byId("sort-field");
    if (!select || select.childElementCount) return;
    sortFields.forEach(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      select.appendChild(option);
    });
  }

  function currentView() {
    return document.querySelector('[data-view][aria-pressed="true"]')?.dataset.view || "optimizer";
  }

  function bindViewControls() {
    document.querySelectorAll("[data-view]").forEach((button) => {
      button.addEventListener("click", () => {
        const view = button.dataset.view || "optimizer";
        const url = new URL(window.location.href);
        if (view === "products") url.searchParams.set("view", "products");
        else url.searchParams.delete("view");
        window.history.replaceState({}, "", url);
        if (view === "products") void loadProducts();
      });
    });
  }

  function activateInitialView() {
    const requested = new URLSearchParams(window.location.search).get("view");
    if (requested !== "products") return false;
    document.querySelector('[data-view="products"]')?.click();
    return true;
  }

  function formPayload(form) {
    const data = new FormData(form);
    const payload = {};
    for (const [key, value] of data.entries()) {
      if (["allowed_buckets", "liquidity_days", "liquidity_amount"].includes(key)) continue;
      // Use fractions so 1% reaches the API as 0.01 and 100% reaches it as 1.
      payload[key] = key === "max_product_pct" && value !== "" ? Number(value) / 100 : value;
    }
    payload.allowed_buckets = data.getAll("allowed_buckets");
    payload.liquidity_constraints = collectLiquidityConstraints(data);
    payload.use_pareto_frontier = data.get("use_pareto_frontier") === "on";
    return payload;
  }

  function collectLiquidityConstraints(data) {
    const days = data.getAll("liquidity_days");
    const amounts = data.getAll("liquidity_amount");
    return days
      .map((day, index) => ({
        days: String(day || "").trim(),
        amount: String(amounts[index] || "").trim(),
      }))
      .filter((item) => item.days || item.amount);
  }

  function bindOptimizer() {
    const form = byId("optimize-form");
    if (!form) return;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      const button = byId("optimize-button");
      const status = byId("optimizer-status");
      const idleLabel = button?.textContent || "求解组合";
      if (button) {
        button.disabled = true;
        button.setAttribute("aria-busy", "true");
        button.textContent = button.dataset.loadingLabel || "求解中…";
      }
      if (status) {
        status.textContent = "正在读取评分结果并求解…";
        status.classList.remove("error");
      }
      try {
        const data = await requestJson(
          "/api/optimize",
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-PUI-Request": "1",
            },
            body: JSON.stringify(formPayload(form)),
          },
          30000,
        );
        renderOptimization(data);
        if (status) status.textContent = "求解完成";
      } catch (error) {
        if (status) {
          status.textContent = `求解失败：${String(error.message || error)}`;
          status.classList.add("error");
        }
        const target = byId("optimizer-result");
        if (target) {
          target.innerHTML = `<div class="notice error" role="alert" data-pui-material="content-grouped"><p>${escapeHtml(error.message || error)}</p></div>`;
        }
      } finally {
        if (button) {
          button.disabled = false;
          button.removeAttribute("aria-busy");
          button.textContent = idleLabel;
        }
      }
    });
  }

  function renderOptimization(data) {
    const target = byId("optimizer-result");
    if (!target) return;
    const warnings = (data.warnings || [])
      .map(
        (warning) => `<div class="notice warning" data-pui-material="content-grouped"><p>${escapeHtml(warning)}</p></div>`,
      )
      .join("");
    const constraints = (data.constraints || [])
      .map(
        (item) => `
          <div class="list-row constraint-row">
            <div class="row-main">
              <p class="row-title">${escapeHtml(item.name)}</p>
              <p class="row-subtitle">要求 ${formatConstraintValue(item, item.required)} · 当前 ${formatConstraintValue(item, item.available)}</p>
            </div>
            <div class="row-trailing">
              <span class="constraint-state">
                <span class="status-dot ${item.ok ? "success" : "danger"}" aria-hidden="true"></span>
                ${item.ok ? "满足" : "未满足"}
              </span>
            </div>
          </div>`,
      )
      .join("");
    const allocations = (data.allocations || [])
      .map(
        (line) => `
          <article class="list-row allocation-row" data-pui-stack="mobile">
            <div class="row-main">
              <div class="row-title-line">
                <p class="row-title">${escapeHtml(line.name)}</p>
                <span class="context-tag ${riskTone(line.risk_level)}">${escapeHtml(line.risk_level || "未标注")}</span>
              </div>
              <p class="row-subtitle">${escapeHtml(line.manager || "发行方未知")} · ${escapeHtml(line.product_code)}</p>
              <div class="row-meta">
                <span>${escapeHtml(line.bucket || "周期未知")}</span>
                <span>${escapeHtml(line.term || "期限未知")}</span>
                <span>${formatCount(line.nav_points)} 条净值</span>
                <span>额度 ${escapeHtml(quotaLabel(line))}</span>
              </div>
            </div>
            <div class="row-trailing">
              <div>
                <div class="allocation-value">${formatMoney(line.amount)}</div>
                <span class="subtle">占比 ${formatPct(line.weight_pct)}</span>
                <span class="subtle">年化 ${formatPct(line.expected_return_pct)}</span>
              </div>
            </div>
          </article>`,
      )
      .join("");

    target.innerHTML = `
      <div class="result-stack">
        <section class="result-summary" data-pui-material="content-grouped">
          <div class="result-summary-main">
            <div><p class="eyebrow">求解结果</p><h2>建议分配</h2></div>
            <span class="result-method">${escapeHtml(formatMethod(data.method))}</span>
          </div>
          <div class="result-metrics">
            <div class="result-metric"><span>已分配</span><strong>${formatMoney(data.allocated_amount)}</strong></div>
            <div class="result-metric"><span>预期年化</span><strong>${formatPct(data.expected_return_pct)}</strong></div>
            <div class="result-metric"><span>预期年收益</span><strong>${formatMoney(data.expected_annual_income)}</strong></div>
            <div class="result-metric"><span>候选产品</span><strong>${formatCount(data.candidate_count)}</strong></div>
          </div>
        </section>
        ${warnings ? `<div class="warning-stack">${warnings}</div>` : ""}
        <section aria-labelledby="constraints-heading">
          <div class="section-heading-row"><h2 class="section-heading" id="constraints-heading">约束检查</h2></div>
          <div class="grouped-section" data-pui-material="content-grouped">
            ${constraints || '<div class="empty-state"><p>暂无约束结果。</p></div>'}
          </div>
        </section>
        <section aria-labelledby="allocations-heading">
          <div class="section-heading-row">
            <h2 class="section-heading" id="allocations-heading">组合明细</h2>
            <span class="section-note numeric">${formatCount((data.allocations || []).length)}</span>
          </div>
          <div class="grouped-section" data-pui-material="content-grouped">
            ${allocations || '<div class="empty-state"><p>没有找到满足条件的组合。</p></div>'}
          </div>
        </section>
      </div>`;
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
  }

  function formatMethod(value) {
    const method = String(value || "");
    if (method.startsWith("or_tools_mip")) return "OR-Tools 整数规划";
    if (method.startsWith("greedy")) return "贪心回退方案";
    return "本地求解";
  }

  function bindProducts() {
    byId("product-search")?.addEventListener("input", () => {
      window.clearTimeout(productSearchTimer);
      productSearchTimer = window.setTimeout(() => void loadProducts({ force: true }), 250);
    });
    ["bucket-filter", "risk-filter", "sort-field", "sort-direction"].forEach((id) => {
      byId(id)?.addEventListener("change", () => void loadProducts({ force: true }));
    });
    byId("reload-products")?.addEventListener("click", () => void loadProducts({ force: true }));
    byId("load-more-products")?.addEventListener("click", () => void loadProducts({ append: true }));
  }

  function productQuery({ offset = 0 } = {}) {
    const params = new URLSearchParams({
      direction: byId("sort-direction")?.value || "desc",
      limit: String(PAGE_SIZE),
      offset: String(offset),
      sort: byId("sort-field")?.value || "total_score",
    });
    const search = String(byId("product-search")?.value || "").trim();
    const bucket = byId("bucket-filter")?.value || "";
    const risk = byId("risk-filter")?.value || "";
    if (search) params.set("search", search);
    if (bucket) params.set("bucket", bucket);
    if (risk) params.set("risk", risk);
    return params;
  }

  async function loadProducts({ append = false, force = false } = {}) {
    if (productsLoaded && !force && !append) return;
    const requestSequence = ++productsRequestSequence;
    const offset = append ? products.length : 0;
    const loadMoreButton = byId("load-more-products");
    if (loadMoreButton) loadMoreButton.disabled = true;
    productsLoadPromise = (async () => {
      const rows = byId("product-rows");
      if (rows && !append) {
        rows.innerHTML = '<div class="list-row"><div class="row-main"><p class="row-subtitle">正在读取评分结果…</p></div></div>';
      }
      try {
        const payload = await requestJson(`/api/products?${productQuery({ offset })}`, {}, 20000);
        if (requestSequence !== productsRequestSequence) return;
        const nextProducts = Array.isArray(payload.products) ? payload.products : [];
        products = append ? [...products, ...nextProducts] : nextProducts;
        productsTotal = Number(payload.count) || 0;
        productsLoaded = true;
        renderProducts();
      } catch (error) {
        if (requestSequence !== productsRequestSequence) return;
        if (rows) {
          rows.innerHTML = `<div class="empty-state"><h2>无法读取产品</h2><p>${escapeHtml(error.message || error)}</p><button class="secondary-button" type="button" data-retry-products>重试</button></div>`;
          rows.querySelector("[data-retry-products]")?.addEventListener("click", () => void loadProducts({ force: true }));
        }
      } finally {
        if (requestSequence === productsRequestSequence) {
          if (loadMoreButton) loadMoreButton.disabled = false;
          productsLoadPromise = null;
        }
      }
    })();
    return productsLoadPromise;
  }

  function renderProducts() {
    if (!productsLoaded) return;
    setText("product-count", `${formatCount(products.length)} / ${formatCount(productsTotal)}`);
    const rows = byId("product-rows");
    if (rows) {
      rows.innerHTML = products.length
        ? products.map(renderProductRow).join("")
        : '<div class="empty-state"><h2>没有匹配产品</h2><p>调整搜索、周期或风险条件后重试。</p></div>';
    }
    byId("load-more-wrap")?.classList.toggle("hidden", products.length >= productsTotal);
  }

  function renderProductRow(item) {
    const buyRule = String(item.buy_time_rule || "").trim();
    const redeemRule = String(item.redeem_way_rule || "").trim();
    const rules = buyRule || redeemRule
      ? `<details class="product-details"><summary>交易规则</summary><div class="product-rules">${
          buyRule ? `<p>申购：${escapeHtml(buyRule)}</p>` : ""
        }${redeemRule ? `<p>赎回：${escapeHtml(redeemRule)}</p>` : ""}</div></details>`
      : "";
    return `
      <article class="list-row product-row" data-pui-stack="mobile">
        <div class="row-main">
          <div class="row-title-line">
            <p class="row-title">${escapeHtml(item.name || "未命名产品")}</p>
            <span class="context-tag ${riskTone(item.risk_level)}">${escapeHtml(item.risk_level || "未标注")}</span>
          </div>
          <p class="row-subtitle">${escapeHtml(item.manager || "发行方未知")} · ${escapeHtml(item.product_code || "代码未知")}</p>
          <div class="row-meta">
            <span>${escapeHtml(item.bucket || "周期未知")}</span>
            <span>${escapeHtml(item.term || "期限未知")}</span>
            <span>${formatCount(item.nav_points || 0)} 条净值</span>
            <span>额度 ${escapeHtml(item.remaining_quota_text || "未公开")}</span>
          </div>
          ${rules}
        </div>
        <div class="row-trailing">
          <div>
            <div class="product-return">${formatPct(item.blended_annualized)}</div>
            <span class="subtle">评分 ${formatNumber(item.total_score, 1)}</span>
            <span class="subtle">回撤 ${formatPct(item.max_drawdown_pct)}</span>
          </div>
        </div>
      </article>`;
  }

  function riskTone(value) {
    const risk = String(value || "");
    if (risk.startsWith("R1")) return "teal";
    if (risk.startsWith("R3")) return "purple";
    return "blue";
  }

  function quotaLabel(item) {
    if (item.remaining_quota_text) return item.remaining_quota_text;
    const quota = Number(item.quota_amount);
    if (Number.isFinite(quota) && quota > 0) return `手动额度 ${formatMoney(quota)}`;
    return "未公开";
  }

  function formatMoney(value) {
    const number = Number(value || 0);
    return `¥${number.toLocaleString("zh-CN", {
      maximumFractionDigits: 2,
      minimumFractionDigits: 2,
    })}`;
  }

  function formatConstraintValue(item, value) {
    if (item.unit === "count") return `${formatNumber(value, 0)} 款`;
    return formatMoney(value);
  }

  function formatPct(value) {
    if (value === null || value === undefined || value === "") return "—";
    return `${formatNumber(value, 2)}%`;
  }

  function formatNumber(value, digits) {
    const number = Number(value);
    return Number.isFinite(number) ? number.toFixed(digits) : "—";
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[character],
    );
  }

  async function loadInitialData() {
    const loading = byId("loading-state");
    const content = byId("app-content");
    const error = byId("error-state");
    try {
      const status = await requestJson("/api/status");
      renderStatus(status);
      loading?.classList.add("hidden");
      error?.classList.add("hidden");
      content?.classList.remove("hidden");
      const activatedProductsView = activateInitialView();
      if (activatedProductsView) await productsLoadPromise;
      else if (currentView() === "products") await loadProducts();
    } catch (caught) {
      loading?.classList.add("hidden");
      content?.classList.add("hidden");
      error?.classList.remove("hidden");
      setText("error-detail", `无法读取状态：${String(caught.message || caught)}`);
    } finally {
      root.dataset.ready = "true";
    }
  }

  renderLiquidityDefaults();
  renderSortFields();
  bindLiquidityControls();
  bindViewControls();
  bindOptimizer();
  bindProducts();
  byId("retry-button")?.addEventListener("click", () => void loadInitialData());
  void loadInitialData();
})();
