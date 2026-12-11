from __future__ import annotations

import csv
import math
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from statistics import stdev
from typing import Any

from .db import parse_quota_amount


PERF_TYPES = ("A", "B", "C", "F", "J")


@dataclass
class ScoredProduct:
    product_code: str
    saa_code: str
    name: str
    risk_level: str
    currency: str
    term: str
    bucket: str
    lock_days: int
    maturity_like: bool
    remaining_quota_text: str
    buy_time_rule: str
    redeem_way_rule: str
    pay_time_rule: str
    buy_fee_rule: str
    redeem_fee_rule: str
    nav_points: int
    first_nav_date: str
    last_nav_date: str
    max_drawdown_pct: float
    annualized_vol_pct: float
    negative_day_ratio: float
    blended_annualized: float | None
    one_month_annualized: float | None
    three_month_annualized: float | None
    six_month_annualized: float | None
    since_annualized: float | None
    ytd_annualized: float | None
    return_score: float = 0.0
    stability_score: float = 0.0
    data_score: float = 0.0
    liquidity_score: float = 0.0
    fee_score: float = 0.0
    total_score: float = 0.0
    notes: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def as_row(self) -> dict[str, Any]:
        return {
            "total_score": round(self.total_score, 2),
            "return_score": round(self.return_score, 2),
            "stability_score": round(self.stability_score, 2),
            "data_score": round(self.data_score, 2),
            "liquidity_score": round(self.liquidity_score, 2),
            "fee_score": round(self.fee_score, 2),
            "product_code": self.product_code,
            "saa_code": self.saa_code,
            "name": self.name,
            "risk_level": self.risk_level,
            "currency": self.currency,
            "term": self.term,
            "bucket": self.bucket,
            "lock_days": self.lock_days,
            "remaining_quota_text": self.remaining_quota_text,
            "nav_points": self.nav_points,
            "first_nav_date": self.first_nav_date,
            "last_nav_date": self.last_nav_date,
            "max_drawdown_pct": round(self.max_drawdown_pct, 4),
            "annualized_vol_pct": round(self.annualized_vol_pct, 4),
            "negative_day_ratio": round(self.negative_day_ratio, 4),
            "blended_annualized": _round_or_blank(self.blended_annualized),
            "one_month_annualized": _round_or_blank(self.one_month_annualized),
            "three_month_annualized": _round_or_blank(self.three_month_annualized),
            "six_month_annualized": _round_or_blank(self.six_month_annualized),
            "since_annualized": _round_or_blank(self.since_annualized),
            "ytd_annualized": _round_or_blank(self.ytd_annualized),
            "buy_time_rule": self.buy_time_rule,
            "redeem_way_rule": self.redeem_way_rule,
            "pay_time_rule": self.pay_time_rule,
            "buy_fee_rule": self.buy_fee_rule,
            "redeem_fee_rule": self.redeem_fee_rule,
            "notes": self.notes,
        }


def score_products(
    conn: sqlite3.Connection,
    currency: str = "元",
    risk_prefixes: tuple[str, ...] = ("R1", "R2"),
    min_nav_points: int = 60,
) -> list[ScoredProduct]:
    products = _load_products(conn, currency, risk_prefixes)
    perf = _load_performance(conn)
    nav = _load_nav_metrics(conn)
    scored: list[ScoredProduct] = []

    for product in products:
        key = (product["product_code"], product["saa_code"])
        nav_metric = nav.get(key)
        if not nav_metric or nav_metric["nav_points"] < min_nav_points:
            continue
        perf_metric = perf.get(key, {})
        lock_days, bucket, maturity_like = classify_term(
            product["term"] or "",
            product["redeem_way_rule"] or "",
            product["pay_time_rule"] or "",
        )
        blended = blended_annualized(perf_metric)
        if blended is None:
            continue
        item = ScoredProduct(
            product_code=product["product_code"],
            saa_code=product["saa_code"],
            name=product["name"] or product["list_name"] or "",
            risk_level=product["risk_level"] or "",
            currency=product["currency"] or "",
            term=product["term"] or "",
            bucket=bucket,
            lock_days=lock_days,
            maturity_like=maturity_like,
            remaining_quota_text=product["remaining_quota_text"] or "",
            buy_time_rule=product["buy_time_rule"] or "",
            redeem_way_rule=product["redeem_way_rule"] or "",
            pay_time_rule=product["pay_time_rule"] or "",
            buy_fee_rule=product["buy_fee_rule"] or "",
            redeem_fee_rule=product["redeem_fee_rule"] or "",
            nav_points=nav_metric["nav_points"],
            first_nav_date=nav_metric["first_nav_date"],
            last_nav_date=nav_metric["last_nav_date"],
            max_drawdown_pct=nav_metric["max_drawdown_pct"],
            annualized_vol_pct=nav_metric["annualized_vol_pct"],
            negative_day_ratio=nav_metric["negative_day_ratio"],
            blended_annualized=blended,
            one_month_annualized=perf_metric.get("A"),
            three_month_annualized=perf_metric.get("B"),
            six_month_annualized=perf_metric.get("C"),
            since_annualized=perf_metric.get("F"),
            ytd_annualized=perf_metric.get("J"),
            data_score=data_score(nav_metric["nav_points"], perf_metric),
            liquidity_score=liquidity_score(lock_days, maturity_like),
            fee_score=fee_score(product["buy_fee_rule"] or "", product["redeem_fee_rule"] or ""),
            notes=status_notes(product),
            raw={"product": dict(product), "perf": perf_metric, "nav": nav_metric},
        )
        scored.append(item)

    apply_bucket_scores(scored)
    scored.sort(key=lambda item: item.total_score, reverse=True)
    return scored


def classify_term(
    term: str,
    redeem_way_rule: str = "",
    pay_time_rule: str = "",
) -> tuple[int, str, bool]:
    """Classify by the conservative number of calendar days until cash is usable.

    The product ``term`` describes when redemption can be requested, while the
    redemption and payment rules describe when the cash actually arrives.  A
    business-day promise is converted to a conservative weekend-aware calendar
    duration.  Unknown eligibility or arrival rules fail closed.
    """

    eligibility_text = " ".join(part for part in (term, redeem_way_rule) if part)
    maturity_like = "自动到期" in term or "封闭" in term
    eligibility_days = _redemption_eligibility_days(eligibility_text)

    arrival_days = _arrival_delay_days(pay_time_rule)
    if arrival_days is None and "到" in term:
        arrival_days = _arrival_delay_days(term)
    if arrival_days is None and "到" in redeem_way_rule:
        arrival_days = _arrival_delay_days(redeem_way_rule)

    if eligibility_days is None or arrival_days is None:
        return 999, "其他/需复核", maturity_like
    return _bucket_days(eligibility_days + arrival_days, maturity_like)


def _redemption_eligibility_days(rule: str) -> int | None:
    normalized = _normalize_rule_numbers(rule)
    day_match = re.search(
        r"(?:持有|持满|最低持有|最短持有|每)\s*(\d+)\s*[天日]",
        normalized,
    )
    if day_match:
        return int(day_match.group(1))

    month_match = re.search(
        r"(?:(?:每|持有|持满|最低持有|最短持有)?\s*(\d+)\s*个月"
        r"|(?:每|持有|持满|最低持有|最短持有)\s*(\d+)\s*月)",
        normalized,
    )
    if month_match:
        return int(month_match.group(1) or month_match.group(2)) * 30

    year_match = re.search(
        r"(?:持有|持满|最低持有|最短持有|每)?\s*(\d+)\s*年",
        normalized,
    )
    if year_match:
        return int(year_match.group(1)) * 365

    if "每日可赎" in normalized or "每日赎回" in normalized or "每日可申购赎回" in normalized:
        return 0
    if normalized.startswith("赎回") and "到" in normalized:
        return 0
    if "每半年" in normalized:
        return 180
    if "每年" in normalized:
        return 365
    if "每季" in normalized:
        return 90
    if "每月" in normalized:
        return 30
    if "每周" in normalized:
        return 7
    return None


def _arrival_delay_days(rule: str) -> int | None:
    if not rule:
        return None
    normalized = _normalize_rule_numbers(rule)
    if re.search(r"(?:实时|即时|当日)\s*到账", normalized):
        return 0

    delays = [float(value) for value in re.findall(r"(?i)T\s*\+\s*(\d+(?:\.\d+)?)", normalized)]
    day_pattern = (
        r"(\d+(?:\.\d+)?)\s*个?\s*"
        r"(?:银行|证券交易所|证券|交易所|交易|国家法定)?"
        r"(?:工作日|交易日|日)"
        r"(?:内|后)?\s*(?:确认|到账|完成)"
    )
    delays.extend(float(value) for value in re.findall(day_pattern, normalized))
    delays.extend(
        float(value)
        for value in re.findall(
            r"(\d+(?:\.\d+)?)\s*个?\s*"
            r"(?:银行|证券交易所|证券|交易所|交易|国家法定)?"
            r"(?:工作日|交易日)(?:内|后)",
            normalized,
        )
    )

    staged = re.search(
        r"后第?\s*(\d+(?:\.\d+)?)\s*个?\s*"
        r"(?:银行|证券交易所|证券|交易所|交易|国家法定)?"
        r"(?:工作日|交易日|日)\s*确认"
        r".*?确认日后第?\s*(\d+(?:\.\d+)?)\s*个?\s*"
        r"(?:银行|证券交易所|证券|交易所|交易|国家法定)?"
        r"(?:工作日|交易日|日)(?:内)?\s*到账",
        normalized,
    )
    if staged:
        delays.append(float(staged.group(1)) + float(staged.group(2)))

    if not delays and re.search(r"下(?:一|个)个?(?:国家法定|银行|证券|交易所)?工作日.*到账", rule):
        delays.append(1.0)
    if not delays:
        return None

    days = math.ceil(max(delays))
    if _uses_business_days(normalized):
        return _business_days_to_calendar_days(days)
    return days


def _normalize_rule_numbers(rule: str) -> str:
    words = {
        "一个": "1个",
        "两个": "2个",
        "三个": "3个",
        "四个": "4个",
        "五个": "5个",
        "六个": "6个",
        "七个": "7个",
        "第一个": "第1个",
        "第二个": "第2个",
        "第三个": "第3个",
        "第四个": "第4个",
        "第五个": "第5个",
        "第六个": "第6个",
        "第七个": "第7个",
    }
    normalized = rule
    for source, target in sorted(words.items(), key=lambda item: len(item[0]), reverse=True):
        normalized = normalized.replace(source, target)
    return normalized


def _uses_business_days(rule: str) -> bool:
    return bool(
        re.search(
            r"工作日|交易日|开放日|非工作日|非交易日|"
            r"T\s*指[^。；]*(?:工作|交易|开放)",
            rule,
            re.IGNORECASE,
        )
    )


def _business_days_to_calendar_days(days: int) -> int:
    if days <= 0:
        return 0
    full_weeks, remainder = divmod(days, 5)
    return full_weeks * 7 + remainder + (2 if remainder else 0)


def _bucket_days(days: int, maturity_like: bool) -> tuple[int, str, bool]:
    if days <= 2:
        bucket = "T+1/活钱"
    elif days <= 14:
        bucket = "7-14天"
    elif days <= 45:
        bucket = "30天"
    elif days <= 120:
        bucket = "90天"
    elif days <= 220:
        bucket = "180天"
    elif days <= 320:
        bucket = "270天"
    elif days <= 420:
        bucket = "1年左右"
    else:
        bucket = "1年以上/定开"
    return days, bucket, maturity_like


def blended_annualized(perf: dict[str, float]) -> float | None:
    weights = (("C", 0.45), ("B", 0.25), ("F", 0.20), ("A", 0.10))
    total_weight = 0.0
    value = 0.0
    for key, weight in weights:
        metric = perf.get(key)
        if metric is None:
            continue
        value += metric * weight
        total_weight += weight
    if total_weight == 0:
        return None
    return value / total_weight


def data_score(nav_points: int, perf: dict[str, float]) -> float:
    nav_score = min(nav_points / 500, 1.0) * 10
    coverage = sum(1 for key in PERF_TYPES if perf.get(key) is not None)
    perf_score = min(coverage / 5, 1.0) * 5
    return nav_score + perf_score


def liquidity_score(lock_days: int, maturity_like: bool) -> float:
    if lock_days <= 2:
        factor = 1.0
    elif lock_days <= 14:
        factor = 0.95
    elif lock_days <= 45:
        factor = 0.90
    elif lock_days <= 120:
        factor = 0.80
    elif lock_days <= 220:
        factor = 0.65
    elif lock_days <= 320:
        factor = 0.55
    elif lock_days <= 420:
        factor = 0.45
    else:
        factor = 0.30
    if maturity_like:
        factor = max(0.0, factor - 0.10)
    return factor * 10


def fee_score(buy_fee_rule: str, redeem_fee_rule: str) -> float:
    score = 0.0
    score += 2.5 if "不收取" in buy_fee_rule else 0.5
    if "不收取" in redeem_fee_rule:
        score += 2.5
    elif "费率0" in redeem_fee_rule or "费率为0" in redeem_fee_rule:
        score += 1.5
    else:
        score += 0.5
    return score


def status_notes(product: sqlite3.Row) -> str:
    notes: list[str] = []
    quota = str(product["remaining_quota_text"] or "")
    if quota:
        notes.append(quota)
    if parse_quota_amount(quota) == 0:
        notes.append("额度需复核")
    if product["sale_time_text"]:
        notes.append(f"开售: {product['sale_time_text']}")
    return "; ".join(notes)


def apply_bucket_scores(items: list[ScoredProduct]) -> None:
    by_bucket: dict[str, list[ScoredProduct]] = {}
    for item in items:
        by_bucket.setdefault(item.bucket, []).append(item)

    for bucket_items in by_bucket.values():
        return_pct = _percentiles(bucket_items, lambda item: item.blended_annualized or -999, True)
        drawdown_pct = _percentiles(bucket_items, lambda item: item.max_drawdown_pct, False)
        vol_pct = _percentiles(bucket_items, lambda item: item.annualized_vol_pct, False)
        neg_pct = _percentiles(bucket_items, lambda item: item.negative_day_ratio, False)
        for item in bucket_items:
            item.return_score = 45 * return_pct[item.product_code, item.saa_code]
            item.stability_score = (
                12 * drawdown_pct[item.product_code, item.saa_code]
                + 8 * vol_pct[item.product_code, item.saa_code]
                + 5 * neg_pct[item.product_code, item.saa_code]
            )
            item.total_score = (
                item.return_score
                + item.stability_score
                + item.data_score
                + item.liquidity_score
                + item.fee_score
            )


def write_scores_csv(items: list[ScoredProduct], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = [item.as_row() for item in items]
    with target.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else [])
        writer.writeheader()
        writer.writerows(rows)


def write_markdown_report(items: list[ScoredProduct], path: str | Path, top_n: int = 10) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    buckets = ["T+1/活钱", "7-14天", "30天", "90天", "180天", "270天", "1年左右", "1年以上/定开"]
    with target.open("w", encoding="utf-8") as fh:
        fh.write("# 招行理财评分与滚动投资候选\n\n")
        fh.write("说明：这是基于已抓取公开数据的量化筛选结果，不构成买入建议。\n\n")
        fh.write("## 评分标准\n\n")
        fh.write("- 硬过滤：公开页面估计可买、人民币、R1/R2、成立以来净值点不少于 60。\n")
        fh.write("- 收益 45 分：在同期限桶内比较 blended annualized return，优先近 6 月，其次近 3 月、成立以来、近 1 月。\n")
        fh.write("- 稳定性 25 分：同期限桶内比较最大回撤、年化波动率、负收益日比例，越低越好。\n")
        fh.write("- 数据充分性 15 分：净值点数量和历史表现窗口覆盖。\n")
        fh.write("- 流动性 10 分：资金可用期（持有/开放等待 + 到账）越短越高，自动到期/封闭类扣分。\n")
        fh.write("- 费用 5 分：申购/赎回费用越低越高。\n\n")

        fh.write(f"## 总 TOP {top_n}\n\n")
        _write_table(fh, items[:top_n])

        fh.write("\n## 分周期候选\n\n")
        for bucket in buckets:
            bucket_items = [item for item in items if item.bucket == bucket]
            if not bucket_items:
                continue
            fh.write(f"### {bucket}\n\n")
            _write_table(fh, bucket_items[:5])
            fh.write("\n")


def _write_table(fh: Any, rows: list[ScoredProduct]) -> None:
    fh.write("| rank | score | code | name | risk | term | blended ann. | 6m ann. | since ann. | drawdown | nav | quota/notes |\n")
    fh.write("| ---: | ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |\n")
    for idx, item in enumerate(rows, 1):
        fh.write(
            "| {rank} | {score:.2f} | {code} | {name} | {risk} | {term} | {blend} | {six} | {since} | {dd:.2f}% | {nav} | {notes} |\n".format(
                rank=idx,
                score=item.total_score,
                code=item.product_code,
                name=_escape_md(item.name),
                risk=item.risk_level,
                term=_escape_md(item.term),
                blend=_format_pct(item.blended_annualized),
                six=_format_pct(item.six_month_annualized),
                since=_format_pct(item.since_annualized),
                dd=item.max_drawdown_pct,
                nav=item.nav_points,
                notes=_escape_md(item.notes),
            )
        )


def _load_products(
    conn: sqlite3.Connection,
    currency: str,
    risk_prefixes: tuple[str, ...],
) -> list[sqlite3.Row]:
    risk_where = " OR ".join(["risk_level LIKE ?" for _ in risk_prefixes])
    params: list[Any] = [currency]
    params.extend([prefix + "%" for prefix in risk_prefixes])
    rows = conn.execute(
        f"""
        SELECT *
        FROM products
        WHERE public_buyable_estimate = 1
          AND currency = ?
          AND ({risk_where})
          AND COALESCE(sale_time_text, '') = ''
        """,
        params,
    ).fetchall()
    return [row for row in rows if parse_quota_amount(row["remaining_quota_text"]) != 0]


def _load_performance(conn: sqlite3.Connection) -> dict[tuple[str, str], dict[str, float]]:
    rows = conn.execute(
        """
        SELECT product_code, saa_code, perf_type, annualized_yield
        FROM history_performance
        WHERE annualized_yield IS NOT NULL
        """
    ).fetchall()
    result: dict[tuple[str, str], dict[str, float]] = {}
    for row in rows:
        result.setdefault((row["product_code"], row["saa_code"]), {})[row["perf_type"]] = float(
            row["annualized_yield"]
        )
    return result


def _load_nav_metrics(conn: sqlite3.Connection) -> dict[tuple[str, str], dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT product_code, saa_code, nav_date, unit_nav
        FROM nav_points
        WHERE dat_typ = 'Z' AND unit_nav IS NOT NULL
        ORDER BY product_code, saa_code, nav_date
        """
    ).fetchall()
    grouped: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault((row["product_code"], row["saa_code"]), []).append(row)

    result: dict[tuple[str, str], dict[str, Any]] = {}
    for key, group in grouped.items():
        values = [float(row["unit_nav"]) for row in group]
        daily_returns = [
            values[idx] / values[idx - 1] - 1
            for idx in range(1, len(values))
            if values[idx - 1] > 0
        ]
        peak = values[0]
        max_drawdown = 0.0
        for value in values:
            peak = max(peak, value)
            if peak > 0:
                max_drawdown = min(max_drawdown, value / peak - 1)
        vol = stdev(daily_returns) * math.sqrt(252) * 100 if len(daily_returns) >= 2 else 0.0
        neg_ratio = (
            sum(1 for value in daily_returns if value < -0.000001) / len(daily_returns)
            if daily_returns
            else 0.0
        )
        result[key] = {
            "nav_points": len(values),
            "first_nav_date": group[0]["nav_date"],
            "last_nav_date": group[-1]["nav_date"],
            "max_drawdown_pct": abs(max_drawdown) * 100,
            "annualized_vol_pct": vol,
            "negative_day_ratio": neg_ratio,
        }
    return result


def _percentiles(
    items: list[ScoredProduct],
    metric: Any,
    higher_is_better: bool,
) -> dict[tuple[str, str], float]:
    if len(items) == 1:
        only = items[0]
        return {(only.product_code, only.saa_code): 1.0}
    ranked_items = sorted(
        ((metric(item), item) for item in items),
        key=lambda pair: pair[0],
        reverse=higher_is_better,
    )
    values: dict[tuple[str, str], float] = {}
    denom = len(ranked_items) - 1
    start = 0
    while start < len(ranked_items):
        end = start + 1
        while end < len(ranked_items) and ranked_items[end][0] == ranked_items[start][0]:
            end += 1
        average_rank = (start + end - 1) / 2
        percentile = 1.0 - average_rank / denom
        for _, item in ranked_items[start:end]:
            values[(item.product_code, item.saa_code)] = percentile
        start = end
    return values


def _round_or_blank(value: float | None) -> str:
    return "" if value is None else f"{value:.4f}"


def _format_pct(value: float | None) -> str:
    return "" if value is None else f"{value:.2f}%"


def _escape_md(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")
