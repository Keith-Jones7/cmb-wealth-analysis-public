from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import re
import socket
import sqlite3
import subprocess
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .optimizer import (
    OptimizeRequest,
    liquidity_pair,
    normalize_product_codes,
    normalize_quota_overrides,
    optimize_portfolio,
    parse_quota_amount,
)
from .scoring import score_products
from .webui_security import (
    normalize_allowed_hosts,
    security_response_headers,
    validate_host_headers,
    validate_mutation_headers,
)


DEFAULT_DB = Path("data/cmb_wealth.sqlite3")
DEFAULT_PORT = 8792
DEFAULT_BUCKETS = ["T+1/活钱", "7-14天", "30天", "90天", "180天", "270天", "1年左右"]
DEFAULT_MAGICDNS_HOST = "mac-mini"
MAGICDNS_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
TAILSCALE_IPV4_NETWORK = ipaddress.ip_network("100.64.0.0/10")
KIT_VERSION = "0.2.3"
DESIGN_PROFILE = "apple-native-1"
DESIGN_VERSION = "0.3.2"
STATIC_ROOT = Path(__file__).with_name("webui_static")
STATIC_ASSETS = {
    "/assets/tokens.css": ("tokens.css", "text/css; charset=utf-8"),
    "/assets/primitives.css": ("primitives.css", "text/css; charset=utf-8"),
    "/assets/cmb.css": ("cmb.css", "text/css; charset=utf-8"),
    "/assets/pui.js": ("pui.js", "text/javascript; charset=utf-8"),
    "/assets/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_REQUEST_BODY_BYTES = 64 * 1024
PRODUCT_PAGE_SIZE = 40
MAX_PRODUCT_PAGE_SIZE = 80
PRODUCT_QUERY_FIELDS = {"bucket", "direction", "limit", "offset", "risk", "search", "sort"}
PRODUCT_SORT_FIELDS = {
    "annualized_vol_pct",
    "blended_annualized",
    "lock_days",
    "max_drawdown_pct",
    "nav_points",
    "quota_amount",
    "six_month_annualized",
    "total_score",
}
PRODUCT_NUMERIC_SORT_FIELDS = PRODUCT_SORT_FIELDS
OPTIMIZE_FIELDS = {
    "allowed_buckets",
    "excluded_product_codes",
    "liquidity_1d",
    "liquidity_7d",
    "liquidity_30d",
    "liquidity_90d",
    "liquidity_constraints",
    "max_drawdown_pct",
    "max_product_pct",
    "max_products",
    "max_risk",
    "max_volatility_pct",
    "min_allocation",
    "quota_overrides",
    "total_amount",
    "use_pareto_frontier",
}
NUMERIC_FIELDS = {
    "liquidity_1d",
    "liquidity_7d",
    "liquidity_30d",
    "liquidity_90d",
    "max_drawdown_pct",
    "max_product_pct",
    "max_products",
    "max_volatility_pct",
    "min_allocation",
    "total_amount",
}
CommandRunner = Callable[[tuple[str, ...]], str]


class HostResolutionError(RuntimeError):
    """Raised when the WebUI bind address is outside the documented boundary."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cmb-wealth-webui")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        help="额外允许的精确 Host 名称；可重复。",
    )
    args = parser.parse_args(argv)
    try:
        run_server(
            host=args.host,
            port=args.port,
            db_path=args.db,
            allowed_hosts=args.allowed_host,
        )
    except HostResolutionError as exc:
        parser.error(str(exc))
    return 0


def run_server(
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    db_path: str | Path = DEFAULT_DB,
    allowed_hosts: Sequence[str] = (),
) -> None:
    bind_host = validate_bind_host(host)
    handler = make_handler(
        str(db_path),
        bind_host=bind_host,
        allowed_hosts=allowed_hosts,
    )
    server = ThreadingHTTPServer((bind_host, port), handler)
    print(f"CMB Wealth Web UI: http://{bind_host}:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return


def make_handler(
    db_path: str,
    *,
    bind_host: str = "127.0.0.1",
    allowed_hosts: Sequence[str] = (),
):
    host_allowlist = allowed_hosts_for_bind(bind_host, extra_hosts=allowed_hosts)

    class Handler(BaseHTTPRequestHandler):
        server_version = "CMBWealthWebUI/0.3"
        sys_version = ""

        def end_headers(self) -> None:
            for key, value in security_response_headers(KIT_VERSION).items():
                self.send_header(key, value)
            super().end_headers()

        def _enforce_host(self) -> tuple[str, int] | None:
            try:
                return validate_host_headers(
                    self.headers,
                    allowed_hosts=host_allowlist,
                    server_port=int(self.server.server_port),
                )
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return None

        def do_GET(self) -> None:  # noqa: N802
            if self._enforce_host() is None:
                return
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path in {"", "/", "/index.html"}:
                    self._send_html(render_page())
                    return
                if path in STATIC_ASSETS:
                    filename, content_type = STATIC_ASSETS[path]
                    self._send_bytes(
                        (STATIC_ROOT / filename).read_bytes(),
                        content_type=content_type,
                    )
                    return
                if path == "/healthz":
                    payload = load_health(db_path)
                    status = HTTPStatus.OK if payload["ok"] else HTTPStatus.SERVICE_UNAVAILABLE
                    self._send_json(payload, status=status)
                    return
                if path == "/api/status":
                    self._send_json(load_status(db_path, int(self.server.server_port)))
                    return
                if path == "/api/products":
                    query = parse_products_query(parsed.query)
                    self._send_json(query_products(db_path, **query))
                    return
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return
            except (OSError, sqlite3.Error) as exc:
                self._send_json(
                    {"error": f"数据源不可用：{exc}"},
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
                return
            except Exception as exc:  # noqa: BLE001 - return a bounded local API error.
                self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            request_authority = self._enforce_host()
            if request_authority is None:
                return
            parsed = urlparse(self.path)
            if parsed.path not in {"/optimize", "/api/optimize"}:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            try:
                validate_mutation_headers(
                    self.headers,
                    request_authority=request_authority,
                )
                values = validate_optimize_payload(self._read_json_body())
                request = request_from_mapping(values)
                with connect_readonly(db_path) as conn:
                    result = optimize_portfolio(conn, request)
                self._send_json(result.to_dict())
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, sqlite3.Error) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            except Exception as exc:  # noqa: BLE001 - optimizer errors are user-visible here.
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

        def _reject_unsupported_mutation(self) -> None:
            if self._enforce_host() is None:
                return
            self._send_json({"error": "method not allowed"}, status=HTTPStatus.METHOD_NOT_ALLOWED)

        do_DELETE = _reject_unsupported_mutation
        do_PATCH = _reject_unsupported_mutation
        do_PUT = _reject_unsupported_mutation

        def _read_json_body(self) -> object:
            content_lengths = self.headers.get_all("Content-Length") or []
            if len(content_lengths) != 1 or not content_lengths[0].isdigit():
                raise ValueError("exactly one valid Content-Length header is required")
            length = int(content_lengths[0])
            if length <= 0 or length > MAX_REQUEST_BODY_BYTES:
                raise ValueError("optimization payload size is invalid")
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _send_bytes(
            self,
            body: bytes,
            *,
            content_type: str,
            status: HTTPStatus = HTTPStatus.OK,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # Browser verification intentionally closes short-lived pages;
                # a disconnected reader is not an application failure.
                return

        def _send_html(self, body: str, *, status: HTTPStatus = HTTPStatus.OK) -> None:
            self._send_bytes(
                body.encode("utf-8"),
                content_type="text/html; charset=utf-8",
                status=status,
            )

        def _send_json(
            self,
            data: Mapping[str, Any],
            *,
            status: HTTPStatus = HTTPStatus.OK,
        ) -> None:
            self._send_bytes(
                json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                content_type="application/json; charset=utf-8",
                status=status,
            )

        def log_message(self, fmt: str, *args: object) -> None:
            return

    return Handler


def connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"数据库不存在：{path}")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_health(db_path: str | Path) -> dict[str, Any]:
    try:
        with connect_readonly(db_path) as conn:
            conn.execute("SELECT 1").fetchone()
    except (OSError, sqlite3.Error):
        ok = False
    else:
        ok = True
    return {
        "app": "cmb-wealth-analysis",
        "database": "ready" if ok else "unavailable",
        "design_profile": DESIGN_PROFILE,
        "design_version": DESIGN_VERSION,
        "kit_version": KIT_VERSION,
        "ok": ok,
    }


def load_status(db_path: str | Path, port: int) -> dict[str, Any]:
    with connect_readonly(db_path) as conn:
        latest_run = conn.execute(
            "SELECT started_at, ended_at, status, product_count FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        nav_points = conn.execute("SELECT COUNT(*) FROM nav_points").fetchone()[0]
        buyable = conn.execute(
            "SELECT COUNT(*) FROM products WHERE public_buyable_estimate = 1"
        ).fetchone()[0]
    tailscale_ip = detect_tailscale_ip()
    magicdns_host = magicdns_access_host()
    return {
        "buckets": DEFAULT_BUCKETS,
        "design_profile": DESIGN_PROFILE,
        "design_version": DESIGN_VERSION,
        "kit_version": KIT_VERSION,
        "latest_run": dict(latest_run) if latest_run else None,
        "nav_points": nav_points,
        "ok": True,
        "products": products,
        "public_buyable_estimate": buyable,
        "urls": {
            "local": f"http://127.0.0.1:{port}/",
            "tailscale": f"http://{magicdns_host}:{port}/",
        },
        "binds": {"tailscale": tailscale_ip},
    }


def load_products(db_path: str | Path) -> list[dict[str, Any]]:
    with connect_readonly(db_path) as conn:
        manager_map = {
            (row["product_code"], row["saa_code"]): row["manager"] or ""
            for row in conn.execute("SELECT product_code, saa_code, manager FROM products")
        }
        items = score_products(conn, currency="元", risk_prefixes=("R1", "R2", "R3"), min_nav_points=60)
    rows: list[dict[str, Any]] = []
    for item in items:
        row = item.as_row()
        key = (item.product_code, item.saa_code)
        row["manager"] = manager_map.get(key, "")
        row["quota_amount"] = parse_quota_amount(item.remaining_quota_text)
        row["maturity_like"] = item.maturity_like
        rows.append(row)
    return rows


def parse_products_query(query: str) -> dict[str, Any]:
    values = parse_qs(query, keep_blank_values=True, strict_parsing=False)
    unknown = set(values) - PRODUCT_QUERY_FIELDS
    if unknown:
        raise ValueError(f"unknown product query fields: {', '.join(sorted(unknown))}")
    if any(len(items) != 1 for items in values.values()):
        raise ValueError("product query fields must appear exactly once")

    def scalar(name: str, default: str = "") -> str:
        value = (values.get(name) or [default])[0].strip()
        if len(value) > 100:
            raise ValueError(f"product query field is too long: {name}")
        return value

    try:
        limit = int(scalar("limit", str(PRODUCT_PAGE_SIZE)))
        offset = int(scalar("offset", "0"))
    except ValueError as exc:
        raise ValueError("product limit and offset must be integers") from exc
    if not 1 <= limit <= MAX_PRODUCT_PAGE_SIZE:
        raise ValueError(f"product limit must be between 1 and {MAX_PRODUCT_PAGE_SIZE}")
    if not 0 <= offset <= 100_000:
        raise ValueError("product offset is outside the supported range")

    bucket = scalar("bucket")
    if bucket and bucket not in DEFAULT_BUCKETS:
        raise ValueError("unsupported product bucket")
    risk = scalar("risk")
    if risk and risk not in {"R1", "R2", "R3"}:
        raise ValueError("unsupported product risk")
    sort = scalar("sort", "total_score")
    if sort not in PRODUCT_SORT_FIELDS:
        raise ValueError("unsupported product sort field")
    direction = scalar("direction", "desc")
    if direction not in {"asc", "desc"}:
        raise ValueError("unsupported product sort direction")
    return {
        "bucket": bucket,
        "direction": direction,
        "limit": limit,
        "offset": offset,
        "risk": risk,
        "search": scalar("search"),
        "sort": sort,
    }


def query_products(
    db_path: str | Path,
    *,
    bucket: str = "",
    direction: str = "desc",
    limit: int = PRODUCT_PAGE_SIZE,
    offset: int = 0,
    risk: str = "",
    search: str = "",
    sort: str = "total_score",
) -> dict[str, Any]:
    rows = load_products(db_path)
    needle = search.casefold()
    filtered = [
        item
        for item in rows
        if (not bucket or item.get("bucket") == bucket)
        and (not risk or str(item.get("risk_level") or "").startswith(risk))
        and (
            not needle
            or needle
            in " ".join(
                str(item.get(field) or "")
                for field in ("product_code", "saa_code", "name", "manager")
            ).casefold()
        )
    ]

    def sortable(item: Mapping[str, Any]) -> tuple[bool, float | str]:
        value = item.get(sort)
        missing = value is None or value == ""
        if sort in PRODUCT_NUMERIC_SORT_FIELDS:
            try:
                normalized: float | str = float(str(value).replace(",", ""))
            except (TypeError, ValueError):
                missing = True
                normalized = 0.0
        else:
            normalized = str(value or "").casefold()
        return missing, normalized

    present = [item for item in filtered if not sortable(item)[0]]
    missing = [item for item in filtered if sortable(item)[0]]
    present.sort(key=lambda item: sortable(item)[1], reverse=direction == "desc")
    ordered = present + missing
    return {
        "count": len(ordered),
        "limit": limit,
        "offset": offset,
        "products": ordered[offset : offset + limit],
    }


def validate_optimize_payload(payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("optimization payload must be a JSON object")
    unknown = set(payload) - OPTIMIZE_FIELDS
    if unknown:
        raise ValueError(f"unknown optimization fields: {', '.join(sorted(unknown))}")

    for key, value in payload.items():
        if key == "allowed_buckets":
            if not isinstance(value, list) or len(value) > len(DEFAULT_BUCKETS):
                raise ValueError("allowed_buckets must be a bounded list")
            if any(not isinstance(item, str) or item not in DEFAULT_BUCKETS for item in value):
                raise ValueError("allowed_buckets contains an unsupported value")
            continue
        if key == "liquidity_constraints":
            if not isinstance(value, list) or len(value) > 20:
                raise ValueError("liquidity_constraints must be a bounded list")
            for item in value:
                if not isinstance(item, dict) or set(item) - {"days", "amount"}:
                    raise ValueError("invalid liquidity constraint")
                if any(isinstance(part, (dict, list, bool)) for part in item.values()):
                    raise ValueError("invalid liquidity constraint value")
                if any(len(str(part)) > 64 for part in item.values()):
                    raise ValueError("liquidity constraint value is too long")
            continue
        if isinstance(value, (dict, list)):
            raise ValueError(f"invalid scalar value for {key}")
        if len(str(value)) > 4096:
            raise ValueError(f"value is too long for {key}")
        if key in NUMERIC_FIELDS and str(value).strip():
            try:
                number = float(str(value).replace(",", ""))
                if not math.isfinite(number):
                    raise ValueError("non-finite limit")
            except ValueError as exc:
                raise ValueError(f"{key} must be numeric") from exc

    risk = str(payload.get("max_risk") or "R2")
    if risk not in {"R1", "R2", "R3"}:
        raise ValueError("max_risk must be R1, R2, or R3")
    return payload


def request_from_mapping(values: Mapping[str, Any]) -> OptimizeRequest:
    buckets = values.get("allowed_buckets") or []
    if isinstance(buckets, str):
        buckets = [buckets]
    if isinstance(buckets, list) and buckets and isinstance(buckets[0], list):
        buckets = buckets[0]
    pct = to_float(first(values, "max_product_pct"), 30)
    if pct > 1:
        pct = pct / 100
    count = to_float(first(values, "max_products"), 6)
    if not float(count).is_integer():
        raise ValueError("最多产品数量必须为整数")
    return OptimizeRequest(
        total_amount=to_float(first(values, "total_amount")),
        liquidity_1d=to_float(first(values, "liquidity_1d")),
        liquidity_7d=to_float(first(values, "liquidity_7d")),
        liquidity_30d=to_float(first(values, "liquidity_30d")),
        liquidity_90d=to_float(first(values, "liquidity_90d")),
        liquidity_constraints=extract_liquidity_constraints(values),
        max_products=int(count),
        max_product_pct=pct,
        min_allocation=to_float(first(values, "min_allocation"), 1000),
        max_risk_level=str(first(values, "max_risk") or "R2"),
        use_pareto_frontier=to_bool(first(values, "use_pareto_frontier")),
        max_drawdown_pct=optional_float(first(values, "max_drawdown_pct")),
        max_volatility_pct=optional_float(first(values, "max_volatility_pct")),
        allowed_buckets=tuple(str(item) for item in buckets),
        excluded_product_codes=normalize_product_codes(first(values, "excluded_product_codes")),
        quota_overrides=normalize_quota_overrides(first(values, "quota_overrides")),
    )


def extract_liquidity_constraints(values: Mapping[str, Any]) -> tuple[tuple[int, float], ...]:
    constraints: list[tuple[int, float]] = []

    def add(days_value: object, amount_value: object) -> None:
        days_text = "" if days_value is None else str(days_value).strip()
        amount_text = "" if amount_value is None else str(amount_value).strip()
        if not days_text and not amount_text:
            return
        days, amount = liquidity_pair(days_text, amount_text)
        if amount > 0:
            constraints.append((days, amount))

    raw = values.get("liquidity_constraints")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                add(item.get("days"), item.get("amount"))
            elif isinstance(item, str) and item.strip():
                parsed = json.loads(item)
                if isinstance(parsed, dict):
                    add(parsed.get("days"), parsed.get("amount"))
    elif isinstance(raw, dict):
        add(raw.get("days"), raw.get("amount"))
    elif isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict):
                    add(item.get("days"), item.get("amount"))
        elif isinstance(parsed, dict):
            add(parsed.get("days"), parsed.get("amount"))

    days_values = values.get("liquidity_days") or []
    amount_values = values.get("liquidity_amount") or []
    if isinstance(days_values, str):
        days_values = [days_values]
    if isinstance(amount_values, str):
        amount_values = [amount_values]
    for days_value, amount_value in zip(days_values, amount_values, strict=False):
        add(days_value, amount_value)

    return tuple(constraints)


def render_page(status: Mapping[str, Any] | None = None) -> str:
    del status  # Kept for backwards-compatible callers; live data loads from /api/status.
    return (STATIC_ROOT / "index.html").read_text(encoding="utf-8")


def first(form: Mapping[str, Any], key: str) -> str:
    value = form.get(key)
    if isinstance(value, list):
        return str(value[0] if value else "")
    return "" if value is None else str(value)


def to_float(value: object, default: float = 0.0) -> float:
    try:
        return float(str(value or "").replace(",", ""))
    except ValueError:
        return default


def optional_float(value: object) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    return to_float(text)


def to_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def validate_bind_host(value: str) -> str:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError as exc:
        raise HostResolutionError("绑定地址必须是明确的 loopback 或 Tailscale IP。") from exc
    if address.is_loopback:
        return str(address)
    if isinstance(address, ipaddress.IPv4Address) and address in TAILSCALE_IPV4_NETWORK:
        return str(address)
    raise HostResolutionError("WebUI 只允许绑定 loopback 或当前 Tailnet 的 Tailscale IPv4。")


def allowed_hosts_for_bind(
    bind_host: str,
    *,
    extra_hosts: Sequence[str] = (),
    command_runner: CommandRunner | None = None,
) -> set[str]:
    address = ipaddress.ip_address(bind_host)
    candidates = [bind_host, *extra_hosts]
    if address.is_loopback:
        candidates.extend(("localhost", "127.0.0.1"))
    else:
        configured = magicdns_access_host()
        candidates.extend((configured, configured.split(".", 1)[0]))
        dns_name = resolve_tailscale_dns_name(command_runner=command_runner)
        if dns_name:
            candidates.extend((dns_name, dns_name.split(".", 1)[0]))
        for hostname in (socket.gethostname(), socket.getfqdn()):
            normalized = hostname.strip().rstrip(".")
            if normalized:
                candidates.append(normalized.split(".", 1)[0])
    return normalize_allowed_hosts(candidates)


def resolve_tailscale_dns_name(*, command_runner: CommandRunner | None = None) -> str | None:
    runner = command_runner or _run_host_probe_command
    commands = (
        ("tailscale", "status", "--json"),
        ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", "status", "--json"),
    )
    for command in commands:
        try:
            payload = json.loads(runner(command))
        except (HostResolutionError, json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        dns_name = str((payload.get("Self") or {}).get("DNSName") or "").rstrip(".")
        if dns_name:
            return dns_name
    return None


def detect_tailscale_ip() -> str:
    try:
        output = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=2)
    except Exception:  # noqa: BLE001
        return ""
    for match in re.finditer(r"\binet\s+(100\.\d+\.\d+\.\d+)\b", output):
        return match.group(1)
    return ""


def magicdns_access_host() -> str:
    """Return the human-facing Tailnet host without replacing bind evidence."""

    configured = os.environ.get("CMB_WEALTH_MAGICDNS_HOST", DEFAULT_MAGICDNS_HOST).strip()
    if MAGICDNS_HOST_RE.fullmatch(configured):
        return configured
    return DEFAULT_MAGICDNS_HOST


def _run_host_probe_command(command: tuple[str, ...]) -> str:
    try:
        completed = subprocess.run(command, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise HostResolutionError(f"未找到命令：{command[0]}。") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        message = f"执行 `{' '.join(command)}` 失败。"
        if detail:
            message = f"{message}输出：{detail}"
        raise HostResolutionError(message) from exc
    return completed.stdout


if __name__ == "__main__":
    raise SystemExit(main())
