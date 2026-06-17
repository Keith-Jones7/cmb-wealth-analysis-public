from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass
class NavMetric:
    product_code: str
    saa_code: str
    points: int
    first_date: str | None
    last_date: str | None
    total_return: float | None
    max_drawdown: float | None
    volatility_daily: float | None


def compute_nav_metric(conn: sqlite3.Connection, product_code: str, saa_code: str) -> NavMetric:
    rows = conn.execute(
        """
        SELECT nav_date, unit_nav
        FROM nav_points
        WHERE product_code = ? AND saa_code = ? AND dat_typ = 'Z' AND unit_nav IS NOT NULL
        ORDER BY nav_date
        """,
        (product_code, saa_code),
    ).fetchall()
    if not rows:
        return NavMetric(product_code, saa_code, 0, None, None, None, None, None)

    values = [float(row["unit_nav"]) for row in rows]
    total_return = values[-1] / values[0] - 1 if values[0] else None
    peak = values[0]
    max_drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        if peak:
            max_drawdown = min(max_drawdown, value / peak - 1)

    returns = [
        values[idx] / values[idx - 1] - 1
        for idx in range(1, len(values))
        if values[idx - 1]
    ]
    volatility_daily = _stddev(returns) if len(returns) >= 2 else None
    return NavMetric(
        product_code=product_code,
        saa_code=saa_code,
        points=len(rows),
        first_date=rows[0]["nav_date"],
        last_date=rows[-1]["nav_date"],
        total_return=total_return,
        max_drawdown=max_drawdown,
        volatility_daily=volatility_daily,
    )


def _stddev(values: list[float]) -> float:
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def database_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "products": conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        "public_buyable_estimate": conn.execute(
            "SELECT COUNT(*) FROM products WHERE public_buyable_estimate = 1"
        ).fetchone()[0],
        "nav_points": conn.execute("SELECT COUNT(*) FROM nav_points").fetchone()[0],
        "recent_nav_rows": conn.execute("SELECT COUNT(*) FROM recent_nav_rows").fetchone()[0],
        "history_performance_rows": conn.execute(
            "SELECT COUNT(*) FROM history_performance"
        ).fetchone()[0],
        "products_with_nav": conn.execute(
            "SELECT COUNT(DISTINCT product_code || '|' || saa_code) FROM nav_points"
        ).fetchone()[0],
    }


def top_candidates(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute(
        """
        WITH nav AS (
            SELECT
                product_code,
                saa_code,
                COUNT(n.nav_date) AS nav_points,
                MIN(n.nav_date) AS first_nav_date,
                MAX(n.nav_date) AS last_nav_date
            FROM nav_points n
            WHERE n.dat_typ = 'Z'
            GROUP BY product_code, saa_code
        )
        SELECT
            p.product_code,
            p.saa_code,
            p.name,
            p.risk_level,
            p.currency,
            p.term,
            p.remaining_quota_text,
            p.sale_time_text,
            p.rate_text,
            p.list_rate_text,
            p.public_status_reason,
            nav.nav_points,
            nav.first_nav_date,
            nav.last_nav_date,
            h1.net_value_change AS one_month_return,
            h1.annualized_yield AS one_month_annualized,
            h3.net_value_change AS three_month_return,
            h3.annualized_yield AS three_month_annualized,
            h6.net_value_change AS six_month_return,
            h6.annualized_yield AS six_month_annualized,
            hf.net_value_change AS since_return,
            hf.annualized_yield AS since_annualized,
            COALESCE(h6.annualized_yield, h3.annualized_yield, hf.annualized_yield, h1.annualized_yield) AS sort_annualized
        FROM products p
        JOIN nav
          ON nav.product_code = p.product_code
         AND nav.saa_code = p.saa_code
        LEFT JOIN history_performance h1
          ON h1.product_code = p.product_code AND h1.saa_code = p.saa_code AND h1.perf_type = 'A'
        LEFT JOIN history_performance h3
          ON h3.product_code = p.product_code AND h3.saa_code = p.saa_code AND h3.perf_type = 'B'
        LEFT JOIN history_performance h6
          ON h6.product_code = p.product_code AND h6.saa_code = p.saa_code AND h6.perf_type = 'C'
        LEFT JOIN history_performance hf
          ON hf.product_code = p.product_code AND hf.saa_code = p.saa_code AND hf.perf_type = 'F'
        WHERE p.public_buyable_estimate = 1
          AND (p.risk_level LIKE 'R1%' OR p.risk_level LIKE 'R2%')
          AND nav.nav_points >= 60
        ORDER BY sort_annualized DESC, six_month_return DESC, nav.nav_points DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
