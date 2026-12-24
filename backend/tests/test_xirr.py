"""Money-weighted return (XIRR): solver plus the holding/summary wiring."""
from datetime import date, timedelta

import pytest

from app.models import Transaction, TxType
from app.services.portfolio import build_holdings, build_summary, xirr


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


TODAY = date.today()
ONE_YEAR_AGO = TODAY - timedelta(days=365)


def test_solver_single_period():
    # -1000 then +1100 a year later: 10% over 365 days, annualized on 365.25.
    rate = xirr([(ONE_YEAR_AGO, -1000.0), (TODAY, 1100.0)])
    assert rate == pytest.approx(1.1 ** (365.25 / 365) - 1, rel=1e-4)


def test_solver_needs_both_signs_and_a_real_span():
    assert xirr([]) is None
    assert xirr([(ONE_YEAR_AGO, -100.0), (TODAY, -50.0)]) is None
    assert xirr([(TODAY, -100.0), (TODAY, 110.0)]) is None


def test_solver_timing_matters():
    # Same total invested, but the late buy catches only half the ride —
    # money-weighted return must land above the early-only rate of the
    # first test and reflect the flows, not the simple gain.
    flows = [
        (ONE_YEAR_AGO, -1000.0),
        (TODAY - timedelta(days=182), -1000.0),
        (TODAY, 2400.0),
    ]
    rate = xirr(flows)
    assert rate is not None
    # NPV at the solved rate is zero by construction.
    t0 = ONE_YEAR_AGO
    npv = sum(
        cf / (1 + rate) ** ((d - t0).days / 365.25) for d, cf in flows
    )
    assert npv == pytest.approx(0.0, abs=1e-6)


def test_holding_and_summary_xirr(stub_market):
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 110.0}}
    txs = [tx("AAPL", TxType.BUY, ONE_YEAR_AGO, 1, 100.0, id=1)]

    # 365 days is just under a year, so the figure is the plain cumulative
    # return (exactly +10%), not annualized.
    holdings = build_holdings(txs, base_currency="USD")
    assert holdings[0].xirr_pct == pytest.approx(10.0, abs=0.01)
    assert holdings[0].xirr_annualized is False

    summary = build_summary(txs, base_currency="USD")
    assert summary.xirr_pct == pytest.approx(10.0, abs=0.01)
    assert summary.xirr_annualized is False
    assert summary.xirr_since == ONE_YEAR_AGO


def test_short_holdings_are_not_annualized(stub_market):
    # +10% in 90 days would annualize to ~47%; the report must show ~10%.
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 110.0}}
    txs = [tx("AAPL", TxType.BUY, TODAY - timedelta(days=90), 1, 100.0, id=1)]
    h = build_holdings(txs, base_currency="USD")[0]
    assert h.xirr_annualized is False
    assert h.xirr_pct == pytest.approx(10.0, abs=0.01)


def test_holdings_over_a_year_are_annualized(stub_market):
    # +21% over two years -> ~10% per annum, flagged as annualized.
    stub_market["quotes"] = {"AAPL": {"price": 121.0, "prev_close": 121.0}}
    txs = [tx("AAPL", TxType.BUY, TODAY - timedelta(days=731), 1, 100.0, id=1)]
    h = build_holdings(txs, base_currency="USD")[0]
    assert h.xirr_annualized is True
    assert h.xirr_pct == pytest.approx(10.0, abs=0.05)


def test_summary_xirr_includes_closed_positions_and_dividends(stub_market):
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 110.0}}
    txs = [
        tx("AAPL", TxType.BUY, ONE_YEAR_AGO, 1, 100.0, id=1),
        # A finished round-trip and a dividend add money-weighted gains the
        # open position alone doesn't have.
        tx("CAT", TxType.BUY, ONE_YEAR_AGO, 1, 100.0, id=2),
        tx("CAT", TxType.SELL, TODAY - timedelta(days=180), 1, 130.0, id=3),
        tx("AAPL", TxType.DIVIDEND, TODAY - timedelta(days=90), price=5.0, id=4),
    ]
    summary = build_summary(txs, base_currency="USD")
    open_only = build_summary(txs[:1], base_currency="USD")
    assert summary.xirr_pct is not None
    assert summary.xirr_pct > open_only.xirr_pct

    # The closed position leaves no holding behind, so its ticker only
    # affects the summary figure.
    holdings = build_holdings(txs, base_currency="USD")
    assert [h.ticker for h in holdings] == ["AAPL"]


def test_holding_xirr_covers_only_the_current_episode(stub_market):
    # A profitable round-trip months ago must not inflate the reopened
    # position's own return — it belongs to realized P&L and the summary.
    stub_market["quotes"] = {"AAPL": {"price": 90.0, "prev_close": 90.0}}
    txs = [
        tx("AAPL", TxType.BUY, TODAY - timedelta(days=300), 1, 100.0, id=1),
        tx("AAPL", TxType.SELL, TODAY - timedelta(days=200), 1, 200.0, id=2),
        tx("AAPL", TxType.BUY, TODAY - timedelta(days=100), 1, 100.0, id=3),
    ]
    h = build_holdings(txs, base_currency="USD")[0]
    assert h.xirr_pct == pytest.approx(-10.0, abs=0.01)  # only the rebuy leg

    # The whole-history figure still sees the +100% round-trip.
    summary = build_summary(txs, base_currency="USD")
    assert summary.xirr_pct > 0


def test_unpriced_holding_excluded_from_xirr(stub_market):
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 110.0}}
    txs = [
        tx("AAPL", TxType.BUY, ONE_YEAR_AGO, 1, 100.0, id=1),
        tx("GHOST", TxType.BUY, ONE_YEAR_AGO, 1, 50.0, id=2),  # no quote
    ]
    holdings = build_holdings(txs, base_currency="USD")
    by_ticker = {h.ticker: h for h in holdings}
    assert by_ticker["GHOST"].xirr_pct is None
    assert by_ticker["AAPL"].xirr_pct is not None

    # The summary figure must match the priced position alone, not read the
    # missing quote as a total loss.
    summary = build_summary(txs, base_currency="USD")
    assert summary.unpriced_tickers == ["GHOST"]
    assert summary.xirr_pct == pytest.approx(by_ticker["AAPL"].xirr_pct, abs=0.01)


def test_fees_reduce_xirr(stub_market):
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 110.0}}
    txs = [tx("AAPL", TxType.BUY, ONE_YEAR_AGO, 1, 100.0, fees=5.0, id=1)]
    with_fees = build_holdings(txs, base_currency="USD")[0].xirr_pct
    txs_free = [tx("AAPL", TxType.BUY, ONE_YEAR_AGO, 1, 100.0, id=1)]
    without = build_holdings(txs_free, base_currency="USD")[0].xirr_pct
    assert with_fees < without
