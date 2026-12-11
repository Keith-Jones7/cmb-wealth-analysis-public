from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .analysis import database_summary, top_candidates
from .client import ApiResult, CmbApiError, CmbClient
from .db import (
    connect,
    init_db,
    insert_history_performance,
    insert_nav_points,
    insert_raw_response,
    insert_recent_nav,
    upsert_extra,
    refresh_list_status,
    upsert_product,
)
from .scoring import score_products, write_markdown_report, write_scores_csv
from .pareto import analyze_pareto, load_scored, write_csv as write_pareto_csv, write_report as write_pareto_report
from .optimizer import OptimizeRequest, optimize_portfolio


DEFAULT_DB = Path("data/cmb_wealth.sqlite3")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmb-wealth")
    sub = parser.add_subparsers(dest="cmd", required=True)

    fetch = sub.add_parser("fetch", help="Fetch product list, detail, net value, and metadata.")
    fetch.add_argument("--db", default=str(DEFAULT_DB))
    fetch.add_argument("--limit", type=int, default=0, help="Limit products for testing.")
    fetch.add_argument("--sleep", type=float, default=0.05, help="Sleep between HTTP calls.")
    fetch.add_argument("--skip-extra", action="store_true", help="Skip extra metadata endpoints.")
    fetch.add_argument("--skip-recent-table", action="store_true")
    fetch.add_argument("--skip-history-performance", action="store_true")
    fetch.add_argument("--skip-nav", action="store_true")
    fetch.add_argument("--raw-dir", default="data/raw")

    summary = sub.add_parser("summary", help="Print database summary.")
    summary.add_argument("--db", default=str(DEFAULT_DB))

    export = sub.add_parser("export-candidates", help="Export a simple candidate CSV.")
    export.add_argument("--db", default=str(DEFAULT_DB))
    export.add_argument("--out", default="reports/candidates.csv")
    export.add_argument("--limit", type=int, default=50)

    score = sub.add_parser("score", help="Score products and export ranking reports.")
    score.add_argument("--db", default=str(DEFAULT_DB))
    score.add_argument("--csv", default="reports/scored_products.csv")
    score.add_argument("--md", default="reports/top10_scored.md")
    score.add_argument("--currency", default="元")
    score.add_argument("--min-nav-points", type=int, default=60)
    score.add_argument("--top", type=int, default=10)

    pareto = sub.add_parser("pareto", help="Analyze Pareto-dominated products from score CSV.")
    pareto.add_argument("--input", default="reports/scored_products.csv")
    pareto.add_argument("--csv", default="reports/pareto_products.csv")
    pareto.add_argument("--md", default="reports/pareto_dominance.md")
    pareto.add_argument("--group-key", default="bucket", help="Group before dominance check; empty for global.")

    optimize = sub.add_parser("optimize", help="Optimize a portfolio from current CMB wealth candidates.")
    optimize.add_argument("--db", default=str(DEFAULT_DB))
    optimize.add_argument("--total", type=float, required=True, help="Total amount to allocate.")
    optimize.add_argument("--liquidity-1d", type=float, default=0)
    optimize.add_argument("--liquidity-7d", type=float, default=0)
    optimize.add_argument("--liquidity-30d", type=float, default=0)
    optimize.add_argument("--liquidity-90d", type=float, default=0)
    optimize.add_argument("--max-products", type=int, default=6)
    optimize.add_argument("--max-product-pct", type=float, default=0.35, help="Per-product cap. Accepts 0.35 or 35.")
    optimize.add_argument("--min-allocation", type=float, default=1000)
    optimize.add_argument("--max-risk", default="R2")
    optimize.add_argument("--include-dominated", action="store_true")
    optimize.add_argument("--max-drawdown-pct", type=float)
    optimize.add_argument("--max-volatility-pct", type=float)
    optimize.add_argument("--bucket", action="append", default=[], help="Allowed bucket; repeatable.")
    optimize.add_argument("--json", action="store_true")

    status = sub.add_parser("probe-button-status", help="Probe login-gated button-status endpoint.")
    status.add_argument("product_code")
    status.add_argument("saa_code")
    status.add_argument("--db", default=str(DEFAULT_DB))
    status.add_argument("--sleep", type=float, default=0.05)

    args = parser.parse_args(argv)
    if args.cmd == "fetch":
        return run_fetch(args)
    elif args.cmd == "summary":
        run_summary(args)
    elif args.cmd == "export-candidates":
        run_export_candidates(args)
    elif args.cmd == "score":
        run_score(args)
    elif args.cmd == "pareto":
        run_pareto(args)
    elif args.cmd == "optimize":
        run_optimize(args)
    elif args.cmd == "probe-button-status":
        run_probe_button_status(args)
    return 0


def run_fetch(args: argparse.Namespace) -> int:
    conn = connect(args.db)
    init_db(conn)
    client = CmbClient(sleep_seconds=args.sleep)
    started = now_iso()
    run_id = conn.execute(
        "INSERT INTO runs (started_at, status, notes) VALUES (?, ?, ?)",
        (started, "running", "fetch"),
    ).lastrowid
    conn.commit()
    raw_dir = Path(args.raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = raw_dir / f"alllist-{started.replace(':', '').replace('+', '_')}.jsonl"
    errors: list[dict[str, Any]] = []

    try:
        products, list_responses = client.iter_all_products()
        fetched_at = now_iso()
        with snapshot_path.open("w", encoding="utf-8") as fh:
            for result in list_responses:
                insert_raw_response(
                    conn,
                    run_id,
                    fetched_at,
                    result.endpoint,
                    None,
                    None,
                    result.payload,
                    result.response,
                )
                fh.write(json.dumps(result.response, ensure_ascii=False) + "\n")
        refresh_list_status(conn, products)
        conn.commit()
        if args.limit:
            products = products[: args.limit]

        total = len(products)
        print(f"fetched product list: {total}")
        for idx, item in enumerate(products, 1):
            product_code = str(item.get("ripCod") or "")
            saa_code = str(item.get("saaCod") or "")
            if not product_code or not saa_code:
                continue
            try:
                fetch_product(
                    conn=conn,
                    client=client,
                    run_id=run_id,
                    list_item=item,
                    fetched_at=now_iso(),
                    skip_extra=args.skip_extra,
                    skip_recent_table=args.skip_recent_table,
                    skip_history_performance=args.skip_history_performance,
                    skip_nav=args.skip_nav,
                )
            except Exception as exc:
                errors.append(
                    {
                        "product_code": product_code,
                        "saa_code": saa_code,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    }
                )
            if idx % 50 == 0 or idx == total:
                conn.commit()
                print(f"progress {idx}/{total} errors={len(errors)}", flush=True)

        ended = now_iso()
        conn.execute(
            """
            UPDATE runs
            SET ended_at = ?, status = ?, product_count = ?, notes = ?
            WHERE id = ?
            """,
            (
                ended,
                "ok" if not errors else "partial",
                total,
                json.dumps({"errors": errors[:100]}, ensure_ascii=False),
                run_id,
            ),
        )
        conn.commit()
        print(json.dumps(database_summary(conn), ensure_ascii=False, indent=2))
        if errors:
            print(f"errors: {len(errors)}; first errors: {json.dumps(errors[:5], ensure_ascii=False)}")
        return 1 if errors else 0
    except Exception as exc:
        conn.execute(
            "UPDATE runs SET ended_at = ?, status = ?, notes = ? WHERE id = ?",
            (now_iso(), "failed", f"{type(exc).__name__}: {exc}", run_id),
        )
        conn.commit()
        raise
    finally:
        conn.close()


def fetch_product(
    conn: sqlite3.Connection,
    client: CmbClient,
    run_id: int,
    list_item: dict[str, Any],
    fetched_at: str,
    skip_extra: bool,
    skip_recent_table: bool,
    skip_history_performance: bool,
    skip_nav: bool,
) -> None:
    product_code = str(list_item.get("ripCod") or "")
    saa_code = str(list_item.get("saaCod") or "")

    detail_result = client.product_detail(product_code, saa_code)
    record_raw(conn, run_id, fetched_at, product_code, saa_code, detail_result)
    if detail_result.code != 200 or not isinstance(detail_result.data, dict):
        raise CmbApiError(f"detail failed {detail_result.code}: {detail_result.message}")
    detail = detail_result.data
    upsert_product(conn, list_item, detail, fetched_at)

    failed: list[str] = []
    if not skip_nav:
        nav_result = client.nav_chart(product_code, saa_code, "Z")
        record_raw(conn, run_id, fetched_at, product_code, saa_code, nav_result)
        if nav_result.code == 200 and isinstance(nav_result.data, dict) and isinstance(nav_result.data.get("nets"), list):
            nav_data = nav_result.data
            insert_nav_points(
                conn,
                product_code,
                saa_code,
                "Z",
                nav_data.get("nets") or [],
                fetched_at,
            )
        else:
            failed.append(f"NAV: {nav_result.code} {nav_result.message} (expected nets list)")

    if not skip_recent_table:
        recent_result = client.recent_nav_table(product_code, saa_code)
        record_raw(conn, run_id, fetched_at, product_code, saa_code, recent_result)
        if recent_result.code == 200 and isinstance(recent_result.data, list):
            insert_recent_nav(conn, product_code, saa_code, recent_result.data, fetched_at)
        else:
            failed.append(f"recent NAV: {recent_result.code} {recent_result.message} (expected row list)")

    if not skip_history_performance:
        perf_result = client.history_performance(product_code, saa_code)
        record_raw(conn, run_id, fetched_at, product_code, saa_code, perf_result)
        if perf_result.code == 200 and isinstance(perf_result.data, dict) and isinstance(perf_result.data.get("list"), list):
            insert_history_performance(
                conn,
                product_code,
                saa_code,
                perf_result.data.get("list") or [],
                fetched_at,
            )
            upsert_extra(conn, product_code, saa_code, "history_performance_meta", perf_result.data, fetched_at)
        else:
            failed.append(f"performance: {perf_result.code} {perf_result.message} (expected list)")

    if not skip_extra:
        for kind, call in (
            ("invest_info", lambda: client.invest_info(product_code, saa_code)),
            ("explain_view", lambda: client.explain_view(product_code)),
        ):
            try:
                result = call()
                record_raw(conn, run_id, fetched_at, product_code, saa_code, result)
                if result.code == 200:
                    upsert_extra(conn, product_code, saa_code, kind, result.data or result.message, fetched_at)
            except Exception as exc:
                upsert_extra(
                    conn,
                    product_code,
                    saa_code,
                    f"{kind}_error",
                    {"error": type(exc).__name__, "message": str(exc)},
                    fetched_at,
                )

    if failed:
        raise CmbApiError("; ".join(failed))


def record_raw(
    conn: sqlite3.Connection,
    run_id: int,
    fetched_at: str,
    product_code: str | None,
    saa_code: str | None,
    result: ApiResult,
) -> None:
    insert_raw_response(
        conn,
        run_id,
        fetched_at,
        result.endpoint,
        product_code,
        saa_code,
        result.payload,
        result.response,
    )


def run_summary(args: argparse.Namespace) -> None:
    conn = connect(args.db)
    try:
        print(json.dumps(database_summary(conn), ensure_ascii=False, indent=2))
        rows = conn.execute(
            """
            SELECT risk_level, public_buyable_estimate, COUNT(*) AS cnt
            FROM products
            GROUP BY risk_level, public_buyable_estimate
            ORDER BY cnt DESC
            LIMIT 20
            """
        ).fetchall()
        for row in rows:
            print(dict(row))
    finally:
        conn.close()


def run_export_candidates(args: argparse.Namespace) -> None:
    conn = connect(args.db)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = top_candidates(conn, args.limit)
    try:
        with out.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(rows[0].keys() if rows else [])
            for row in rows:
                writer.writerow([row[key] for key in row.keys()])
        print(f"wrote {out} rows={len(rows)}")
    finally:
        conn.close()


def run_score(args: argparse.Namespace) -> None:
    conn = connect(args.db)
    try:
        items = score_products(
            conn,
            currency=args.currency,
            min_nav_points=args.min_nav_points,
        )
        write_scores_csv(items, args.csv)
        write_markdown_report(items, args.md, top_n=args.top)
        print(f"scored products={len(items)}")
        print(f"wrote {args.csv}")
        print(f"wrote {args.md}")
    finally:
        conn.close()


def run_pareto(args: argparse.Namespace) -> None:
    rows = load_scored(args.input)
    result = analyze_pareto(rows, group_key=args.group_key)
    write_pareto_csv(result.rows, args.csv)
    write_pareto_report(result, args.md)
    print(f"products={len(result.rows)} frontier={len(result.frontier)} dominated={len(result.dominated)}")
    print(f"wrote {args.csv}")
    print(f"wrote {args.md}")


def run_optimize(args: argparse.Namespace) -> None:
    max_product_pct = args.max_product_pct / 100 if args.max_product_pct > 1 else args.max_product_pct
    request = OptimizeRequest(
        total_amount=args.total,
        liquidity_1d=args.liquidity_1d,
        liquidity_7d=args.liquidity_7d,
        liquidity_30d=args.liquidity_30d,
        liquidity_90d=args.liquidity_90d,
        max_products=args.max_products,
        max_product_pct=max_product_pct,
        min_allocation=args.min_allocation,
        max_risk_level=args.max_risk,
        use_pareto_frontier=not args.include_dominated,
        max_drawdown_pct=args.max_drawdown_pct,
        max_volatility_pct=args.max_volatility_pct,
        allowed_buckets=tuple(args.bucket or ()),
    )
    conn = connect(args.db)
    try:
        result = optimize_portfolio(conn, request)
    finally:
        conn.close()
    data = result.to_dict()
    if args.json:
        print(result.to_json())
        return
    print("组合优化结果")
    print(f"候选产品：{data['candidate_count']}，方法：{data['method']}")
    print(f"已分配：{data['allocated_amount']:.2f}，未分配：{data['unallocated_amount']:.2f}")
    print(
        f"预期年化：{data['expected_return_pct']:.4f}% ，"
        f"预期年收益：{data['expected_annual_income']:.2f}"
    )
    print(
        f"加权最大回撤：{data['weighted_drawdown_pct']:.4f}% ，"
        f"加权波动率：{data['weighted_volatility_pct']:.4f}%"
    )
    if data["warnings"]:
        print("警告：")
        for warning in data["warnings"]:
            print(f"- {warning}")
    print("约束：")
    for constraint in data["constraints"]:
        flag = "OK" if constraint["ok"] else "FAIL"
        print(f"- {flag} {constraint['name']}: {constraint['available']} / {constraint['required']}")
    print("配置：")
    for line in data["allocations"]:
        print(
            f"- {line['product_code']} {line['name']} | {line['amount']:.2f} "
            f"({line['weight_pct']:.2f}%) | {line['bucket']} | "
            f"{line['expected_return_pct']:.4f}%"
        )


def run_probe_button_status(args: argparse.Namespace) -> None:
    conn = connect(args.db)
    client = CmbClient(sleep_seconds=args.sleep)
    row = conn.execute(
        """
        SELECT currency, json_extract(detail_raw_json, '$.jjbTag') AS jjb_tag
        FROM products
        WHERE product_code = ? AND saa_code = ?
        """,
        (args.product_code, args.saa_code),
    ).fetchone()
    ccy_nbr = row["currency"] if row else ""
    jjb_tag = row["jjb_tag"] if row else ""
    result = client.button_status(args.product_code, args.saa_code, ccy_nbr or "", jjb_tag or "")
    print(json.dumps(result.response, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
