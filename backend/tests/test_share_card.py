"""Share card: period re-indexing, sector weights + contribution, euro tier.

The card's contract: the percent side is derivable from returns alone
(series re-indexed to 100 at the period anchor, sector moves in points of
the period return), and the euro side strips capital flows the same way
TWR does — a deposit is not a gain on either tier.
"""
from datetime import date

import pandas as pd
import pytest

from app.models import Transaction, TxType
from app.services.portfolio import build_history, build_share_card, twr_series


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


IDX = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"])


def _two_sector_market(stub_market):
    """AAPL (Tech) doubles-ish, XOM (Energy) sags; SPY drifts up."""
    stub_market["closes"] = pd.DataFrame(
        {
            "AAPL": [100.0, 105.0, 110.0, 120.0],
            "XOM": [50.0, 49.0, 48.0, 45.0],
            "SPY": [400.0, 404.0, 408.0, 412.0],
        },
        index=IDX,
    )
    stub_market["quotes"] = {
        "AAPL": {"price": 120.0, "prev_close": 110.0},
        "XOM": {"price": 45.0, "prev_close": 48.0},
    }
    stub_market["info"] = {
        "AAPL": {"sector": "Technology"},
        "XOM": {"sector": "Energy"},
    }
    return [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("XOM", TxType.BUY, date(2026, 1, 5), 2, 50.0, id=2),
    ]


def test_series_reindexed_to_100_at_the_period_anchor(stub_market):
    txs = _two_sector_market(stub_market)
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card.series[0].you == 100.0
    assert card.series[0].bench == 100.0
    # Portfolio: 200 -> 210 over the span = +5%; SPY 400 -> 412 = +3%.
    assert card.twr_pct == pytest.approx(5.0, abs=0.01)
    assert card.bench_pct == pytest.approx(3.0, abs=0.01)
    # No mid-period flows: money-weighted equals time-weighted here, and a
    # 3-day span reports the cumulative figure, not an annualized one.
    assert card.mwr_pct == pytest.approx(5.0, abs=0.05)
    assert card.mwr_annualized is False
    assert card.as_of == date(2026, 1, 8)
    assert card.since == date(2026, 1, 5)


def test_sector_weights_and_moves(stub_market):
    txs = _two_sector_market(stub_market)
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    by_name = {s.name: s for s in card.sectors}
    # Live values: AAPL 120, XOM 90 -> weights 57.1 / 42.9, Tech first.
    assert card.sectors[0].name == "Technology"
    assert by_name["Technology"].weight_pct == pytest.approx(57.14, abs=0.01)
    assert by_name["Energy"].weight_pct == pytest.approx(42.86, abs=0.01)
    # Contribution to the +5%: AAPL +20/200 = +10pp, XOM -10/200 = -5pp.
    assert by_name["Technology"].move_pp == pytest.approx(10.0, abs=0.01)
    assert by_name["Energy"].move_pp == pytest.approx(-5.0, abs=0.01)


def test_mid_period_buy_is_not_a_gain(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 100.0, 100.0, 100.0], "SPY": [400.0] * 4}, index=IDX
    )
    stub_market["quotes"] = {"AAPL": {"price": 100.0, "prev_close": 100.0}}
    stub_market["info"] = {"AAPL": {"sector": "Technology"}}
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("AAPL", TxType.BUY, date(2026, 1, 7), 3, 100.0, id=2),  # deposit
    ]
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card.twr_pct == pytest.approx(0.0, abs=0.01)
    assert card.period_pnl == pytest.approx(0.0, abs=0.01)
    assert {s.name: s.move_pp for s in card.sectors}["Technology"] == pytest.approx(
        0.0, abs=0.01
    )


def test_moves_sum_to_twr_when_deposits_land_mid_period(stub_market):
    """The prod symptom this pins: gains made on money deposited after the
    anchor used to be divided by the (small) anchor value, ballooning the
    moves far past the headline TWR. Daily linking keeps them summable to
    it: flat, deposit 3x, then double — TWR +100%, and the single sector's
    move must read +100pp, not +400pp."""
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 100.0, 100.0, 200.0], "SPY": [400.0] * 4}, index=IDX
    )
    stub_market["quotes"] = {"AAPL": {"price": 200.0, "prev_close": 100.0}}
    stub_market["info"] = {"AAPL": {"sector": "Technology"}}
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("AAPL", TxType.BUY, date(2026, 1, 7), 3, 100.0, id=2),  # deposit
    ]
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card.twr_pct == pytest.approx(100.0, abs=0.01)
    assert {s.name: s.move_pp for s in card.sectors}["Technology"] == pytest.approx(
        card.twr_pct, abs=0.01
    )


def test_euro_tier_fields(stub_market):
    txs = _two_sector_market(stub_market)
    txs.append(tx("AAPL", TxType.DIVIDEND, date(2026, 1, 7), price=4.0, id=3))
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card.total_value == pytest.approx(210.0)          # live quotes
    assert card.period_pnl == pytest.approx(10.0, abs=0.01)  # 200 -> 210, no flows
    assert card.dividends == pytest.approx(4.0)
    # Daily P&L: +3, then +3 price +4 dividend = +7, then +4
    assert card.best_day.amount == pytest.approx(7.0)
    assert card.best_day.date == date(2026, 1, 7)
    assert card.worst_day.amount == pytest.approx(3.0)
    assert [h.ticker for h in card.holdings] == ["AAPL", "XOM"]
    assert card.holdings[0].value == pytest.approx(120.0)


def test_ytd_anchor_is_last_close_of_prior_year(stub_market):
    idx = pd.to_datetime(["2025-12-30", "2025-12-31", "2026-01-05", "2026-01-06"])
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [90.0, 100.0, 105.0, 110.0], "SPY": [400.0] * 4}, index=idx
    )
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 105.0}}
    txs = [tx("AAPL", TxType.BUY, date(2025, 12, 30), 1, 90.0, id=1)]
    card = build_share_card(txs, period="ytd", benchmark="SPY", base_currency="USD")
    # Measured from the Dec 31 close (100), not from Dec 30 or Jan 5.
    assert card.twr_pct == pytest.approx(10.0, abs=0.01)
    assert card.series[0].date == date(2025, 12, 31)


def test_two_day_history_still_renders_a_card(stub_market):
    """The shortest measurable history (buy on day one, a single close
    after) must still produce a card, with the move linked over that one
    day."""
    stub_market["closes"] = pd.DataFrame({"AAPL": [100.0, 110.0], "SPY": [400.0, 404.0]},
                                         index=IDX[:2])
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 100.0}}
    stub_market["info"] = {"AAPL": {"sector": "Technology"}}
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1)]
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card is not None
    assert {s.name: s.move_pp for s in card.sectors}["Technology"] == pytest.approx(
        10.0, abs=0.01
    )


def test_no_history_returns_none(stub_market):
    assert build_share_card([], period="ytd") is None


def _gap_market(stub_market):
    """NEWCO is bought a day before its price history starts (a mis-dated
    entry, or a mapping whose vendor data begins late); AAPL and SPY are
    flat so any TWR movement comes from NEWCO alone."""
    stub_market["closes"] = pd.DataFrame(
        {
            "AAPL": [100.0, 100.0, 100.0, 100.0],
            "NEWCO": [float("nan"), float("nan"), 55.0, 66.0],
            "SPY": [400.0, 400.0, 400.0, 400.0],
        },
        index=IDX,
    )


def test_held_ticker_without_price_history_pauses_twr_instead_of_distorting(stub_market):
    """The unpriceable days must NOT book the buy flow as a fake loss
    (skipna quietly dropping the holding once turned a flat portfolio into
    -55%/+55% swings that never unwind). TWR pauses through the gap and
    resumes on real prices; history skips the unknowable day."""
    _gap_market(stub_market)
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("NEWCO", TxType.BUY, date(2026, 1, 6), 1, 55.0, id=2),
    ]
    res = twr_series(txs, benchmark="SPY", base_currency="USD")
    # Jan 6 (value unknowable) and Jan 7 (no prior value) read 0%; the only
    # real return is NEWCO's 55 -> 66 inside a 155 portfolio on Jan 8.
    assert res.returns.loc[IDX[1]] == 0.0
    assert res.returns.loc[IDX[2]] == 0.0
    assert float(res.twr.iloc[-1]) == pytest.approx(100.0 * (1 + 11.0 / 155.0))

    hist = build_history(txs, benchmark="SPY", base_currency="USD")
    assert [p.date for p in hist] == [date(2026, 1, 5), date(2026, 1, 7), date(2026, 1, 8)]
    assert [p.value for p in hist] == [100.0, 155.0, 166.0]


def test_share_card_declines_when_the_anchor_is_unpriceable(stub_market):
    """A card anchored inside the price gap can't measure the period —
    it returns None (the router 404s) rather than NaN-laden JSON."""
    _gap_market(stub_market)
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("NEWCO", TxType.BUY, date(2026, 1, 5), 1, 55.0, id=2),  # day one
    ]
    assert build_share_card(txs, period="max", benchmark="SPY", base_currency="USD") is None


def test_exited_position_keeps_its_real_sector_in_moves(stub_market):
    """A position sold mid-period is absent from current holdings, but its
    contribution must not collapse into "Other" — the sector comes from the
    cached info lookup instead."""
    txs = _two_sector_market(stub_market)
    txs.append(tx("XOM", TxType.SELL, date(2026, 1, 7), 2, 48.0, id=3))
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    by_name = {s.name: s for s in card.sectors}
    assert "Energy" in by_name
    assert by_name["Energy"].weight_pct == 0.0   # exited: no weight today
    assert by_name["Energy"].move_pp is not None  # but its move still counts
    assert "Other" not in by_name


def test_monthly_buckets_chain_to_the_headline(stub_market):
    """A multi-month window slices per calendar month, you and bench each
    chaining index endpoints — so the slices compound exactly to the
    headline figures."""
    idx = pd.to_datetime([
        "2026-01-05", "2026-01-20", "2026-01-30",
        "2026-02-10", "2026-02-27", "2026-03-10", "2026-03-31",
    ])
    stub_market["closes"] = pd.DataFrame(
        {
            "AAPL": [100.0, 105.0, 110.0, 121.0, 132.0, 118.8, 145.2],
            "SPY": [400.0, 404.0, 408.0, 412.0, 416.0, 420.0, 424.0],
        },
        index=idx,
    )
    stub_market["quotes"] = {"AAPL": {"price": 145.2, "prev_close": 118.8}}
    stub_market["info"] = {"AAPL": {"sector": "Technology"}}
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1)]
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card.bucket_unit == "month"
    assert [b.label for b in card.buckets] == ["Jan", "Feb", "Mar"]
    assert [b.you_pct for b in card.buckets] == [
        pytest.approx(10.0, abs=0.01),
        pytest.approx(20.0, abs=0.01),
        pytest.approx(10.0, abs=0.01),
    ]
    compounded = 1.0
    for b in card.buckets:
        compounded *= 1.0 + b.you_pct / 100.0
    assert (compounded - 1.0) * 100.0 == pytest.approx(card.twr_pct, abs=0.05)
    bench_compounded = 1.0
    for b in card.buckets:
        bench_compounded *= 1.0 + b.bench_pct / 100.0
    assert (bench_compounded - 1.0) * 100.0 == pytest.approx(card.bench_pct, abs=0.05)


def test_short_window_buckets_weekly(stub_market):
    txs = _two_sector_market(stub_market)
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card.bucket_unit == "week"
    # Jan 5-8 2026 sits inside ISO week 2; the whole +5% lands in it.
    assert [b.label for b in card.buckets] == ["W2"]
    assert card.buckets[0].you_pct == pytest.approx(5.0, abs=0.01)


def test_ytd_buckets_drop_the_anchor_only_december(stub_market):
    """The YTD window starts at last year's final close: that lone December
    day is the measuring base, not a slice — no zero-height 'Dec' bar."""
    idx = pd.to_datetime(
        ["2025-12-30", "2025-12-31", "2026-01-05", "2026-02-16"]
    )
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [90.0, 100.0, 105.0, 110.0], "SPY": [400.0] * 4}, index=idx
    )
    stub_market["quotes"] = {"AAPL": {"price": 110.0, "prev_close": 105.0}}
    txs = [tx("AAPL", TxType.BUY, date(2025, 12, 30), 1, 90.0, id=1)]
    card = build_share_card(txs, period="ytd", benchmark="SPY", base_currency="USD")
    assert card.bucket_unit == "month"
    assert [b.label for b in card.buckets] == ["Jan", "Feb"]
    # Jan measures from the Dec 31 anchor close (100), Feb chains on.
    assert card.buckets[0].you_pct == pytest.approx(5.0, abs=0.01)
    assert card.buckets[1].you_pct == pytest.approx(110.0 / 105.0 * 100 - 100, abs=0.01)


def test_ledger_ticker_without_any_price_column_stays_out_of_the_flows(stub_market):
    """A symbol the vendor cannot price at all (a typo, an unmapped broker
    symbol) has no column, so it never enters the value series — its buy
    flow must not enter TWR either, or the cost reads as a -100% day."""
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 100.0, 100.0, 100.0], "SPY": [400.0] * 4}, index=IDX
    )
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("TYPO", TxType.BUY, date(2026, 1, 6), 1, 50.0, id=2),
        tx("TYPO", TxType.SELL, date(2026, 1, 8), 1, 50.0, id=3),
    ]
    res = twr_series(txs, benchmark="SPY", base_currency="USD")
    assert list(res.twr.round(6)) == [100.0] * 4
    card = build_share_card(txs, period="max", benchmark="SPY", base_currency="USD")
    assert card is not None
    assert card.twr_pct == 0.0
