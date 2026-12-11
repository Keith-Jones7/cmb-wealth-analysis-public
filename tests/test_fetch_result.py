"""Public-API failures must survive the CLI boundary (no network or real DB)."""
import json
import sqlite3
from unittest.mock import Mock

import pytest

from cmb_wealth import cli
from cmb_wealth.client import ApiResult


def reply(name, code, data):
    return ApiResult(name, {}, {"bizResult": {"code": code, "message": "fixture", "data": data}})


def client_fixture(monkeypatch):
    client = Mock()
    monkeypatch.setattr(cli, "CmbClient", lambda **kw: client)
    client.iter_all_products.return_value = ([{"ripCod": "P", "saaCod": "S"}], [])
    client.product_detail.return_value = reply("detail", 200, {"btnTag": "Y", "salTag": "A"})
    client.nav_chart.return_value = reply("nav", 200, {"nets": []})
    client.recent_nav_table.return_value = reply("recent", 200, [])
    client.history_performance.return_value = reply("perf", 200, {"list": []})
    return client


@pytest.mark.parametrize(("method","code","data"), [
    ("nav_chart", 503, None), ("recent_nav_table", 503, None),
    ("history_performance", 503, None), ("nav_chart", 200, {}),
    ("recent_nav_table", 200, {}), ("history_performance", 200, {"list": {}}),
])
def test_cli_partial_on_required_endpoint_error(tmp_path, monkeypatch, method, code, data):
    client = client_fixture(monkeypatch)
    getattr(client, method).return_value = reply("fixture-failure", code, data)
    db = tmp_path / "test.sqlite"
    assert cli.main(["fetch", "--db", str(db), "--raw-dir", str(tmp_path / "raw"), "--skip-extra"]) != 0
    with sqlite3.connect(db) as conn:
        status, notes = conn.execute("select status,notes from runs").fetchone()
        assert status == "partial" and json.loads(notes)["errors"][0]["product_code"] == "P"
        assert conn.execute("select count(*) from raw_responses where endpoint='fixture-failure'").fetchone()[0] == 1
    assert client.history_performance.call_count == 1


def test_successful_empty_or_skipped_endpoint_is_not_a_failure(tmp_path, monkeypatch):
    client = client_fixture(monkeypatch)
    client.nav_chart.side_effect = AssertionError("skipped")
    assert cli.main(["fetch", "--db", str(tmp_path / "db"), "--raw-dir", str(tmp_path / "raw"),
                     "--skip-extra", "--skip-nav"]) == 0


def test_current_inventory_after_limited_fetch_and_quota_digits(tmp_path, monkeypatch):
    from cmb_wealth.db import connect, init_db, upsert_product
    from cmb_wealth.scoring import _load_products, status_notes

    client = client_fixture(monkeypatch)
    db = tmp_path / "db"
    def item(pc, quota):
        return {"ripCod": pc, "saaCod": "S", "dxsTag": "剩余额度 " + quota + "元",
                "prdInf": "R2 I fixture", "ccyNam": "元"}
    detail = {"btnTag": "Y", "salTag": "A"}
    with connect(str(db)) as conn:
        init_db(conn)
        for pc in ["absent", "ten", "zero", "tiny", "sold"]:
            upsert_product(conn, item(pc, "100.00"), detail, "earlier")
        conn.execute("update products set currency='元',risk_level='R2'")
    client.iter_all_products.return_value = ([item("only-detail", "1"), item("ten", "10.00"),
                                              item("zero","0.00"), item("tiny", "0.001"),
                                              {**item("sold","100"), "sellOut":"Y"}], [])
    assert cli.main(["fetch","--db",str(db),"--raw-dir",str(tmp_path / "raw"),
                     "--limit","1","--skip-nav","--skip-recent-table","--skip-history-performance","--skip-extra"]) == 0
    with connect(str(db)) as conn:
        rows = _load_products(conn, "元", ("R2",))
        assert {r["product_code"] for r in rows} == {"ten","tiny"}
        assert all("需复核" not in status_notes(r) for r in rows)
        assert conn.execute("select public_buyable_estimate from products where product_code='absent'").fetchone()[0] == 0
        assert conn.execute("select count(*) from products").fetchone()[0] == 6


def test_incomplete_public_listing_never_returns_partial_inventory(monkeypatch):
    from cmb_wealth.client import CmbApiError, CmbClient
    client = CmbClient(sleep_seconds=0)
    monkeypatch.setattr(client, "post", lambda *a: reply("list", 200, {"yDalCod": "Y", "prdList": []}))
    with pytest.raises(CmbApiError, match="empty nonterminal"):
        client.iter_all_products()


@pytest.mark.parametrize(("value", "expected"),[("0.00元",0),("10.00美元",10),("20万",200000),
                                               ("剩余额度：10.00元",10),("",None)])
def test_quota_text_is_numeric_not_a_zero_substring(value, expected):
    from cmb_wealth.db import parse_quota_amount
    assert parse_quota_amount(value) == expected


def test_empty_first_page_is_not_an_inventory(monkeypatch):
    from cmb_wealth.client import CmbApiError, CmbClient

    client = CmbClient(sleep_seconds=0)
    empty = reply("list", 200, {"prdList": []})
    monkeypatch.setattr(client, "post", lambda *a: empty)
    with pytest.raises(CmbApiError, match="no products"):
        client.iter_all_products()

    item = {"ripCod": "P", "saaCod": "S"}
    pages = iter([reply("list", 200, {"yDalCod": "Y", "prdList": [item]}), empty])
    monkeypatch.setattr(client, "post", lambda *a: next(pages))
    assert client.iter_all_products()[0] == [item]
