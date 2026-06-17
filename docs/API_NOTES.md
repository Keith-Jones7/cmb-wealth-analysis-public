# 招行理财移动端接口记录

发现入口：

- 产品列表页：`https://mobile.cmbchina.com/IEntrustFinance/financeproduct/financelist.html`
- 截图产品详情页：`https://mobile.cmbchina.com/IEntrustFinance/subsidiaryproduct/financedetail.html?_u=24&XRIPINN=133038A&XSAACOD=D07`
- 历史净值页：`https://mobile.cmbchina.com/IEntrustFinance/financeproduct/historynetvalue.html?XRIPINN=133038A&Code=133038A&XSAACOD=D07&offSal=Y`

## 产品池

`POST /IEntrustFinance/financelist/alllist`

关键请求字段：

```json
{
  "prdTyp": "F",
  "encType": "S",
  "userInfo": "",
  "yDalCod": "",
  "yPagCnt": "",
  "yRipCod": "",
  "ySaaCod": "",
  "prdInfoYS": [],
  "ordTyp": "A",
  "buyNf": "Z"
}
```

分页字段来自上次响应的 `bizResult.data.yDalCod/yPagCnt/yRipCod/ySaaCod/prdInfoYs`。

列表字段里对状态有用的字段：

- `ripCod`：产品代码。
- `saaCod`：销售机构/渠道代码。
- `ripSnm`：列表短名。
- `prdRat` / `ratDes`：展示收益率及口径。
- `prdInf`：风险等级和起购金额的拼接文案。
- `terDay`：赎回/持有规则文案。
- `dxsTag`：剩余额度文案，例如“剩余额度3666万元”。
- `salTim`：开售文案，例如“06月17日开售”。
- `newFlg`：当前抓到的公开产品均为 `Y`，走子公司理财详情页。

## 产品详情

`POST /IEntrustFinance/sa-finance-detail/prd-info`

```json
{"prdCode": "133038A", "saCode": "D07"}
```

状态/交易相关字段：

- `salTag`：销售状态标签。样本里 `A` 为当前销售，`B` 为待售。
- `btnTag`：详情页公开按钮标签。样本里 `Y` 为可购买按钮，`N` 为不可购买/未开售。
- `buyTimeName` / `buyTimeRule`：购买时间规则。
- `confirmTimeRule`：份额确认规则。
- `redeemWayRule` / `payTimeRule`：赎回方式和到账规则。
- `buyFeeRule` / `redeemFeeRule`：申购/赎回费用。
- `buySum`：购买人次文案。
- `timeLineData`：页面交易时间轴。

## 净值

走势图：

`POST /IEntrustFinance/product-statistics/net-value-chart`

```json
{"prdCode": "133038A", "saCode": "D07", "datTyp": "Z"}
```

`datTyp`：

- `A`：近 1 月。
- `B`：近 3 月。
- `C`：近 1 年。
- `Z`：成立以来。

主数据字段是 `bizResult.data.nets`，形如：

```json
[["2025-11-25", "1.000000"], ["2026-06-15", "1.020300"]]
```

最近净值表：

`GET /IEntrustFinance/product-statistics/get-history-net-value?ripInn=133038A&saaCode=D07`

返回最近表格行，含 `unitNetValue/totalNetValue/netValueChange`，但前端没有分页或日期区间参数。

历史表现：

`GET /IEntrustFinance/product-statistics/get-history-performance?ripInn=133038A&saaCode=D07`

返回 `近1月/近3月/近6月/今年以来/成立以来` 等收益和年化口径。

## 辅助信息

- `POST /IEntrustFinance/sa-finance-detail/invest-info`
- `POST /IEntrustFinance/prd-explain/view2`
- `GET /IEntrustFinance/product-statistics/get-invest-cycle`
- `GET /IEntrustFinance/product-statistics/get-same-product-profit`

## 登录态按钮状态

`POST /IEntrustFinance/sa-finance-detail/button-status`

前端传参：

```json
{
  "prdCode": "133038A",
  "saCode": "D07",
  "encType": "S",
  "userInfo": "",
  "ccyNbr": "元",
  "jjbTag": "B"
}
```

未登录公开环境样本返回：

```json
{"bizResult": {"code": 500, "message": "无卡列表"}}
```

这说明它更接近真实按钮状态，但需要 App 登录、银行卡或用户上下文。当前项目保留探测命令，但全量公开抓取不依赖它。
