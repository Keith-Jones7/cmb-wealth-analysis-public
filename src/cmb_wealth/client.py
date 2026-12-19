from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


BASE_URL = "https://mobile.cmbchina.com/IEntrustFinance"


class CmbApiError(RuntimeError):
    pass


@dataclass
class ApiResult:
    endpoint: str
    payload: dict[str, Any] | None
    response: dict[str, Any]

    @property
    def biz(self) -> dict[str, Any]:
        return self.response.get("bizResult") or {}

    @property
    def code(self) -> Any:
        return self.biz.get("code")

    @property
    def data(self) -> Any:
        return self.biz.get("data")

    @property
    def message(self) -> str:
        return str(self.biz.get("message") or self.response.get("sysMsg") or "")


class CmbClient:
    def __init__(self, base_url: str = BASE_URL, timeout: int = 20, sleep_seconds: float = 0.05):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.sleep_seconds = sleep_seconds

    def get(self, path: str, params: dict[str, Any] | None = None) -> ApiResult:
        url = self.base_url + path
        if params:
            query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            url = f"{url}?{query}"
        response = self._request("GET", url)
        return ApiResult(path, params, response)

    def post(self, path: str, payload: dict[str, Any] | None = None) -> ApiResult:
        response = self._request("POST", self.base_url + path, payload or {})
        return ApiResult(path, payload or {}, response)

    def _request(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
        attempts: int = 3,
    ) -> dict[str, Any]:
        body = None
        headers = {
            "User-Agent": "Mozilla/5.0",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json,text/plain,*/*",
        }
        if method == "POST":
            body = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")).encode()
            headers["Content-Type"] = "application/json; charset=UTF-8"

        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                req = urllib.request.Request(url, data=body, method=method, headers=headers)
                with DIRECT_OPENER.open(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                if self.sleep_seconds:
                    time.sleep(self.sleep_seconds)
                return json.loads(raw)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < attempts:
                    time.sleep(min(2.0, 0.3 * attempt))
                    continue
        raise CmbApiError(f"{method} {url} failed: {last_error}") from last_error

    def iter_all_products(self) -> tuple[list[dict[str, Any]], list[ApiResult]]:
        state: dict[str, Any] = {
            "prdTyp": "F",
            "encType": "S",
            "userInfo": "",
            "yDalCod": "",
            "yPagCnt": "",
            "yRipCod": "",
            "ySaaCod": "",
            "prdInfoYS": [],
            "ordTyp": "A",
            "timLmt": "",
            "timLow": "",
            "timHig": "",
            "offRgn": "",
            "ccyNbr": "",
            "slfTag": "",
            "selFst": "",
            "bblTyp": "",
            "evlLvl": "",
            "trnCst": "",
            "prdFrm": "",
            "buyNf": "Z",
            "hotFlg": "",
            "ngtMkt": "",
            "rseFrm": "",
            "timTmp": int(time.time() * 1000),
        }
        products: list[dict[str, Any]] = []
        responses: list[ApiResult] = []
        seen: set[tuple[str, str]] = set()

        while True:
            state["timTmp"] = int(time.time() * 1000)
            result = self.post("/financelist/alllist", state)
            responses.append(result)
            if result.code != 200:
                raise CmbApiError(f"alllist returned {result.code}: {result.message}")
            data = result.data
            if not isinstance(data, dict) or not isinstance(data.get("prdList"), list):
                raise CmbApiError("alllist returned an invalid product list; sales snapshot was not refreshed")
            batch = data["prdList"]
            if not batch and data.get("yDalCod") == "Y":
                raise CmbApiError("alllist returned an empty nonterminal page; sales snapshot was not refreshed")
            previous_count = len(products)
            for item in batch:
                if not isinstance(item, dict) or not item.get("ripCod") or not item.get("saaCod"):
                    raise CmbApiError("alllist returned a product without its identity; sales snapshot was not refreshed")
                key = (str(item.get("ripCod") or ""), str(item.get("saaCod") or ""))
                if key not in seen:
                    seen.add(key)
                    products.append(item)

            if data.get("yDalCod") != "Y" or not batch:
                break
            if len(products) == previous_count:
                raise CmbApiError("alllist pagination repeated a page; sales snapshot was not refreshed")
            state["yDalCod"] = data.get("yDalCod") or ""
            state["yPagCnt"] = data.get("yPagCnt") or ""
            state["yRipCod"] = data.get("yRipCod") or ""
            state["ySaaCod"] = data.get("ySaaCod") or ""
            state["prdInfoYS"] = data.get("prdInfoYs") or []
        if not products:
            raise CmbApiError("alllist returned no products; sales snapshot was not refreshed")
        return products, responses

    def product_detail(self, product_code: str, saa_code: str) -> ApiResult:
        return self.post("/sa-finance-detail/prd-info", {"prdCode": product_code, "saCode": saa_code})

    def nav_chart(self, product_code: str, saa_code: str, dat_typ: str = "Z") -> ApiResult:
        return self.post(
            "/product-statistics/net-value-chart",
            {"prdCode": product_code, "saCode": saa_code, "datTyp": dat_typ},
        )

    def recent_nav_table(self, product_code: str, saa_code: str) -> ApiResult:
        return self.get(
            "/product-statistics/get-history-net-value",
            {"ripInn": product_code, "saaCode": saa_code},
        )

    def history_performance(self, product_code: str, saa_code: str) -> ApiResult:
        return self.get(
            "/product-statistics/get-history-performance",
            {"ripInn": product_code, "saaCode": saa_code},
        )

    def invest_info(self, product_code: str, saa_code: str) -> ApiResult:
        return self.post(
            "/sa-finance-detail/invest-info",
            {"prdCode": product_code, "saCode": saa_code},
        )

    def explain_view(self, product_code: str) -> ApiResult:
        return self.post("/prd-explain/view2", {"prdCode": product_code})

    def button_status(
        self,
        product_code: str,
        saa_code: str,
        ccy_nbr: str = "",
        jjb_tag: str = "",
    ) -> ApiResult:
        return self.post(
            "/sa-finance-detail/button-status",
            {
                "prdCode": product_code,
                "saCode": saa_code,
                "encType": "S",
                "userInfo": "",
                "ccyNbr": ccy_nbr,
                "jjbTag": jjb_tag,
            },
        )
