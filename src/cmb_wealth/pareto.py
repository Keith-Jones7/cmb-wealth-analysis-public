from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DIMENSIONS = (
    ("收益", "blended_annualized", "max"),
    ("稳定性", "stability_score", "max"),
    ("数据充分性", "data_score", "max"),
    ("流动性", "liquidity_score", "max"),
    ("费用", "fee_score", "max"),
)


@dataclass
class ParetoResult:
    rows: list[dict[str, Any]]
    frontier: list[dict[str, Any]]
    dominated: list[dict[str, Any]]


def load_scored(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        for _, key, _ in DIMENSIONS:
            row[key] = _float(row.get(key))
        row["total_score"] = _float(row.get("total_score"))
        row["lock_days"] = int(float(row.get("lock_days") or 999))
        row["nav_points"] = int(float(row.get("nav_points") or 0))
    return rows


def analyze_pareto(rows: list[dict[str, Any]], group_key: str = "bucket") -> ParetoResult:
    output: list[dict[str, Any]] = []
    for row in rows:
        row = dict(row)
        dominator = find_dominator(row, [candidate for candidate in rows if same_group(row, candidate, group_key)])
        if dominator:
            row["pareto_status"] = "dominated"
            row["dominated_by_code"] = dominator["product_code"]
            row["dominated_by_name"] = dominator["name"]
            row["dominated_by_score"] = dominator["total_score"]
        else:
            row["pareto_status"] = "frontier"
            row["dominated_by_code"] = ""
            row["dominated_by_name"] = ""
            row["dominated_by_score"] = ""
        output.append(row)
    frontier = [row for row in output if row["pareto_status"] == "frontier"]
    dominated = [row for row in output if row["pareto_status"] == "dominated"]
    return ParetoResult(output, frontier, dominated)


def same_group(a: dict[str, Any], b: dict[str, Any], group_key: str) -> bool:
    if a is b:
        return False
    if not group_key:
        return a.get("product_code") != b.get("product_code") or a.get("saa_code") != b.get("saa_code")
    return (
        a.get(group_key) == b.get(group_key)
        and (a.get("product_code") != b.get("product_code") or a.get("saa_code") != b.get("saa_code"))
    )


def find_dominator(row: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    dominators: list[dict[str, Any]] = []
    for candidate in candidates:
        if dominates(candidate, row):
            dominators.append(candidate)
    if not dominators:
        return None
    return sorted(dominators, key=lambda item: item.get("total_score") or 0, reverse=True)[0]


def dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    strictly_better = False
    for _, key, direction in DIMENSIONS:
        av = a.get(key)
        bv = b.get(key)
        if av is None or bv is None:
            return False
        if direction == "max":
            if av < bv:
                return False
            if av > bv:
                strictly_better = True
        else:
            if av > bv:
                return False
            if av < bv:
                strictly_better = True
    return strictly_better


def write_csv(rows: list[dict[str, Any]], path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        target.write_text("", encoding="utf-8")
        return
    columns = [
        "pareto_status",
        "dominated_by_code",
        "dominated_by_name",
        "dominated_by_score",
        "total_score",
        "product_code",
        "saa_code",
        "name",
        "bucket",
        "risk_level",
        "term",
        "blended_annualized",
        "stability_score",
        "data_score",
        "liquidity_score",
        "fee_score",
        "max_drawdown_pct",
        "annualized_vol_pct",
        "negative_day_ratio",
        "nav_points",
        "remaining_quota_text",
        "notes",
    ]
    with target.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_report(result: ParetoResult, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    by_bucket: dict[str, list[dict[str, Any]]] = {}
    for row in result.rows:
        by_bucket.setdefault(str(row.get("bucket") or ""), []).append(row)

    with target.open("w", encoding="utf-8") as fh:
        fh.write("# 帕累托支配分析\n\n")
        fh.write("定义：在同一周期桶内，如果产品 A 在收益、稳定性、数据充分性、流动性、费用五个核心维度上都不差于产品 B，并且至少一个维度更好，则 A 帕累托支配 B。\n\n")
        fh.write("这里没有跨周期桶剔除，因为 T+1、30 天、180 天产品在现金流约束中的角色不同。\n\n")
        fh.write(f"- 候选产品数：{len(result.rows)}\n")
        fh.write(f"- 帕累托前沿：{len(result.frontier)}\n")
        fh.write(f"- 被支配：{len(result.dominated)}\n\n")

        fh.write("## 分桶统计\n\n")
        fh.write("| bucket | total | frontier | dominated |\n")
        fh.write("| --- | ---: | ---: | ---: |\n")
        for bucket in sorted(by_bucket):
            rows = by_bucket[bucket]
            dominated = sum(1 for row in rows if row["pareto_status"] == "dominated")
            fh.write(f"| {bucket} | {len(rows)} | {len(rows) - dominated} | {dominated} |\n")

        fh.write("\n## 可优先剔除样例\n\n")
        fh.write("| code | name | bucket | score | dominated by | reason |\n")
        fh.write("| --- | --- | --- | ---: | --- | --- |\n")
        for row in sorted(result.dominated, key=lambda item: item.get("total_score") or 0, reverse=True)[:30]:
            reason = _dominance_reason(row)
            fh.write(
                f"| {row['product_code']} | {_escape(row['name'])} | {row['bucket']} | {row['total_score']:.2f} | {row['dominated_by_code']} {_escape(row['dominated_by_name'])} | {reason} |\n"
            )

        fh.write("\n## 每桶前沿 TOP 5\n\n")
        for bucket in sorted(by_bucket):
            rows = [
                row
                for row in sorted(by_bucket[bucket], key=lambda item: item.get("total_score") or 0, reverse=True)
                if row["pareto_status"] == "frontier"
            ][:5]
            if not rows:
                continue
            fh.write(f"### {bucket}\n\n")
            fh.write("| code | name | score | ann. | stability | data | liq. | fee |\n")
            fh.write("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |\n")
            for row in rows:
                fh.write(
                    f"| {row['product_code']} | {_escape(row['name'])} | {row['total_score']:.2f} | {row['blended_annualized']:.2f}% | {row['stability_score']:.2f} | {row['data_score']:.2f} | {row['liquidity_score']:.2f} | {row['fee_score']:.2f} |\n"
                )
            fh.write("\n")


def _dominance_reason(row: dict[str, Any]) -> str:
    return "同周期内五个核心维度均不优于支配者"


def _float(value: Any) -> float | None:
    if value in ("", None):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _escape(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ")
