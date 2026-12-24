"""FX conversion and summary math, with market data stubbed out.

Includes the regression test for the bug where holdings with no live
quote were counted as worth $0, making unrealized P&L show -100%.
"""
from datetime import date

import pandas as pd
import pytest

from app.models import CashFlow, Transaction, TxType
from app.services import advice, fx, market_data, shadow_book
from app.services.portfolio import build_history, build_holdings, build_summary


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


# ---------- fx unit tests ----------

def test_normalize_gbp_pence():
    assert fx.normalize("GBp", 250.0) == ("GBP", 2.5)
    assert fx.normalize("USD", 10.0) == ("USD", 10.0)
    assert fx.normalize(None, 5.0) == ("USD", 5.0)


def test_ticker_currency_from_info_and_suffix(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    assert fx.ticker_currency("ADS.DE") == "EUR"
    # No info available -> exchange suffix heuristic
    assert fx.ticker_currency("SAN.PA") == "EUR"
    # London lists in pence, pounds and dollars: its unit is never guessed.
    assert fx.ticker_currency("SHEL.L") == fx.GBP_UNIT_UNKNOWN
    assert fx.ticker_currency("AAPL") == "USD"


def test_every_currency_the_app_names_exists():
    known = {"USD", "EUR", "GBP", "CHF", "JPY", "CAD", "AUD", "SEK", "NOK", "DKK", "KRW", "HKD"}
    assert set(fx.SUFFIX_CURRENCY.values()) - {fx.GBP_UNIT_UNKNOWN} <= known
    assert set(advice.AMOUNT_CODES) == known
    for code in known:
        assert shadow_book.parse_size(f"~{code} 900") == ("amount", 900.0, code)


def test_get_rate_same_direct_and_inverse(stub_market):
    assert fx.get_rate("USD", "USD") == 1.0
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.10, "prev_close": 1.09}
    assert fx.get_rate("EUR", "USD") == pytest.approx(1.10)
    # Only the inverse pair is quoted
    stub_market["quotes"]["USDCHF=X"] = {"price": 0.80, "prev_close": 0.80}
    assert fx.get_rate("CHF", "USD") == pytest.approx(1 / 0.80)
    # Nothing available
    assert fx.get_rate("JPY", "USD") is None


# ---------- the -100% bug regression ----------

def test_summary_with_no_quotes_excludes_unpriced_instead_of_minus_100(stub_market):
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 2), 10, 100.0)]
    s = build_summary(txs, base_currency="USD")
    assert s.total_value == 0.0
    assert s.unrealized_pnl == 0.0          # NOT -1000
    assert s.unrealized_pnl_pct == 0.0      # NOT -100
    assert s.total_cost_basis == pytest.approx(1000.0)  # capital still shown
    assert s.unpriced_count == 1
    assert s.unpriced_tickers == ["AAPL"]


def test_summary_partial_quotes_only_counts_priced_holdings(stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 2), 10, 100.0, id=1),
        tx("MSFT", TxType.BUY, date(2026, 1, 3), 1, 500.0, id=2),
    ]
    s = build_summary(txs, base_currency="USD")
    assert s.total_value == pytest.approx(1200.0)
    assert s.unrealized_pnl == pytest.approx(200.0)     # AAPL only
    assert s.unrealized_pnl_pct == pytest.approx(20.0)
    assert s.total_cost_basis == pytest.approx(1500.0)  # includes MSFT capital
    assert s.unpriced_tickers == ["MSFT"]


# ---------- multi-currency ----------

def test_eur_holding_converted_to_usd_base(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR", "shortName": "Adidas"}
    stub_market["quotes"]["ADS.DE"] = {"price": 1100.0, "prev_close": 1100.0}
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.10, "prev_close": 1.10}

    txs = [tx("ADS.DE", TxType.BUY, date(2026, 1, 2), 1, 1000.0)]
    holdings = build_holdings(txs, base_currency="USD")
    h = holdings[0]
    assert h.currency == "EUR"
    assert h.last_price == pytest.approx(1100.0)        # native
    assert h.avg_cost == pytest.approx(1000.0)          # native
    assert h.fx_rate == pytest.approx(1.10)
    assert h.market_value == pytest.approx(1210.0)      # converted
    assert h.cost_basis_base == pytest.approx(1100.0)
    assert h.unrealized_pnl == pytest.approx(110.0)

    s = build_summary(txs, base_currency="USD")
    assert s.total_value == pytest.approx(1210.0)
    assert s.unrealized_pnl == pytest.approx(110.0)


def test_mixed_currency_summary_and_eur_base(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["quotes"]["ADS.DE"] = {"price": 1000.0, "prev_close": 1000.0}
    stub_market["quotes"]["AAPL"] = {"price": 100.0, "prev_close": 100.0}
    stub_market["quotes"]["USDEUR=X"] = {"price": 0.90, "prev_close": 0.90}

    txs = [
        tx("ADS.DE", TxType.BUY, date(2026, 1, 2), 1, 1000.0, id=1),
        tx("AAPL", TxType.BUY, date(2026, 1, 3), 10, 100.0, id=2),
    ]
    s = build_summary(txs, base_currency="EUR")
    # ADS native EUR (rate 1), AAPL 1000 USD * 0.90
    assert s.base_currency == "EUR"
    assert s.total_value == pytest.approx(1000.0 + 900.0)
    assert s.unpriced_count == 0


def test_realized_and_dividends_converted_per_ticker_currency(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.20, "prev_close": 1.20}
    txs = [
        tx("ADS.DE", TxType.BUY, date(2026, 1, 2), 2, 100.0, id=1),
        tx("ADS.DE", TxType.SELL, date(2026, 2, 2), 2, 150.0, id=2),  # +100 EUR
        tx("ADS.DE", TxType.DIVIDEND, date(2026, 3, 2), price=10.0, id=3),  # 10 EUR
    ]
    s = build_summary(txs, base_currency="USD")
    assert s.realized_pnl == pytest.approx(120.0)  # 100 EUR * 1.20
    assert s.dividends == pytest.approx(12.0)      # 10 EUR * 1.20


# ---------- history with FX ----------

def test_history_converts_each_day_at_that_days_rate(stub_market):
    idx = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"])
    stub_market["closes"] = pd.DataFrame(
        {
            "ADS.DE": [1000.0, 1010.0, 1020.0],
            "SPY": [500.0, 505.0, 510.0],
            "EURUSD=X": [1.10, 1.10, 1.20],
        },
        index=idx,
    )
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["info"]["SPY"] = {"currency": "USD"}

    txs = [tx("ADS.DE", TxType.BUY, date(2026, 1, 5), 1, 1000.0)]
    points = build_history(txs, benchmark="SPY", base_currency="USD")
    assert len(points) == 3
    assert points[0].value == pytest.approx(1100.0)        # 1000 * 1.10
    assert points[2].value == pytest.approx(1224.0)        # 1020 * 1.20
    assert points[2].cost_basis == pytest.approx(1200.0)   # 1000 EUR at 1.20
    # Benchmark indexed to the 1100 starting value, USD->USD unconverted
    assert points[0].benchmark == pytest.approx(1100.0)
    assert points[2].benchmark == pytest.approx(510 / 500 * 1100.0)


def test_history_native_when_fx_unavailable(stub_market):
    idx = pd.to_datetime(["2026-01-05", "2026-01-06"])
    stub_market["closes"] = pd.DataFrame({"ADS.DE": [1000.0, 1010.0]}, index=idx)
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    txs = [tx("ADS.DE", TxType.BUY, date(2026, 1, 5), 1, 1000.0)]
    points = build_history(txs, benchmark="SPY", base_currency="USD")
    # No EURUSD=X data -> values stay native rather than disappearing
    assert points[1].value == pytest.approx(1010.0)


def test_summary_day_change_aggregates_across_holdings(stub_market):
    """Portfolio day change sums each holding's move (derived from its
    day-change %) over the previous-day value denominator (review T3)."""
    stub_market["quotes"]["AAPL"] = {"price": 110.0, "prev_close": 100.0}  # +10%
    stub_market["quotes"]["MSFT"] = {"price": 90.0, "prev_close": 100.0}   # -10%
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 1), 10, 100.0, id=1),
        tx("MSFT", TxType.BUY, date(2026, 1, 1), 5, 100.0, id=2),
    ]
    s = build_summary(txs, base_currency="USD")
    # AAPL +10 x 10sh = +100; MSFT -10 x 5sh = -50 -> net +50 over a 1500 prev value.
    assert s.day_change == pytest.approx(50.0)
    assert s.day_change_pct == pytest.approx(3.33, abs=0.01)


def test_history_net_deposited_line(stub_market):
    """Cumulative deposits/withdrawals in base, each flow at its own date's
    rate: EUR deposits step in converted (1.10 then 1.20), the USD one at
    face value, a withdrawal steps down, and a flow predating the chart
    counts from day one. Without flows the line is absent (all None)."""
    idx = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"])
    stub_market["closes"] = pd.DataFrame(
        {
            "AAPL": [100.0, 101.0, 102.0],
            "SPY": [500.0, 505.0, 510.0],
            "EURUSD=X": [1.10, 1.10, 1.20],
        },
        index=idx,
    )
    stub_market["info"]["AAPL"] = {"currency": "USD"}
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0)]
    flows = [
        CashFlow(date=date(2026, 1, 2), amount=1000.0, currency="EUR", notes=""),
        CashFlow(date=date(2026, 1, 6), amount=200.0, currency="USD", notes=""),
        CashFlow(date=date(2026, 1, 7), amount=-100.0, currency="EUR", notes=""),
    ]

    points = build_history(txs, benchmark="SPY", base_currency="USD",
                           cash_flows=flows)
    # Jan-2 EUR deposit predates the chart: lands on day one at the first
    # known rate (1.10) -> 1100. Then +200 USD, then -100 EUR at 1.20.
    assert points[0].net_deposited == pytest.approx(1100.0)
    assert points[1].net_deposited == pytest.approx(1300.0)
    assert points[2].net_deposited == pytest.approx(1300.0 - 120.0)

    bare = build_history(txs, benchmark="SPY", base_currency="USD")
    assert all(pt.net_deposited is None for pt in bare)
