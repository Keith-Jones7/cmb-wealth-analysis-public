from __future__ import annotations

from dataclasses import dataclass

from cmb_wealth.scoring import _percentiles, classify_term


@dataclass
class RankedItem:
    product_code: str
    saa_code: str
    value: float


def test_classify_term_uses_payment_rule_and_business_day_calendar_duration():
    lock_days, bucket, maturity_like = classify_term(
        "每日可赎",
        "",
        "交易日17:00前赎回后5个交易日内到账，遇非交易日顺延",
    )

    assert (lock_days, bucket, maturity_like) == (7, "7-14天", False)


def test_classify_term_adds_holding_period_and_latest_arrival_rule():
    lock_days, bucket, maturity_like = classify_term(
        "持有30天后每日可赎",
        "最短持有期内封闭运作不能赎回",
        "工作日17:00前赎回，T+1工作日到账；否则T+2工作日到账",
    )

    assert (lock_days, bucket, maturity_like) == (34, "30天", False)


def test_classify_term_sums_confirmation_and_payment_stages():
    lock_days, bucket, _ = classify_term(
        "每日可赎",
        "",
        "赎回申请将于开放日后第2个工作日确认，"
        "赎回款项将于赎回申请确认日后1个工作日内到账。",
    )

    assert (lock_days, bucket) == (5, "7-14天")


def test_classify_term_fails_closed_when_arrival_is_unknown():
    assert classify_term("每日可赎")[:2] == (999, "其他/需复核")


def test_percentiles_give_equal_values_the_same_average_rank():
    items = [
        RankedItem("A", "1", 10.0),
        RankedItem("B", "1", 10.0),
        RankedItem("C", "1", 5.0),
        RankedItem("D", "1", 0.0),
    ]

    result = _percentiles(items, lambda item: item.value, higher_is_better=True)

    assert result[("A", "1")] == result[("B", "1")]
    assert result[("A", "1")] == 1.0 - 0.5 / 3
    assert result[("C", "1")] == 1.0 - 2 / 3
    assert result[("D", "1")] == 0.0
