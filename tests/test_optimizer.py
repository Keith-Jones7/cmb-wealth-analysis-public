from __future__ import annotations

import sqlite3

import pytest

from cmb_wealth import optimizer
from cmb_wealth.optimizer import (
    Allocation,
    Candidate,
    OptimizeRequest,
    OptimizeResult,
    greedy_allocate,
    load_candidates,
    normalize_quota_overrides,
    parse_quota_amount,
)
from cmb_wealth.scoring import ScoredProduct


def scored_product(
    code: str,
    *,
    quota_text: str = "剩余额度 1万 元",
    risk_level: str = "R2",
    bucket: str = "30天",
    lock_days: int = 30,
    expected_return: float = 3.0,
    score: float = 80.0,
) -> ScoredProduct:
    return ScoredProduct(
        product_code=code,
        saa_code=f"SAA{code}",
        name=f"产品{code}",
        risk_level=risk_level,
        currency="元",
        term=f"持有{lock_days}天",
        bucket=bucket,
        lock_days=lock_days,
        maturity_like=False,
        remaining_quota_text=quota_text,
        buy_time_rule="工作日可买",
        redeem_way_rule="到期赎回",
        pay_time_rule="T+1到账",
        buy_fee_rule="不收取",
        redeem_fee_rule="不收取",
        nav_points=120,
        first_nav_date="2026-01-01",
        last_nav_date="2026-07-01",
        max_drawdown_pct=1.2,
        annualized_vol_pct=2.5,
        negative_day_ratio=0.1,
        blended_annualized=expected_return,
        one_month_annualized=expected_return,
        three_month_annualized=expected_return,
        six_month_annualized=expected_return,
        since_annualized=expected_return,
        ytd_annualized=expected_return,
        return_score=10.0,
        stability_score=8.0,
        data_score=7.0,
        liquidity_score=6.0,
        fee_score=5.0,
        total_score=score,
    )


def memory_conn_with_managers(*codes: str) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("create table products(product_code text, saa_code text, manager text)")
    for code in codes:
        conn.execute(
            "insert into products(product_code, saa_code, manager) values (?, ?, ?)",
            (code, f"SAA{code}", f"管理人{code}"),
        )
    conn.commit()
    return conn


def candidate(
    code: str,
    *,
    expected_return: float,
    quota_amount: float | None,
    lock_days: int = 30,
) -> Candidate:
    return Candidate(
        product_code=code,
        saa_code=f"SAA{code}",
        name=f"产品{code}",
        bucket="30天" if lock_days <= 30 else "90天",
        lock_days=lock_days,
        risk_level="R2",
        manager=f"管理人{code}",
        term=f"持有{lock_days}天",
        expected_return_pct=expected_return,
        score=expected_return * 10,
        max_drawdown_pct=1.0,
        volatility_pct=2.0,
        nav_points=120,
        remaining_quota_text="剩余额度 1万 元",
        quota_amount=quota_amount,
        buy_time_rule="工作日可买",
        redeem_way_rule="到期赎回",
        pay_time_rule="T+1到账",
        is_pareto_frontier=True,
    )


def test_parse_quota_amount_handles_units_and_unparseable_text():
    assert parse_quota_amount("产品剩余额度 1.2亿 元") == 120_000_000
    assert parse_quota_amount("剩余额度 3000万") == 30_000_000
    assert parse_quota_amount("剩余额度 12,345.67元") == 12_345.67
    assert parse_quota_amount("暂无额度") is None
    assert parse_quota_amount("") is None


def test_normalize_quota_overrides_accepts_dict_and_chinese_units():
    assert normalize_quota_overrides({"abc123": "2万"}) == {"ABC123": 20_000}
    assert normalize_quota_overrides("abc123=1.5亿\nDEF456：3000万") == {
        "ABC123": 150_000_000,
        "DEF456": 30_000_000,
    }


def test_load_candidates_excludes_unparseable_or_too_small_quota_and_warns(monkeypatch):
    products = [
        scored_product("GOOD", quota_text="剩余额度 1.2亿 元", expected_return=3.2),
        scored_product("MISS", quota_text="暂未披露额度", expected_return=4.0),
        scored_product("TINY", quota_text="剩余额度 500元", expected_return=5.0),
        scored_product("RISK", quota_text="剩余额度 1万 元", risk_level="R3", expected_return=6.0),
    ]
    monkeypatch.setattr(optimizer, "score_products", lambda conn, **kwargs: products)
    conn = memory_conn_with_managers("GOOD", "MISS", "TINY", "RISK")
    warnings: list[str] = []

    candidates = load_candidates(
        conn,
        OptimizeRequest(total_amount=100_000, min_allocation=1_000, use_pareto_frontier=False),
        warnings,
    )

    assert [item.product_code for item in candidates] == ["GOOD"]
    assert candidates[0].quota_amount == 120_000_000
    assert candidates[0].manager == "管理人GOOD"
    assert warnings == ["有 1 个候选产品未获取到可解析的剩余额度，已按额度 0 处理并从求解中排除"]


def test_load_candidates_quota_override_reenables_unparseable_quota(monkeypatch):
    products = [scored_product("MISS", quota_text="暂未披露额度", expected_return=4.0)]
    monkeypatch.setattr(optimizer, "score_products", lambda conn, **kwargs: products)
    conn = memory_conn_with_managers("MISS")
    warnings: list[str] = []

    candidates = load_candidates(
        conn,
        OptimizeRequest(
            total_amount=100_000,
            min_allocation=1_000,
            use_pareto_frontier=False,
            quota_overrides={"MISS": 30_000_000},
        ),
        warnings,
    )

    assert [item.product_code for item in candidates] == ["MISS"]
    assert candidates[0].quota_amount == 30_000_000
    assert warnings == []


def test_greedy_allocate_caps_each_product_by_remaining_quota_before_total_cap():
    request = OptimizeRequest(
        total_amount=10_000,
        max_product_pct=0.60,
        max_products=3,
        min_allocation=1_000,
        use_pareto_frontier=False,
    )
    warnings: list[str] = []
    allocations = greedy_allocate(
        [
            candidate("HIGH", expected_return=10.0, quota_amount=2_500),
            candidate("LOW", expected_return=5.0, quota_amount=10_000),
        ],
        request,
        warnings,
    )

    by_code = {line.candidate.product_code: line.amount for line in allocations}
    assert by_code == {"HIGH": 2_500, "LOW": 6_000}
    assert warnings == []


def test_optimize_result_to_dict_schema_and_constraint_flags():
    request = OptimizeRequest(
        total_amount=10_000,
        liquidity_constraints=((30, 3_000), (90, 8_000)),
        max_products=2,
        min_allocation=1_000,
    )
    result = OptimizeResult(
        request=request,
        candidate_count=2,
        method="characterization",
        allocations=[
            Allocation(candidate("A", expected_return=3.0, quota_amount=10_000, lock_days=30), 4_000),
            Allocation(candidate("B", expected_return=4.0, quota_amount=10_000, lock_days=90), 5_000),
        ],
        warnings=["fixture warning"],
    )

    payload = result.to_dict()

    assert payload["method"] == "characterization"
    assert payload["allocated_amount"] == 9_000
    assert payload["unallocated_amount"] == 1_000
    assert payload["expected_annual_income"] == 320
    assert payload["expected_return_pct"] == 3.5556
    assert payload["warnings"] == ["fixture warning"]
    assert [item["name"] for item in payload["constraints"]] == [
        "30天内可用资金",
        "90天内可用资金",
        "最多产品数量",
    ]
    assert payload["constraints"][0]["ok"] is True
    assert payload["constraints"][1]["ok"] is True
    assert payload["allocations"][0]["product_code"] == "B"
    assert set(payload["allocations"][0]) >= {
        "product_code",
        "saa_code",
        "name",
        "bucket",
        "amount",
        "weight_pct",
        "quota_amount",
        "pareto_frontier",
    }


@pytest.mark.parametrize("fields", [
    {"total_amount": float("nan")}, {"min_allocation": float("inf")},
    {"liquidity_1d": -1}, {"liquidity_30d": float("nan")},
    {"liquidity_constraints": ((1.5, 100),)},
    {"liquidity_constraints": ((2, float("nan")),)},
    {"max_risk_level": "invalid"}, {"max_drawdown_pct": float("nan")},
    {"max_volatility_pct": float("inf")}, {"max_products": 2.5},
])
def test_unsafe_limits_never_reach_the_solver(fields):
    request = OptimizeRequest(**{"total_amount": 1000, **fields})
    with pytest.raises(ValueError):
        request.validate()


def test_unknown_risk_is_not_the_lowest_risk():
    assert optimizer.risk_rank("R1") == 1
    assert optimizer.risk_rank("R10") > optimizer.risk_rank("R5")


def test_explicit_risk_range_reaches_scoring(monkeypatch):
    def scores(conn, *, risk_prefixes, **kwargs):
        return [scored_product(risk, risk_level=risk) for risk in risk_prefixes]

    monkeypatch.setattr(optimizer, "score_products", scores)
    conn = memory_conn_with_managers("R1", "R2", "R3")
    req = OptimizeRequest(total_amount=10000, use_pareto_frontier=False)
    assert [c.risk_level for c in load_candidates(conn, req)] == ["R1", "R2"]
    req.max_risk_level = "R3"
    assert [c.risk_level for c in load_candidates(conn, req)] == ["R1", "R2", "R3"]
    req.max_risk_level = "R1"
    assert [c.risk_level for c in load_candidates(conn, req)] == ["R1"]


def test_unaffordable_product_cannot_displace_a_feasible_one(monkeypatch):
    high = scored_product("HIGH", quota_text="剩余额度20万元", expected_return=6, score=100)
    high.raw = {"product": {"min_purchase": "10万元起购"}}
    low = scored_product("LOW")
    low.raw = {"product": {"min_purchase": "0.01元起购"}}
    monkeypatch.setattr(optimizer, "score_products", lambda conn, **kwargs: [high, low])
    conn = memory_conn_with_managers("HIGH", "LOW")
    request = OptimizeRequest(total_amount=5000, max_product_pct=1)
    [eligible] = load_candidates(conn, request)
    assert eligible.product_code == "LOW"
    assert eligible.min_purchase == 0.01
    request.total_amount = 100000
    assert load_candidates(conn, request)[0].min_purchase == 100000


@pytest.mark.parametrize("solver", ["greedy", "mip"])
def test_product_minimum_applies_to_small_liquidity_requirements(solver):
    liquid = candidate("LIQUID", expected_return=1, quota_amount=10000, lock_days=1)
    liquid.min_purchase = 3000
    higher = candidate("HIGH", expected_return=5, quota_amount=10000, lock_days=30)
    request = OptimizeRequest(total_amount=10000, max_product_pct=1, liquidity_1d=500)
    if solver == "greedy":
        lines = greedy_allocate([liquid, higher], request, [])
    else:
        solved = optimizer.or_tools_allocate([liquid, higher], request, [])
        if solved is None:
            pytest.skip("OR-Tools not installed")
        lines, _ = solved
    amounts = {line.candidate.product_code: line.amount for line in lines}
    assert amounts == pytest.approx({"LIQUID": 3000, "HIGH": 7000})
