"""Time-weighted return: deposits must not move the performance line."""
from datetime import date

import pandas as pd
import pytest

from app.models import Transaction, TxType
from app.services.portfolio import build_history, build_performance


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


IDX = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"])


def test_deposit_buy_does_not_move_twr(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 110.0, 110.0, 121.0], "SPY": [400.0, 408.0, 416.0, 420.0]},
        index=IDX,
    )
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        # New cash doubles the position on day 3 — pure deposit, no skill.
        tx("AAPL", TxType.BUY, date(2026, 1, 7), 1, 110.0, id=2),
    ]
    points = build_performance(txs, benchmark="SPY", base_currency="USD")
    assert [p.portfolio for p in points] == pytest.approx([100.0, 110.0, 110.0, 121.0])
    assert [p.benchmark for p in points] == pytest.approx([100.0, 102.0, 104.0, 105.0])


def test_sell_withdrawal_does_not_move_twr(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 110.0, 110.0], "SPY": [400.0, 404.0, 408.0]}, index=IDX[:3]
    )
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 2, 100.0, id=1),
        # Sell half at market on day 3: proceeds leave, performance unchanged.
        tx("AAPL", TxType.SELL, date(2026, 1, 7), 1, 110.0, id=2),
    ]
    points = build_performance(txs, benchmark="SPY", base_currency="USD")
    assert points[2].portfolio == pytest.approx(110.0)


def test_dividend_counts_as_return(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 100.0], "SPY": [400.0, 400.0]}, index=IDX[:2]
    )
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("AAPL", TxType.DIVIDEND, date(2026, 1, 6), price=5.0, id=2),
    ]
    points = build_performance(txs, benchmark="SPY", base_currency="USD")
    # Flat price + 5% dividend -> +5% TWR
    assert points[1].portfolio == pytest.approx(105.0)


def test_foreign_flows_converted_at_that_days_rate(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {
            "ADS.DE": [1000.0, 1000.0],
            "SPY": [400.0, 400.0],
            "EURUSD=X": [1.10, 1.20],
        },
        index=IDX[:2],
    )
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    txs = [
        tx("ADS.DE", TxType.BUY, date(2026, 1, 5), 1, 1000.0, id=1),
        tx("ADS.DE", TxType.BUY, date(2026, 1, 6), 1, 1000.0, id=2),
    ]
    points = build_performance(txs, benchmark="SPY", base_currency="USD")
    # Day 2: value 2*1000*1.20 = 2400, bought 1000*1.20 = 1200, prev 1100.
    # r = 2400/(1100 + 1200) - 1 = +4.35%: the 100 of EURUSD appreciation on
    # everything that was in the book that day, the new money included.
    assert points[0].portfolio == pytest.approx(100.0)
    assert points[1].portfolio == pytest.approx(104.35, abs=0.01)


def test_empty_when_no_transactions(stub_market):
    assert build_performance([], benchmark="SPY", base_currency="USD") == []


def test_tolerated_oversell_keeps_charts_consistent(stub_market):
    """BUY 5, SELL 10 (only 5 held), BUY 3 at a flat price. Holdings end at 3
    shares, so value history must be [500, 0, 300] and TWR stay flat — the
    clamp must reach the chart/TWR builders, not just replay(): otherwise the
    negative carry swallows the re-buy and the phantom sell books a fake +100%."""
    idx3 = IDX[:3]
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 100.0, 100.0], "SPY": [400.0, 400.0, 400.0]}, index=idx3
    )
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 5, 100.0, id=1),
        tx("AAPL", TxType.SELL, date(2026, 1, 6), 10, 100.0, id=2),  # over-sell
        tx("AAPL", TxType.BUY, date(2026, 1, 7), 3, 100.0, id=3),
    ]
    hist = build_history(txs, benchmark="SPY", base_currency="USD")
    assert [p.value for p in hist] == pytest.approx([500.0, 0.0, 300.0])
    perf = build_performance(txs, benchmark="SPY", base_currency="USD")
    assert [p.portfolio for p in perf] == pytest.approx([100.0, 100.0, 100.0])


def test_holding_listed_after_inception_does_not_poison_value(stub_market):
    """A ticker whose closes start after the portfolio's first day (leading
    NaNs) must not NaN-out the earlier days: 0 shares * NaN close = 0, so the
    value line and TWR reflect the already-held position, not a flat/gapped one."""
    idx3 = IDX[:3]
    stub_market["closes"] = pd.DataFrame(
        {
            "AAPL": [100.0, 110.0, 121.0],
            "NEWIPO": [float("nan"), float("nan"), 50.0],  # lists on day 3
            "SPY": [400.0, 400.0, 400.0],
        },
        index=idx3,
    )
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("NEWIPO", TxType.BUY, date(2026, 1, 7), 1, 50.0, id=2),
    ]
    hist = build_history(txs, benchmark="SPY", base_currency="USD")
    assert [p.value for p in hist] == pytest.approx([100.0, 110.0, 171.0])
    perf = build_performance(txs, benchmark="SPY", base_currency="USD")
    # AAPL's gains survive instead of being zeroed to a flat 100: +10%, then
    # its 11 on the 110 held plus the 50 bought that day.
    assert [p.portfolio for p in perf] == pytest.approx([100.0, 110.0, 117.56])
