from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .db import parse_quota_amount
from .pareto import analyze_pareto
from .scoring import ScoredProduct, score_products


def liquidity_pair(days: object, amount: object) -> tuple[int, float]:
    """Parse one cumulative cash requirement without truncating days or dropping NaN."""
    try:
        horizon = float(str(days))
        required = float(str(amount).replace(",", ""))
    except ValueError as exc:
        raise ValueError("可用资金约束的天数和金额必须是数字") from exc
    if not horizon.is_integer() or horizon <= 0:
        raise ValueError("可用资金约束的天数必须是正整数")
    if not math.isfinite(required) or required < 0:
        raise ValueError("可用资金约束的金额必须是非负有限数")
    return int(horizon), required


@dataclass
class OptimizeRequest:
    total_amount: float
    liquidity_1d: float = 0.0
    liquidity_7d: float = 0.0
    liquidity_30d: float = 0.0
    liquidity_90d: float = 0.0
    liquidity_constraints: tuple[tuple[int, float], ...] = ()
    max_products: int = 6
    max_product_pct: float = 0.35
    min_allocation: float = 1000.0
    max_risk_level: str = "R2"
    use_pareto_frontier: bool = True
    max_drawdown_pct: float | None = None
    max_volatility_pct: float | None = None
    allowed_buckets: tuple[str, ...] = ()
    excluded_product_codes: tuple[str, ...] = ()
    quota_overrides: dict[str, float] = field(default_factory=dict)
    objective: str = "return"

    @property
    def liquidity_requirements(self) -> dict[int, float]:
        requirements: dict[int, float] = {}
        legacy_constraints = (
            (1, self.liquidity_1d),
            (7, self.liquidity_7d),
            (30, self.liquidity_30d),
            (90, self.liquidity_90d),
        )
        for raw_days, raw_required in legacy_constraints + tuple(self.liquidity_constraints):
            days, required = liquidity_pair(raw_days, raw_required)
            if required == 0:
                continue
            requirements[days] = max(requirements.get(days, 0.0), required)
        return dict(sorted(requirements.items()))

    def validate(self) -> None:
        if not math.isfinite(self.total_amount) or self.total_amount <= 0:
            raise ValueError("总金额必须大于 0 且有限")
        if type(self.max_products) is not int or self.max_products <= 0:
            raise ValueError("最多产品数量必须为正整数")
        if not 0 < self.max_product_pct <= 1:
            raise ValueError("单产品上限比例必须在 0-1 之间")
        if self.max_risk_level not in {"R1", "R2", "R3", "R4", "R5"}:
            raise ValueError("风险上限必须是 R1 至 R5")
        for limit in (self.min_allocation, self.max_drawdown_pct, self.max_volatility_pct):
            if limit is not None and (not math.isfinite(limit) or limit < 0):
                raise ValueError("最小投入、最大回撤和波动上限必须为非负有限数")
        if max(self.liquidity_requirements.values(), default=0.0) > self.total_amount:
            raise ValueError("任一现金流需求不能超过总金额")


@dataclass
class Candidate:
    product_code: str
    saa_code: str
    name: str
    bucket: str
    lock_days: int
    risk_level: str
    manager: str
    term: str
    expected_return_pct: float
    score: float
    max_drawdown_pct: float
    volatility_pct: float
    nav_points: int
    remaining_quota_text: str
    quota_amount: float | None
    buy_time_rule: str
    redeem_way_rule: str
    pay_time_rule: str
    is_pareto_frontier: bool
    min_purchase: float = 0.0

    def minimum(self, request: OptimizeRequest) -> float:
        return max(request.min_allocation, self.min_purchase)


@dataclass
class Allocation:
    candidate: Candidate
    amount: float

    @property
    def expected_income(self) -> float:
        return self.amount * self.candidate.expected_return_pct / 100


@dataclass
class OptimizeResult:
    request: OptimizeRequest
    allocations: list[Allocation]
    candidate_count: int
    method: str
    warnings: list[str] = field(default_factory=list)

    @property
    def allocated_amount(self) -> float:
        return sum(line.amount for line in self.allocations)

    @property
    def expected_income(self) -> float:
        return sum(line.expected_income for line in self.allocations)

    @property
    def expected_return_pct(self) -> float:
        if self.allocated_amount <= 0:
            return 0.0
        return self.expected_income / self.allocated_amount * 100

    @property
    def weighted_drawdown_pct(self) -> float:
        return weighted_average(self.allocations, lambda line: line.candidate.max_drawdown_pct)

    @property
    def weighted_volatility_pct(self) -> float:
        return weighted_average(self.allocations, lambda line: line.candidate.volatility_pct)

    def available_within(self, days: int) -> float:
        return sum(line.amount for line in self.allocations if line.candidate.lock_days <= days)

    def to_dict(self) -> dict[str, Any]:
        constraints = []
        for days, required in self.request.liquidity_requirements.items():
            available = self.available_within(days)
            constraints.append(
                {
                    "name": f"{days}天内可用资金",
                    "required": round(required, 2),
                    "available": round(available, 2),
                    "unit": "money",
                    "ok": available + 1e-6 >= required,
                }
            )
        constraints.append(
            {
                "name": "最多产品数量",
                "required": self.request.max_products,
                "available": len(self.allocations),
                "unit": "count",
                "ok": len(self.allocations) <= self.request.max_products,
            }
        )
        return {
            "method": self.method,
            "candidate_count": self.candidate_count,
            "allocated_amount": round(self.allocated_amount, 2),
            "unallocated_amount": round(max(0.0, self.request.total_amount - self.allocated_amount), 2),
            "expected_annual_income": round(self.expected_income, 2),
            "expected_return_pct": round(self.expected_return_pct, 4),
            "weighted_drawdown_pct": round(self.weighted_drawdown_pct, 4),
            "weighted_volatility_pct": round(self.weighted_volatility_pct, 4),
            "constraints": constraints,
            "warnings": self.warnings,
            "allocations": [
                {
                    "product_code": line.candidate.product_code,
                    "saa_code": line.candidate.saa_code,
                    "name": line.candidate.name,
                    "bucket": line.candidate.bucket,
                    "term": line.candidate.term,
                    "risk_level": line.candidate.risk_level,
                    "manager": line.candidate.manager,
                    "amount": round(line.amount, 2),
                    "weight_pct": round(line.amount / self.allocated_amount * 100, 2)
                    if self.allocated_amount
                    else 0,
                    "expected_return_pct": round(line.candidate.expected_return_pct, 4),
                    "expected_income": round(line.expected_income, 2),
                    "max_drawdown_pct": round(line.candidate.max_drawdown_pct, 4),
                    "volatility_pct": round(line.candidate.volatility_pct, 4),
                    "lock_days": line.candidate.lock_days,
                    "nav_points": line.candidate.nav_points,
                    "remaining_quota_text": line.candidate.remaining_quota_text,
                    "quota_amount": line.candidate.quota_amount,
                    "buy_time_rule": line.candidate.buy_time_rule,
                    "redeem_way_rule": line.candidate.redeem_way_rule,
                    "pay_time_rule": line.candidate.pay_time_rule,
                    "pareto_frontier": line.candidate.is_pareto_frontier,
                }
                for line in sorted(self.allocations, key=lambda x: x.amount, reverse=True)
            ],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


def optimize_portfolio(conn: sqlite3.Connection, request: OptimizeRequest) -> OptimizeResult:
    request.validate()
    warnings: list[str] = []
    candidates = load_candidates(conn, request, warnings)
    if not candidates:
        warnings.append("没有候选产品满足过滤条件")
        return OptimizeResult(request, [], 0, "greedy", warnings)

    solved = or_tools_allocate(candidates, request, warnings)
    if solved is None:
        warnings.append("OR-Tools 不可用或未能创建 MIP 求解器，已退回贪心连续分配")
        allocations = greedy_allocate(candidates, request, warnings)
        method = "greedy_continuous_fallback"
    else:
        allocations, method = solved
    result = OptimizeResult(
        request=request,
        allocations=allocations,
        candidate_count=len(candidates),
        method=method,
        warnings=warnings,
    )
    for constraint in result.to_dict()["constraints"]:
        if not constraint["ok"]:
            warnings.append(
                f"约束未满足：{constraint['name']}，需要 {constraint['required']}，当前 {constraint['available']}"
            )
    if result.allocated_amount + 1e-6 < request.total_amount:
        warnings.append(f"还有 {request.total_amount - result.allocated_amount:.2f} 元未能分配")
    return result


def load_candidates(
    conn: sqlite3.Connection,
    request: OptimizeRequest,
    warnings: list[str] | None = None,
) -> list[Candidate]:
    risks = tuple(f"R{rank}" for rank in range(1, risk_rank(request.max_risk_level) + 1))
    scored = score_products(conn, currency="元", risk_prefixes=risks, min_nav_points=60)
    excluded_codes = set(normalize_product_codes(request.excluded_product_codes))
    quota_overrides = normalize_quota_overrides(request.quota_overrides)
    manager_map = {
        (row["product_code"], row["saa_code"]): row["manager"] or ""
        for row in conn.execute("SELECT product_code, saa_code, manager FROM products")
    }
    candidates: list[Candidate] = []
    frontier_rows = []
    missing_quota_count = 0
    unknown_minimum_count = 0
    for item in scored:
        key = (item.product_code, item.saa_code)
        if item.product_code.upper() in excluded_codes:
            continue
        if risk_rank(item.risk_level) > risk_rank(request.max_risk_level):
            continue
        if request.allowed_buckets and item.bucket not in request.allowed_buckets:
            continue
        if request.max_drawdown_pct is not None and item.max_drawdown_pct > request.max_drawdown_pct:
            continue
        if request.max_volatility_pct is not None and item.annualized_vol_pct > request.max_volatility_pct:
            continue
        if item.blended_annualized is None:
            continue
        override_quota = quota_overrides.get(item.product_code.upper())
        if override_quota is not None:
            quota_amount = override_quota
        else:
            quota_amount = parse_quota_amount(item.remaining_quota_text)
            if quota_amount is None:
                missing_quota_count += 1
                quota_amount = 0.0
        minimum_text = item.raw.get("product", {}).get("min_purchase")
        min_purchase = parse_min_purchase(minimum_text)
        if min_purchase is None and minimum_text:
            unknown_minimum_count += 1
        cap = min(quota_amount, request.total_amount * request.max_product_pct)
        if cap <= 0 or cap < max(request.min_allocation, min_purchase or 0):
            continue
        if request.use_pareto_frontier:
            frontier_rows.append(_numeric_score_row(item))
        candidates.append(
            Candidate(
                product_code=item.product_code,
                saa_code=item.saa_code,
                name=item.name,
                bucket=item.bucket,
                lock_days=item.lock_days,
                risk_level=item.risk_level,
                manager=manager_map.get(key, ""),
                term=item.term,
                expected_return_pct=float(item.blended_annualized),
                score=item.total_score,
                max_drawdown_pct=item.max_drawdown_pct,
                volatility_pct=item.annualized_vol_pct,
                nav_points=item.nav_points,
                remaining_quota_text=item.remaining_quota_text,
                quota_amount=quota_amount,
                buy_time_rule=item.buy_time_rule,
                redeem_way_rule=item.redeem_way_rule,
                pay_time_rule=item.pay_time_rule,
                min_purchase=min_purchase or 0.0,
                is_pareto_frontier=request.use_pareto_frontier,
            )
        )
    # A product outside the budget must not dominate an affordable alternative.
    if request.use_pareto_frontier:
        frontier = analyze_pareto(frontier_rows, group_key="bucket").frontier
        keys = {(row["product_code"], row["saa_code"]) for row in frontier}
        candidates = [c for c in candidates if (c.product_code, c.saa_code) in keys]
    if warnings is not None and unknown_minimum_count:
        warnings.append(f"有 {unknown_minimum_count} 个产品的起购金额无法解析，请在 App 核对")
    if warnings is not None and missing_quota_count:
        warnings.append(
            f"有 {missing_quota_count} 个候选产品未获取到可解析的剩余额度，已按额度 0 处理并从求解中排除"
        )
    return sorted(candidates, key=lambda c: (c.expected_return_pct, c.score), reverse=True)


def or_tools_allocate(
    candidates: list[Candidate],
    request: OptimizeRequest,
    warnings: list[str],
) -> tuple[list[Allocation], str] | None:
    try:
        from ortools.linear_solver import pywraplp
    except ImportError:
        return None

    per_product_cap = request.total_amount * request.max_product_pct
    eligible: list[tuple[Candidate, float]] = []
    for candidate in candidates:
        cap = per_product_cap
        if candidate.quota_amount is not None:
            cap = min(cap, candidate.quota_amount)
        cap = min(cap, request.total_amount)
        if cap + 1e-6 >= candidate.minimum(request):
            eligible.append((candidate, cap))
    if not eligible:
        warnings.append("没有候选产品同时满足单产品上限、剩余额度和最小投入约束")
        return [], "or_tools_mip_no_eligible_candidates"

    solver = None
    solver_name = ""
    for candidate_solver in ("SCIP", "CBC_MIXED_INTEGER_PROGRAMMING"):
        solver = pywraplp.Solver.CreateSolver(candidate_solver)
        if solver is not None:
            solver_name = candidate_solver
            break
    if solver is None:
        return None

    solver.SetTimeLimit(15_000)
    x_vars = []
    y_vars = []
    for idx, (candidate, cap) in enumerate(eligible):
        x_var = solver.NumVar(0.0, cap, f"x_{idx}")
        y_var = solver.BoolVar(f"y_{idx}")
        x_vars.append(x_var)
        y_vars.append(y_var)
        solver.Add(x_var <= cap * y_var)
        solver.Add(x_var >= candidate.minimum(request) * y_var)

    unallocated = solver.NumVar(0.0, request.total_amount, "unallocated")
    solver.Add(solver.Sum(x_vars) + unallocated == request.total_amount)
    solver.Add(solver.Sum(y_vars) <= request.max_products)

    for days, required in request.liquidity_requirements.items():
        if required <= 0:
            continue
        liquid_vars = [
            x_var
            for x_var, (candidate, _) in zip(x_vars, eligible, strict=True)
            if candidate.lock_days <= days
        ]
        solver.Add(
            solver.Sum(liquid_vars) >= required
        )

    objective = solver.Objective()
    for x_var, (candidate, _) in zip(x_vars, eligible, strict=True):
        objective.SetCoefficient(x_var, candidate.expected_return_pct)
    objective.SetCoefficient(unallocated, -1_000.0)
    objective.SetMaximization()

    status = solver.Solve()
    if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        warnings.append(f"OR-Tools MIP 未找到可行解，状态码 {status}")
        return [], f"or_tools_mip_{solver_name.lower()}_infeasible"
    if status == pywraplp.Solver.FEASIBLE:
        warnings.append("OR-Tools 在时间限制内找到可行解，但未证明全局最优")

    allocations = [
        Allocation(candidate, x_var.solution_value())
        for x_var, (candidate, _) in zip(x_vars, eligible, strict=True)
        if x_var.solution_value() > 1e-6
    ]
    cash_left = unallocated.solution_value()
    if cash_left > 1:
        warnings.append(f"模型保留 {cash_left:.2f} 元未分配，通常表示产品数量、额度或上限约束太紧")
    return allocations, f"or_tools_mip_{solver_name.lower()}"


def greedy_allocate(
    candidates: list[Candidate],
    request: OptimizeRequest,
    warnings: list[str],
) -> list[Allocation]:
    per_product_cap = request.total_amount * request.max_product_pct
    selected: dict[tuple[str, str], Allocation] = {}

    def allocated_total() -> float:
        return sum(line.amount for line in selected.values())

    def available(days: int) -> float:
        return sum(line.amount for line in selected.values() if line.candidate.lock_days <= days)

    def capacity(candidate: Candidate) -> float:
        key = (candidate.product_code, candidate.saa_code)
        existing = selected.get(key)
        current = existing.amount if existing else 0.0
        if not existing and len(selected) >= request.max_products:
            return 0.0
        candidate_cap = per_product_cap
        if candidate.quota_amount is not None:
            candidate_cap = min(candidate_cap, candidate.quota_amount)
        cap = max(0.0, min(candidate_cap - current, request.total_amount - allocated_total()))
        if not existing and cap < candidate.minimum(request):
            return 0.0
        return cap

    def add(candidate: Candidate, desired: float) -> float:
        cap = capacity(candidate)
        if cap <= 0:
            return 0.0
        amount = min(desired, cap)
        key = (candidate.product_code, candidate.saa_code)
        if key not in selected:
            amount = max(amount, candidate.minimum(request))
        if amount <= 0:
            return 0.0
        if key in selected:
            selected[key].amount += amount
        else:
            selected[key] = Allocation(candidate, amount)
        return amount

    # Satisfy liquidity constraints from short to long.
    for days, required in request.liquidity_requirements.items():
        while available(days) + 1e-6 < required:
            gap = required - available(days)
            eligible = [c for c in candidates if c.lock_days <= days and capacity(c) > 0]
            if not eligible:
                warnings.append(f"无法满足 {days} 天内可用资金需求：候选不足或产品数量上限过低")
                break
            chosen = max(eligible, key=lambda c: (c.expected_return_pct, c.score))
            added = add(chosen, gap)
            if added <= 0:
                warnings.append(f"无法继续为 {days} 天现金流需求分配资金")
                break

    # Allocate remaining capital to the best expected return candidates.
    while allocated_total() + 1e-6 < request.total_amount:
        eligible = [c for c in candidates if capacity(c) > 0]
        if not eligible:
            break
        chosen = max(eligible, key=lambda c: (c.expected_return_pct, c.score))
        added = add(chosen, request.total_amount - allocated_total())
        if added <= 0:
            break

    improve_allocations(selected, candidates, request, per_product_cap)
    return [line for line in selected.values() if line.amount > 1e-6]


def improve_allocations(
    selected: dict[tuple[str, str], Allocation],
    candidates: list[Candidate],
    request: OptimizeRequest,
    per_product_cap: float,
) -> None:
    def constraints_ok(lines: list[Allocation]) -> bool:
        for days, required in request.liquidity_requirements.items():
            if sum(line.amount for line in lines if line.candidate.lock_days <= days) + 1e-6 < required:
                return False
        return True

    for receiver in sorted(candidates, key=lambda c: (c.expected_return_pct, c.score), reverse=True):
        receiver_key = (receiver.product_code, receiver.saa_code)
        if receiver_key not in selected and len(selected) >= request.max_products:
            continue
        current_receiver = selected.get(receiver_key)
        receiver_amount = current_receiver.amount if current_receiver else 0.0
        receiver_limit = per_product_cap
        if receiver.quota_amount is not None:
            receiver_limit = min(receiver_limit, receiver.quota_amount)
        receiver_cap = max(0.0, receiver_limit - receiver_amount)
        if receiver_cap <= 0:
            continue
        donors = sorted(
            list(selected.values()),
            key=lambda line: (line.candidate.expected_return_pct, line.candidate.score),
        )
        for donor in donors:
            if donor.candidate.expected_return_pct >= receiver.expected_return_pct:
                continue
            transfer = min(donor.amount, receiver_cap)
            if transfer <= 0:
                continue
            trial = [Allocation(line.candidate, line.amount) for line in selected.values()]
            for line in trial:
                if (line.candidate.product_code, line.candidate.saa_code) == (
                    donor.candidate.product_code,
                    donor.candidate.saa_code,
                ):
                    line.amount -= transfer
                if (line.candidate.product_code, line.candidate.saa_code) == receiver_key:
                    line.amount += transfer
            if receiver_key not in {(line.candidate.product_code, line.candidate.saa_code) for line in trial}:
                trial.append(Allocation(receiver, transfer))
            trial = [line for line in trial if line.amount > 1e-6]
            if any(0 < line.amount < line.candidate.minimum(request) for line in trial):
                continue
            if len(trial) > request.max_products:
                continue
            if not constraints_ok(trial):
                continue
            selected.clear()
            for line in trial:
                selected[(line.candidate.product_code, line.candidate.saa_code)] = line
            break


def parse_min_purchase(text: str | None) -> float | None:
    """Read the CNY purchase threshold (sbsUqt) separately from remaining quota."""
    match = re.fullmatch(r"([0-9]+(?:[.][0-9]+)?)\s*([万亿]?)\s*元(?:起购|起)?", (text or "").replace(",", "").strip())
    if not match:
        return None
    return float(match[1]) * {"": 1, "万": 10_000, "亿": 100_000_000}[match[2]]


def risk_rank(risk_level: str) -> int:
    if risk_level[:2] in {"R1", "R2", "R3", "R4", "R5"} and not risk_level[2:3].isdigit():
        return int(risk_level[1])
    return 9


def normalize_product_codes(values: object) -> tuple[str, ...]:
    if values is None:
        return ()
    raw_items = values if isinstance(values, (list, tuple, set)) else [values]
    codes: list[str] = []
    for item in raw_items:
        for token in re.split(r"[\s,，;；]+", str(item or "")):
            code = token.strip().upper()
            if code and code not in codes:
                codes.append(code)
    return tuple(codes)


def normalize_quota_overrides(values: object) -> dict[str, float]:
    if values is None:
        return {}
    if isinstance(values, dict):
        raw_text = "\n".join(f"{key}={value}" for key, value in values.items())
    elif isinstance(values, (list, tuple, set)):
        raw_text = "\n".join(str(item or "") for item in values)
    else:
        raw_text = str(values or "")

    overrides: dict[str, float] = {}
    pattern = re.compile(
        r"([A-Za-z0-9]+)\s*[:=：]\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?)\s*(亿|万)?"
    )
    for match in pattern.finditer(raw_text):
        code = match.group(1).upper()
        amount = float(match.group(2).replace(",", ""))
        unit = match.group(3) or ""
        if unit == "亿":
            amount *= 100_000_000
        elif unit == "万":
            amount *= 10_000
        overrides[code] = amount
    return overrides


def weighted_average(lines: list[Allocation], getter: Any) -> float:
    total = sum(line.amount for line in lines)
    if total <= 0:
        return 0.0
    return sum(line.amount * float(getter(line)) for line in lines) / total


def _numeric_score_row(item: ScoredProduct) -> dict[str, Any]:
    row = item.as_row()
    for key in [
        "total_score",
        "blended_annualized",
        "stability_score",
        "data_score",
        "liquidity_score",
        "fee_score",
        "lock_days",
        "nav_points",
    ]:
        try:
            row[key] = float(row[key])
        except (TypeError, ValueError):
            row[key] = None
    return row
