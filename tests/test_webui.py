from __future__ import annotations

import hashlib
import http.client
import json
import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from cmb_wealth import webui as webui_module
from cmb_wealth.db import connect, init_db
from cmb_wealth.webui import (
    DESIGN_PROFILE,
    DESIGN_VERSION,
    KIT_VERSION,
    MAX_REQUEST_BODY_BYTES,
    STATIC_ROOT,
    HostResolutionError,
    allowed_hosts_for_bind,
    load_health,
    load_status,
    magicdns_access_host,
    make_handler,
    parse_products_query,
    query_products,
    render_page,
    request_from_mapping,
    validate_bind_host,
    validate_optimize_payload,
)


def _initialized_database(path: Path) -> Path:
    with connect(path) as conn:
        init_db(conn)
        conn.execute(
            """
            INSERT INTO runs (started_at, ended_at, status, product_count)
            VALUES ('2026-07-14T07:30:39+08:00', '2026-07-14T08:20:35+08:00', 'ok', 1)
            """
        )
        conn.execute(
            """
            INSERT INTO products (
                product_code, saa_code, name, manager, public_buyable_estimate,
                first_seen_at, last_fetched_at
            ) VALUES ('P001', 'A', '测试理财', '测试发行方', 1, '2026-07-14', '2026-07-14')
            """
        )
        conn.execute(
            """
            INSERT INTO nav_points (
                product_code, saa_code, dat_typ, nav_date, unit_nav, fetched_at
            ) VALUES ('P001', 'A', 'Z', '2026-07-14', 1.0, '2026-07-14')
            """
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    return path


def test_magicdns_access_host_defaults_and_rejects_url(monkeypatch):
    monkeypatch.delenv("CMB_WEALTH_MAGICDNS_HOST", raising=False)
    assert magicdns_access_host() == "mac-mini"

    monkeypatch.setenv("CMB_WEALTH_MAGICDNS_HOST", "wealth-node")
    assert magicdns_access_host() == "wealth-node"

    monkeypatch.setenv("CMB_WEALTH_MAGICDNS_HOST", "http://unsafe.example")
    assert magicdns_access_host() == "mac-mini"


def test_status_reads_real_database_without_initializing_it(tmp_path, monkeypatch):
    database = _initialized_database(tmp_path / "wealth.sqlite3")
    monkeypatch.setenv("CMB_WEALTH_MAGICDNS_HOST", "mac-mini")
    monkeypatch.setattr(webui_module, "detect_tailscale_ip", lambda: "100.92.0.115")
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    before_mtime = database.stat().st_mtime_ns

    status = load_status(database, 8791)

    assert status["ok"] is True
    assert status["products"] == 1
    assert status["public_buyable_estimate"] == 1
    assert status["nav_points"] == 1
    assert status["latest_run"] == {
        "started_at": "2026-07-14T07:30:39+08:00",
        "ended_at": "2026-07-14T08:20:35+08:00",
        "status": "ok",
        "product_count": 1,
    }
    assert status["urls"] == {
        "local": "http://127.0.0.1:8791/",
        "tailscale": "http://mac-mini:8791/",
    }
    assert status["binds"] == {"tailscale": "100.92.0.115"}
    assert status["design_profile"] == DESIGN_PROFILE
    assert status["design_version"] == DESIGN_VERSION
    assert status["kit_version"] == KIT_VERSION
    assert status["buckets"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert database.stat().st_mtime_ns == before_mtime


def test_health_is_read_only_and_does_not_create_a_missing_database(tmp_path):
    missing = tmp_path / "missing.sqlite3"

    health = load_health(missing)

    assert health == {
        "app": "cmb-wealth-analysis",
        "database": "unavailable",
        "design_profile": DESIGN_PROFILE,
        "design_version": DESIGN_VERSION,
        "kit_version": KIT_VERSION,
        "ok": False,
    }
    assert not missing.exists()


def test_request_mapping_preserves_optimizer_contract():
    payload = validate_optimize_payload(
        {
            "total_amount": "500000",
            "max_products": "6",
            "max_product_pct": "30",
            "min_allocation": "1000",
            "max_risk": "R2",
            "use_pareto_frontier": True,
            "allowed_buckets": ["T+1/活钱", "30天"],
            "liquidity_constraints": [
                {"days": "1", "amount": "100000"},
                {"days": "30", "amount": "200000"},
            ],
        }
    )

    request = request_from_mapping(payload)

    assert request.total_amount == 500000
    assert request.max_products == 6
    assert request.max_product_pct == 0.3
    assert request.min_allocation == 1000
    assert request.max_risk_level == "R2"
    assert request.use_pareto_frontier is True
    assert request.allowed_buckets == ("T+1/活钱", "30天")
    assert request.liquidity_requirements == {1: 100000, 30: 200000}


def test_product_query_is_bounded_filtered_sorted_and_paginated(tmp_path, monkeypatch):
    rows = [
        {
            "product_code": "P001",
            "saa_code": "A",
            "name": "活钱一号",
            "manager": "甲公司",
            "bucket": "T+1/活钱",
            "risk_level": "R1",
            "total_score": 80,
        },
        {
            "product_code": "P002",
            "saa_code": "B",
            "name": "稳健二号",
            "manager": "乙公司",
            "bucket": "30天",
            "risk_level": "R2",
            "total_score": 92,
        },
        {
            "product_code": "P003",
            "saa_code": "C",
            "name": "稳健三号",
            "manager": "乙公司",
            "bucket": "30天",
            "risk_level": "R2",
            "total_score": 88,
        },
    ]
    monkeypatch.setattr(webui_module, "load_products", lambda _path: rows)
    query = parse_products_query(
        "search=%E4%B9%99%E5%85%AC%E5%8F%B8&bucket=30%E5%A4%A9&risk=R2"
        "&sort=total_score&direction=desc&limit=1&offset=1"
    )

    result = query_products(tmp_path / "unused.sqlite3", **query)

    assert result == {
        "count": 2,
        "limit": 1,
        "offset": 1,
        "products": [rows[2]],
    }


@pytest.mark.parametrize(
    "query",
    [
        "unknown=value",
        "limit=0",
        "limit=81",
        "offset=-1",
        "risk=R5",
        "bucket=unknown",
        "sort=name",
        "direction=sideways",
        "search=a&search=b",
    ],
)
def test_product_query_rejects_unknown_or_unbounded_values(query):
    with pytest.raises(ValueError):
        parse_products_query(query)


@pytest.mark.parametrize(
    "payload, message",
    [
        ([], "JSON object"),
        ({"db_path": "/tmp/private"}, "unknown optimization fields"),
        ({"total_amount": "not-a-number"}, "must be numeric"),
        ({"max_risk": "R5"}, "max_risk"),
        ({"allowed_buckets": ["unknown"]}, "unsupported"),
        ({"liquidity_constraints": [{"days": {"nested": 1}}]}, "constraint value"),
    ],
)
def test_optimize_payload_rejects_unbounded_or_unknown_shapes(payload, message):
    with pytest.raises(ValueError, match=message):
        validate_optimize_payload(payload)


def test_render_page_uses_versioned_external_apple_native_assets():
    document = render_page({"legacy": "ignored"})

    assert f'data-pui-design="{DESIGN_PROFILE}"' in document
    assert f'data-pui-design-version="{DESIGN_VERSION}"' in document
    assert 'data-pui-material="control-glass"' in document
    assert document.count('data-pui-persistent="true"') == 1
    assert 'href="/assets/tokens.css"' in document
    assert 'href="/assets/primitives.css"' in document
    assert 'href="/assets/cmb.css"' in document
    assert 'src="/assets/pui.js"' in document
    assert 'src="/assets/app.js"' in document
    assert "<style" not in document
    assert "<script>" not in document
    assert 'data-pui-panel-target="optimizer-panel"' in document
    assert 'data-pui-panel-target="products-panel"' in document
    assert 'id="optimize-form"' in document
    assert re.search(
        r'id="total-amount"[\s\S]+?min="1000"[\s\S]+?step="1000"[\s\S]+?value="500000"',
        document,
    )
    assert "http://127.0.0.1:8791" not in document

    tokens = (STATIC_ROOT / "tokens.css").read_text(encoding="utf-8")
    primitives = (STATIC_ROOT / "primitives.css").read_text(encoding="utf-8")
    project_css = (STATIC_ROOT / "cmb.css").read_text(encoding="utf-8")
    app_js = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")
    assert "Design profile: apple-native-1 / design 0.3.2" in tokens
    assert '[data-pui-material="control-glass"]' in primitives
    assert "transition: all" not in project_css
    assert "overflow-x: hidden" not in project_css
    assert "const PAGE_SIZE = 40" in app_js
    assert 'limit: String(PAGE_SIZE)' in app_js
    assert 'offset: String(offset)' in app_js
    assert "products = append ? [...products, ...nextProducts] : nextProducts" in app_js
    assert '"X-PUI-Request": "1"' in app_js


def test_bind_and_host_allowlist_keep_loopback_and_tailnet_exact(monkeypatch):
    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
    with pytest.raises(HostResolutionError, match="loopback 或当前 Tailnet"):
        validate_bind_host("0.0.0.0")

    monkeypatch.setenv("CMB_WEALTH_MAGICDNS_HOST", "mac-mini")

    def fake_runner(command: tuple[str, ...]) -> str:
        assert command == ("tailscale", "status", "--json")
        return json.dumps({"Self": {"DNSName": "mac-mini.example.ts.net."}})

    allowed = allowed_hosts_for_bind("100.92.0.115", command_runner=fake_runner)
    assert "100.92.0.115" in allowed
    assert "mac-mini" in allowed
    assert "mac-mini.example.ts.net" in allowed


def _start_server(database: Path):
    handler = make_handler(str(database), bind_host="127.0.0.1")
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _request(port: int, method: str, path: str, *, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    request_headers = {"Host": f"localhost:{port}", **(headers or {})}
    connection.request(method, path, body=body, headers=request_headers)
    response = connection.getresponse()
    payload = response.read()
    result = response.status, response.headers, payload
    connection.close()
    return result


def test_http_surfaces_serve_real_data_assets_and_security_headers(tmp_path, monkeypatch):
    database = _initialized_database(tmp_path / "wealth.sqlite3")
    monkeypatch.setattr(webui_module, "detect_tailscale_ip", lambda: "100.92.0.115")
    monkeypatch.setattr(webui_module, "load_products", lambda _path: [{"product_code": "P001"}])
    server, thread = _start_server(database)
    port = server.server_port
    try:
        status, headers, body = _request(port, "GET", "/")
        document = body.decode("utf-8")
        assert status == 200
        assert f'data-pui-design="{DESIGN_PROFILE}"' in document
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]

        status, headers, body = _request(port, "GET", "/assets/tokens.css")
        assert status == 200
        assert headers["Content-Type"] == "text/css; charset=utf-8"
        assert b"apple-native-1 / design 0.3.2" in body

        status, _, body = _request(port, "GET", "/api/status")
        payload = json.loads(body)
        assert status == 200
        assert payload["products"] == 1
        assert payload["design_profile"] == DESIGN_PROFILE

        status, _, body = _request(port, "GET", "/api/products")
        assert status == 200
        assert json.loads(body) == {
            "count": 1,
            "limit": 40,
            "offset": 0,
            "products": [{"product_code": "P001"}],
        }

        status, _, body = _request(port, "GET", "/api/products?limit=1000")
        assert status == 400
        assert "limit" in json.loads(body)["error"]

        status, _, body = _request(port, "GET", "/healthz")
        assert status == 200
        assert json.loads(body)["ok"] is True

        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/", headers={"Host": f"evil.example:{port}"})
        response = connection.getresponse()
        response.read()
        assert response.status == 403
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_optimize_endpoint_requires_same_origin_json_and_preserves_business_request(
    tmp_path,
    monkeypatch,
):
    database = _initialized_database(tmp_path / "wealth.sqlite3")
    captured = []

    class FakeResult:
        def to_dict(self):
            return {
                "method": "test",
                "allocated_amount": 500000,
                "expected_return_pct": 3.1,
                "expected_annual_income": 15500,
                "candidate_count": 2,
                "warnings": [],
                "constraints": [],
                "allocations": [],
            }

    def fake_optimize(conn, request):
        captured.append((conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], request))
        return FakeResult()

    monkeypatch.setattr(webui_module, "optimize_portfolio", fake_optimize)
    server, thread = _start_server(database)
    port = server.server_port
    payload = json.dumps(
        {
            "total_amount": "500000",
            "max_products": "6",
            "max_product_pct": "30",
            "min_allocation": "1000",
            "max_risk": "R2",
            "use_pareto_frontier": True,
            "allowed_buckets": ["T+1/活钱", "30天"],
            "liquidity_constraints": [{"days": "30", "amount": "200000"}],
        }
    )
    valid_headers = {
        "Origin": f"http://localhost:{port}",
        "Content-Type": "application/json",
        "X-PUI-Request": "1",
        "Sec-Fetch-Site": "same-origin",
    }
    try:
        status, headers, body = _request(
            port,
            "POST",
            "/api/optimize",
            body=payload,
            headers=valid_headers,
        )
        assert status == 200
        assert headers["X-Frame-Options"] == "DENY"
        assert json.loads(body)["allocated_amount"] == 500000
        assert len(captured) == 1
        assert captured[0][0] == 1
        assert captured[0][1].liquidity_requirements == {30: 200000}

        bad_headers = dict(valid_headers)
        bad_headers["Origin"] = f"http://evil.example:{port}"
        status, _, _ = _request(
            port,
            "POST",
            "/api/optimize",
            body=payload,
            headers=bad_headers,
        )
        assert status == 403
        assert len(captured) == 1

        missing_guard = dict(valid_headers)
        missing_guard.pop("X-PUI-Request")
        status, _, _ = _request(
            port,
            "POST",
            "/api/optimize",
            body=payload,
            headers=missing_guard,
        )
        assert status == 403
        assert len(captured) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_optimize_endpoint_rejects_body_over_the_fixed_limit(tmp_path):
    database = _initialized_database(tmp_path / "wealth.sqlite3")
    server, thread = _start_server(database)
    port = server.server_port
    body = b"{" + b" " * MAX_REQUEST_BODY_BYTES + b"}"
    headers = {
        "Origin": f"http://localhost:{port}",
        "Content-Type": "application/json",
        "X-PUI-Request": "1",
        "Sec-Fetch-Site": "same-origin",
    }
    try:
        status, _, payload = _request(
            port,
            "POST",
            "/api/optimize",
            body=body,
            headers=headers,
        )
        assert status == 400
        assert json.loads(payload)["error"] == "optimization payload size is invalid"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_zero_numeric_limits_are_preserved():
    request = request_from_mapping({"min_allocation": 0, "max_drawdown_pct": 0})
    assert request.min_allocation == 0
    assert request.max_drawdown_pct == 0


@pytest.mark.parametrize("fields", [
    {"max_products": "2.5"}, {"max_products": "inf"},
    {"liquidity_constraints": [{"days": "1.5", "amount": 100}]},
    {"liquidity_constraints": [{"days": 10, "amount": "nan"}]},
])
def test_invalid_limits_rejected_before_mapping(fields):
    with pytest.raises(ValueError):
        request_from_mapping(validate_optimize_payload(fields))
