from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL,
    product_count INTEGER DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS raw_responses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    product_code TEXT,
    saa_code TEXT,
    request_json TEXT,
    response_json TEXT NOT NULL,
    biz_code TEXT,
    biz_message TEXT,
    FOREIGN KEY(run_id) REFERENCES runs(id)
);

CREATE TABLE IF NOT EXISTS products (
    product_code TEXT NOT NULL,
    saa_code TEXT NOT NULL,
    name TEXT,
    list_name TEXT,
    manager TEXT,
    currency TEXT,
    risk_level TEXT,
    risk_score TEXT,
    invest_type TEXT,
    min_purchase TEXT,
    term TEXT,
    term_name TEXT,
    sale_tag TEXT,
    detail_button_tag TEXT,
    public_buyable_estimate INTEGER,
    public_status_reason TEXT,
    sale_time_text TEXT,
    remaining_quota_text TEXT,
    buy_time_name TEXT,
    buy_time_rule TEXT,
    confirm_time_rule TEXT,
    redeem_way_rule TEXT,
    pay_time_rule TEXT,
    buy_fee_rule TEXT,
    redeem_fee_rule TEXT,
    buy_count_text TEXT,
    rate_name TEXT,
    rate_text TEXT,
    list_rate_text TEXT,
    list_rate_desc TEXT,
    benchmark TEXT,
    run_date TEXT,
    run_date_text TEXT,
    performance_date TEXT,
    tags_json TEXT,
    timeline_json TEXT,
    list_raw_json TEXT,
    detail_raw_json TEXT,
    first_seen_at TEXT NOT NULL,
    last_fetched_at TEXT NOT NULL,
    PRIMARY KEY(product_code, saa_code)
);

CREATE TABLE IF NOT EXISTS nav_points (
    product_code TEXT NOT NULL,
    saa_code TEXT NOT NULL,
    dat_typ TEXT NOT NULL,
    nav_date TEXT NOT NULL,
    unit_nav REAL,
    raw_unit_nav TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(product_code, saa_code, dat_typ, nav_date)
);

CREATE TABLE IF NOT EXISTS recent_nav_rows (
    product_code TEXT NOT NULL,
    saa_code TEXT NOT NULL,
    nav_date TEXT NOT NULL,
    unit_nav REAL,
    total_nav REAL,
    net_value_change REAL,
    show_provision INTEGER,
    raw_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(product_code, saa_code, nav_date)
);

CREATE TABLE IF NOT EXISTS history_performance (
    product_code TEXT NOT NULL,
    saa_code TEXT NOT NULL,
    perf_type TEXT NOT NULL,
    time_interval TEXT,
    net_value_change REAL,
    annualized_yield REAL,
    raw_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(product_code, saa_code, perf_type)
);

CREATE TABLE IF NOT EXISTS product_extras (
    product_code TEXT NOT NULL,
    saa_code TEXT NOT NULL,
    kind TEXT NOT NULL,
    data_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY(product_code, saa_code, kind)
);

CREATE INDEX IF NOT EXISTS idx_products_public_status
    ON products(public_buyable_estimate, risk_level, term);

CREATE INDEX IF NOT EXISTS idx_nav_points_date
    ON nav_points(product_code, saa_code, nav_date);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "").replace("%", ""))
    except ValueError:
        return None


def insert_raw_response(
    conn: sqlite3.Connection,
    run_id: int,
    fetched_at: str,
    endpoint: str,
    product_code: str | None,
    saa_code: str | None,
    request: dict[str, Any] | None,
    response: dict[str, Any],
) -> None:
    biz = response.get("bizResult") or {}
    conn.execute(
        """
        INSERT INTO raw_responses (
            run_id, fetched_at, endpoint, product_code, saa_code,
            request_json, response_json, biz_code, biz_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            fetched_at,
            endpoint,
            product_code,
            saa_code,
            dumps(request or {}),
            dumps(response),
            str(biz.get("code") or ""),
            str(biz.get("message") or ""),
        ),
    )


def parse_quota_amount(text: str) -> float | None:
    text = (text or "").replace(",", "")
    import re

    number = r"([0-9]+(?:\.[0-9]+)?)\s*(亿|万)?"
    if "剩余额度" in text:
        match = re.search(r"剩余额度\s*[:：]?\s*" + number, text)
    else:
        match = re.fullmatch(r"\s*" + number + r"\s*(?:元|人民币|美元)?\s*", text)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2) or ""
    if unit == "亿":
        value *= 100_000_000
    elif unit == "万":
        value *= 10_000
    return value


def public_status(detail: dict[str, Any], list_item: dict[str, Any]) -> tuple[int, str]:
    btn_tag = str(detail.get("btnTag") or "")
    sale_tag = str(detail.get("salTag") or "")
    sale_time = str(list_item.get("salTim") or "")
    quota_text = str(list_item.get("dxsTag") or "")
    if list_item.get("sellOut") == "Y" or sale_time or parse_quota_amount(quota_text) == 0:
        return 0, "not currently available on the public sales list"
    if btn_tag == "Y" and sale_tag == "A":
        reason = "detail btnTag=Y and salTag=A"
        if quota_text:
            reason += f"; list quota: {quota_text}"
        return 1, reason
    if btn_tag == "N" or sale_tag in {"B", "C", "E"} or sale_time:
        pieces = [f"detail btnTag={btn_tag or '-'}", f"salTag={sale_tag or '-'}"]
        if sale_time:
            pieces.append(f"sale time: {sale_time}")
        if quota_text:
            pieces.append(f"quota: {quota_text}")
        return 0, "; ".join(pieces)
    return 0, f"uncertain public state: btnTag={btn_tag or '-'}, salTag={sale_tag or '-'}"


def refresh_list_status(conn: sqlite3.Connection, products: list[dict[str, Any]]) -> None:
    """Apply the full listing, even if detail refresh is limited to a sample."""
    listed = {(str(p["ripCod"]), str(p["saaCod"])): p for p in products}
    updates = []
    for row in conn.execute("SELECT product_code,saa_code,detail_button_tag,sale_tag FROM products"):
        pc, sc, btn, sale = row
        item = listed.get((pc, sc))
        if item is None:
            updates.append((0, "absent from the current public list", "", "", pc, sc))
            continue
        buyable, reason = public_status({"btnTag": btn, "salTag": sale}, item)
        updates.append((buyable, reason, str(item.get("salTim") or ""),
                        str(item.get("dxsTag") or ""), pc, sc))
    conn.executemany(
        "UPDATE products SET public_buyable_estimate=?,public_status_reason=?,"
        "sale_time_text=?,remaining_quota_text=? WHERE product_code=? AND saa_code=?", updates
    )


def upsert_product(
    conn: sqlite3.Connection,
    list_item: dict[str, Any],
    detail: dict[str, Any],
    fetched_at: str,
) -> None:
    product_code = str(list_item.get("ripCod") or detail.get("ripNbr") or detail.get("ripInn") or "")
    saa_code = str(list_item.get("saaCod") or detail.get("saaCod") or "")
    buyable, reason = public_status(detail, list_item)
    conn.execute(
        """
        INSERT INTO products (
            product_code, saa_code, name, list_name, manager, currency, risk_level, risk_score,
            invest_type, min_purchase, term, term_name, sale_tag, detail_button_tag,
            public_buyable_estimate, public_status_reason, sale_time_text, remaining_quota_text,
            buy_time_name, buy_time_rule, confirm_time_rule, redeem_way_rule, pay_time_rule,
            buy_fee_rule, redeem_fee_rule, buy_count_text, rate_name, rate_text,
            list_rate_text, list_rate_desc, benchmark, run_date, run_date_text, performance_date,
            tags_json, timeline_json, list_raw_json, detail_raw_json, first_seen_at, last_fetched_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        ON CONFLICT(product_code, saa_code) DO UPDATE SET
            name=excluded.name,
            list_name=excluded.list_name,
            manager=excluded.manager,
            currency=excluded.currency,
            risk_level=excluded.risk_level,
            risk_score=excluded.risk_score,
            invest_type=excluded.invest_type,
            min_purchase=excluded.min_purchase,
            term=excluded.term,
            term_name=excluded.term_name,
            sale_tag=excluded.sale_tag,
            detail_button_tag=excluded.detail_button_tag,
            public_buyable_estimate=excluded.public_buyable_estimate,
            public_status_reason=excluded.public_status_reason,
            sale_time_text=excluded.sale_time_text,
            remaining_quota_text=excluded.remaining_quota_text,
            buy_time_name=excluded.buy_time_name,
            buy_time_rule=excluded.buy_time_rule,
            confirm_time_rule=excluded.confirm_time_rule,
            redeem_way_rule=excluded.redeem_way_rule,
            pay_time_rule=excluded.pay_time_rule,
            buy_fee_rule=excluded.buy_fee_rule,
            redeem_fee_rule=excluded.redeem_fee_rule,
            buy_count_text=excluded.buy_count_text,
            rate_name=excluded.rate_name,
            rate_text=excluded.rate_text,
            list_rate_text=excluded.list_rate_text,
            list_rate_desc=excluded.list_rate_desc,
            benchmark=excluded.benchmark,
            run_date=excluded.run_date,
            run_date_text=excluded.run_date_text,
            performance_date=excluded.performance_date,
            tags_json=excluded.tags_json,
            timeline_json=excluded.timeline_json,
            list_raw_json=excluded.list_raw_json,
            detail_raw_json=excluded.detail_raw_json,
            last_fetched_at=excluded.last_fetched_at
        """,
        (
            product_code,
            saa_code,
            detail.get("ripSnm"),
            list_item.get("ripSnm"),
            detail.get("crpNam"),
            detail.get("ccyNbr"),
            detail.get("riskLvl") or _risk_from_list(list_item),
            detail.get("evlLvl"),
            detail.get("investTyp"),
            detail.get("sbsUqt"),
            detail.get("terDay") or list_item.get("terDay"),
            detail.get("terDayName"),
            detail.get("salTag"),
            detail.get("btnTag"),
            buyable,
            reason,
            list_item.get("salTim"),
            list_item.get("dxsTag"),
            detail.get("buyTimeName"),
            detail.get("buyTimeRule"),
            detail.get("confirmTimeRule"),
            detail.get("redeemWayRule"),
            detail.get("payTimeRule"),
            detail.get("buyFeeRule"),
            detail.get("redeemFeeRule"),
            detail.get("buySum") or list_item.get("buySum"),
            detail.get("rateName"),
            detail.get("rateText"),
            list_item.get("prdRat"),
            list_item.get("ratDes"),
            detail.get("basPrf"),
            detail.get("runDat"),
            detail.get("runDat1"),
            detail.get("prfDat"),
            dumps(list_item.get("prdTags") or []),
            dumps(detail.get("timeLineData") or {}),
            dumps(list_item),
            dumps(detail),
            fetched_at,
            fetched_at,
        ),
    )


def _risk_from_list(list_item: dict[str, Any]) -> str | None:
    prd_inf = str(list_item.get("prdInf") or "")
    if " I " in prd_inf:
        return prd_inf.split(" I ", 1)[0]
    if prd_inf.startswith("R"):
        return prd_inf.split()[0]
    return None


def insert_nav_points(
    conn: sqlite3.Connection,
    product_code: str,
    saa_code: str,
    dat_typ: str,
    points: list[Any],
    fetched_at: str,
) -> None:
    conn.executemany(
        """
        INSERT INTO nav_points (
            product_code, saa_code, dat_typ, nav_date, unit_nav, raw_unit_nav, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(product_code, saa_code, dat_typ, nav_date) DO UPDATE SET
            unit_nav=excluded.unit_nav,
            raw_unit_nav=excluded.raw_unit_nav,
            fetched_at=excluded.fetched_at
        """,
        [
            (
                product_code,
                saa_code,
                dat_typ,
                str(point[0]),
                to_float(point[1] if len(point) > 1 else None),
                str(point[1] if len(point) > 1 else ""),
                fetched_at,
            )
            for point in points
            if isinstance(point, list | tuple) and len(point) >= 2
        ],
    )


def insert_recent_nav(
    conn: sqlite3.Connection,
    product_code: str,
    saa_code: str,
    rows: list[dict[str, Any]],
    fetched_at: str,
) -> None:
    conn.executemany(
        """
        INSERT INTO recent_nav_rows (
            product_code, saa_code, nav_date, unit_nav, total_nav,
            net_value_change, show_provision, raw_json, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(product_code, saa_code, nav_date) DO UPDATE SET
            unit_nav=excluded.unit_nav,
            total_nav=excluded.total_nav,
            net_value_change=excluded.net_value_change,
            show_provision=excluded.show_provision,
            raw_json=excluded.raw_json,
            fetched_at=excluded.fetched_at
        """,
        [
            (
                product_code,
                saa_code,
                str(row.get("date") or ""),
                to_float(row.get("unitNetValue")),
                to_float(row.get("totalNetValue")),
                to_float(row.get("netValueChange")),
                1 if row.get("showProvision") else 0,
                dumps(row),
                fetched_at,
            )
            for row in rows
            if row.get("date")
        ],
    )


def insert_history_performance(
    conn: sqlite3.Connection,
    product_code: str,
    saa_code: str,
    rows: list[dict[str, Any]],
    fetched_at: str,
) -> None:
    conn.executemany(
        """
        INSERT INTO history_performance (
            product_code, saa_code, perf_type, time_interval,
            net_value_change, annualized_yield, raw_json, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(product_code, saa_code, perf_type) DO UPDATE SET
            time_interval=excluded.time_interval,
            net_value_change=excluded.net_value_change,
            annualized_yield=excluded.annualized_yield,
            raw_json=excluded.raw_json,
            fetched_at=excluded.fetched_at
        """,
        [
            (
                product_code,
                saa_code,
                str(row.get("prfTyp") or row.get("timeInterval") or ""),
                row.get("timeInterval"),
                to_float(row.get("netValueChange")),
                to_float(row.get("yeaYld")),
                dumps(row),
                fetched_at,
            )
            for row in rows
            if row.get("prfTyp") or row.get("timeInterval")
        ],
    )


def upsert_extra(
    conn: sqlite3.Connection,
    product_code: str,
    saa_code: str,
    kind: str,
    data: Any,
    fetched_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO product_extras (product_code, saa_code, kind, data_json, fetched_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(product_code, saa_code, kind) DO UPDATE SET
            data_json=excluded.data_json,
            fetched_at=excluded.fetched_at
        """,
        (product_code, saa_code, kind, dumps(data), fetched_at),
    )
