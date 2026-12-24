"""Code review of 2026-12-22, the money math: returns, day change, quotes,
the price store and risk. Made-up tickers and numbers."""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.database import SessionLocal
from app.main import app
from app.models import (
    AdviceCall,
    CashFlow,
    DividendEvent,
    PriceBar,
    Setting,
    SplitDecision,
    SplitEvent,
    Transaction,
    TxType,
)
from app.services import portfolio as engine
from app.services import fx, goal, market_data, price_store, risk, shadow_book, technicals
from app.services.quotes import quote_state

client = TestClient(app)
TODAY = date.today()
BUY, SELL, RSU, DIV = TxType.BUY, TxType.SELL, TxType.RSU, TxType.DIVIDEND
D = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)]
IDX = pd.to_datetime(D)


def tx(ticker, kind, when, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=kind, date=when, quantity=qty, price=price, fees=fees
    )


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def closes(**columns):
    return pd.DataFrame(columns, index=IDX)


def performance(txs, **kw):
    return [p.portfolio for p in engine.build_performance(txs, **kw)]


def history(txs, **kw):
    return [p.value for p in engine.build_history(txs, **kw)]


# ---------- A1: a split typed as extra shares ----------


def typed_split_book():
    """AAA bought at 100, a 2-for-1 on D[2] typed as 10 shares at a cent, the
    share flat all along; the store holds the adjusted closes (50). BBB is
    flat too, so every figure of this book should read "nothing happened"."""
    return [
        tx("AAA", BUY, D[0], 10, 100.0, id=1),
        tx("BBB", BUY, D[0], 10, 100.0, id=2),
        tx("AAA", BUY, D[2], 10, 0.01, id=3),
    ]


@pytest.fixture
def typed_split(stub_market):
    stub_market["closes"] = closes(AAA=[50.0] * 4, BBB=[100.0] * 4, SPY=[400.0] * 4)
    stub_market["quotes"] = {
        "AAA": {"price": 50.0, "prev_close": 50.0}, "BBB": {"price": 100.0, "prev_close": 100.0},
    }
    add(SplitEvent(ticker="AAA", date=D[2], ratio=2.0),
        *[PriceBar(ticker="AAA", date=d, close=50.0) for d in D])
    return stub_market


def test_a_split_typed_as_shares_moves_no_return_figure(typed_split):
    txs = typed_split_book()
    assert performance(txs) == [100.0] * 4
    assert history(txs) == [2000.0] * 4
    assert [p.cost_basis for p in engine.build_history(txs)] == [2000.0] * 4
    report = engine.build_contribution(txs)
    assert report["twr_pct"] == 0.0 and report["contributions"] == []
    card = engine.build_share_card(txs, period="max")
    assert card.twr_pct == 0.0 and card.period_pnl == 0.0 and card.mwr_pct == 0.0
    assert card.best_day.amount == 0.0 and card.worst_day.amount == 0.0
    metrics = risk.build_risk(txs)["metrics"]
    assert metrics["period_return_pct"] == 0.0 and metrics["best_day_pct"] == 0.0


def test_a_typed_split_reads_like_the_applied_one(typed_split):
    typed_split["closes"] = closes(AAA=[50.0, 52.0, 51.0, 55.0], BBB=[100.0] * 4, SPY=[400.0] * 4)
    typed = typed_split_book()
    applied = [tx("AAA", BUY, D[0], 20, 50.0, id=1), typed[1]]
    assert performance(typed) == performance(applied) == [100.0, 102.0, 101.0, 105.0]
    assert history(typed) == history(applied)


def test_a_typed_split_leaves_the_log_the_holdings_and_the_cost_alone(typed_split):
    txs = typed_split_book()
    before = [(t.quantity, t.price, t.fees) for t in txs]
    engine.build_performance(txs)
    engine.build_history(txs)
    assert [(t.quantity, t.price, t.fees) for t in txs] == before
    aaa = {h.ticker: h for h in engine.build_holdings(txs)}["AAA"]
    assert (aaa.quantity, aaa.avg_cost, aaa.cost_basis) == (20.0, 50.005, 1000.1)


def test_a_typed_reverse_split_and_one_rounded_by_the_broker(stub_market):
    # 1-for-4 on 8 shares, typed as a sale of 6 at a cent. True price flat.
    stub_market["closes"] = closes(AAA=[400.0] * 4, BBB=[30.0] * 4, SPY=[400.0] * 4)
    add(SplitEvent(ticker="AAA", date=D[2], ratio=0.25), SplitEvent(ticker="BBB", date=D[1], ratio=1.5))
    # 3-for-2 on 15 shares gives 22.5: the broker booked 7 and paid the half.
    txs = [
        tx("AAA", BUY, D[0], 8, 100.0, id=1), tx("AAA", SELL, D[2], 6, 0.01, id=2),
        tx("BBB", BUY, D[0], 15, 45.0, id=3), tx("BBB", BUY, D[1], 7, 0.01, id=4),
    ]
    assert performance(txs) == [100.0] * 4
    assert history(txs) == [800.0 + 660.0] * 4


def test_the_fee_on_a_token_trade_still_costs(typed_split):
    txs = typed_split_book()
    txs[2].fees = 10.0
    assert performance(txs)[-1] == pytest.approx(100 * 2000 / 2010, abs=0.01)
    assert [p.cost_basis for p in engine.build_history(txs)] == [2000.0, 2000.0, 2010.0, 2010.0]


def test_the_goals_past_wealth_reads_a_typed_split(typed_split):
    add(*typed_split_book(), CashFlow(date=D[0], amount=2000.0, currency="USD", notes=""))
    with SessionLocal() as db:
        txs = list(db.scalars(select(Transaction)))
        assert goal.wealth_on(db, "USD", D[1], TODAY, 0.0, txs) == 2000.0


# ---------- B1: dividends counted once ----------


def dividend_book(events=True):
    """10 AAA at 100, a dividend of 2 a share with ex-date D[2], paid D[3].
    The share fell by just that. Yahoo's adjusted closes: 98 all along."""
    if events:
        add(DividendEvent(ticker="AAA", ex_date=D[2], amount=2.0))
    return [tx("AAA", BUY, D[0], 10, 100.0, id=1), tx("AAA", DIV, D[3], price=20.0, id=2)]


def test_a_dividend_counts_once(stub_market):
    stub_market["closes"] = closes(AAA=[98.0] * 4, SPY=[400.0] * 4)
    txs = dividend_book()
    # The share drops on the ex-date, the cash comes back on the pay date.
    assert performance(txs) == [100.0, 100.0, 98.0, 100.0]
    assert history(txs) == [1000.0, 1000.0, 980.0, 980.0]
    report = engine.build_contribution(txs)
    assert report["twr_pct"] == 0.0 and report["sum_pp"] == 0.0
    assert engine.build_share_card(txs, period="max").twr_pct == 0.0


def test_a_ticker_with_no_stored_events_keeps_its_adjusted_closes(stub_market):
    stub_market["closes"] = closes(AAA=[98.0] * 4, SPY=[400.0] * 4)
    assert history(dividend_book(events=False)) == [980.0] * 4


def test_the_benchmark_stays_total_return_even_when_it_is_held(stub_market):
    # SPY went from 101 to 99 and paid 2: adjusted 99 all along.
    stub_market["closes"] = closes(SPY=[99.0] * 4)
    add(DividendEvent(ticker="SPY", ex_date=D[2], amount=2.0))
    txs = [tx("SPY", BUY, D[0], 10, 101.0, id=1)]
    points = engine.build_performance(txs, benchmark="SPY")
    assert [p.benchmark for p in points] == [100.0] * 4
    assert [p.portfolio for p in points] == [100.0, 100.0, 98.02, 98.02]


def test_a_london_dividend_in_pence_and_one_before_a_typed_split(stub_market):
    # VVV.L trades in pence and pays 20p; its trades and dividends are in pounds.
    # Yahoo takes 0.20 pence, not 20, out of its earlier closes.
    # AAA paid 2 a share (1 on today's basis) before a 2-for-1 typed as shares.
    stub_market["info"] = {"VVV.L": {"currency": "GBp"}}
    stub_market["closes"] = closes(
        **{"VVV.L": [999.8, 980.0, 980.0, 980.0], "AAA": [49.0] * 4, "SPY": [400.0] * 4,
           "GBPUSD=X": [1.0] * 4}
    )
    add(DividendEvent(ticker="VVV.L", ex_date=D[1], amount=20.0),
        DividendEvent(ticker="AAA", ex_date=D[1], amount=1.0),
        SplitEvent(ticker="AAA", date=D[2], ratio=2.0))
    txs = [
        tx("VVV.L", BUY, D[0], 100, 10.0, id=1), tx("VVV.L", DIV, D[1], price=20.0, id=2),
        tx("AAA", BUY, D[0], 10, 100.0, id=3), tx("AAA", DIV, D[1], price=20.0, id=4),
        tx("AAA", BUY, D[2], 10, 0.01, id=5),
    ]
    assert history(txs) == [2000.0, 1960.0, 1960.0, 1960.0]
    assert performance(txs) == [100.0] * 4


def test_an_ex_date_on_an_exchange_holiday_of_the_other_market(stub_market):
    # AAA did not trade on D[2]; its ex-date is D[2] all the same. The day
    # carries the last real close, not the adjusted one.
    nan = float("nan")
    stub_market["closes"] = closes(AAA=[98.0, 98.0, nan, 98.0], SPY=[400.0] * 4)
    txs = dividend_book()
    assert history(txs) == [1000.0, 1000.0, 1000.0, 980.0]


# ---------- A1 and B1 in the shadow book ----------


def call(ticker, action, when, price, size):
    """A call the owner did not act on."""
    stamp = datetime(when.year, when.month, when.day, 12)
    add(AdviceCall(
        report_id=1, kind="moves", ticker=ticker, action=action, created_at=stamp,
        last_affirmed_at=stamp, price_at_call=price, currency="USD", size_hint=size,
    ))


def shadow():
    with SessionLocal() as db:
        return shadow_book.build(db, "USD", "SPY")


def test_the_shadow_book_reads_a_typed_split_and_a_call_made_before_it(typed_split):
    add(*typed_split_book())
    call("AAA", "trim", D[1], 100.0, "~1/2")
    out = shadow()
    assert [(a.quantity, a.price) for a in out.applied] == [(5.0, 100.0)]  # as the call was made
    assert [p.portfolio for p in out.points] == [100.0] * 4
    assert [p.shadow for p in out.points] == [100.0] * 4


def test_the_shadow_book_is_paid_the_dividends_of_its_own_shares(stub_market):
    # Everything is flat but for dividends of 2 a share: following a "buy"
    # must not look worse than it was.
    stub_market["closes"] = closes(AAA=[98.0] * 4, SPY=[400.0] * 4)
    add(*dividend_book())
    call("AAA", "buy", D[1], 100.0, "$1000")
    out = shadow()
    assert out.applied[0].quantity == 10.0
    assert [p.portfolio for p in out.points] == [100.0, 100.0, 98.0, 100.0]
    assert [p.shadow for p in out.points] == [100.0, 100.0, 98.0, 100.0]


def test_the_shadow_book_gives_back_the_dividends_of_shares_it_sold(stub_market):
    stub_market["closes"] = closes(AAA=[98.0] * 4, BBB=[100.0] * 4, SPY=[400.0] * 4)
    add(*dividend_book(), tx("BBB", BUY, D[0], 10, 100.0))
    call("AAA", "exit", D[1], 100.0, "full position")
    out = shadow()
    assert [p.portfolio for p in out.points] == [100.0, 100.0, 99.0, 100.0]
    assert [p.shadow for p in out.points] == [100.0] * 4


def test_a_net_dividend_is_paid_net_to_the_shadow_shares_too():
    trades = [tx("AAA", BUY, D[0], 10, 100.0, id=1), tx("AAA", DIV, D[3], price=17.0, id=2)]
    extra = [shadow_book.ShadowTx("AAA", BUY, D[0], 5, 100.0)]
    paid = shadow_book.synthetic_dividends(trades, extra, {"AAA": [(D[2], 2.0)]})
    assert [(p.date, p.price) for p in paid] == [(D[3], pytest.approx(8.5))]
    # Not recorded yet by the real book: the gross amount, on the ex-date.
    paid = shadow_book.synthetic_dividends(trades[:1], extra, {"AAA": [(D[2], 2.0)]})
    assert [(p.date, p.price) for p in paid] == [(D[2], pytest.approx(10.0))]
    # Shares sold by the shadow book give back nothing that was never recorded.
    sold = [shadow_book.ShadowTx("AAA", SELL, D[1], 5, 100.0)]
    assert shadow_book.synthetic_dividends(trades[:1], sold, {"AAA": [(D[2], 2.0)]}) == []


def sold_before_its_split(price):
    """AAA held for two days at `price`, sold, and split 2-for-1 on D[3]: the
    stored closes of those days are half of what it traded at. BBB is flat."""
    return [
        tx("AAA", BUY, D[0], 10, price, id=1), tx("BBB", BUY, D[0], 10, 100.0, id=2),
        tx("AAA", SELL, D[2], 10, price, id=3),
    ]


@pytest.mark.parametrize("dismissed", [False, True])
def test_a_split_after_the_sale_does_not_change_the_past(stub_market, dismissed):
    stub_market["closes"] = closes(AAA=[50.0] * 4, BBB=[100.0] * 4, SPY=[400.0] * 4)
    add(SplitEvent(ticker="AAA", date=D[3], ratio=2.0), *[PriceBar(ticker="AAA", date=d, close=50.0) for d in D])
    if dismissed:
        add(SplitDecision(ticker="AAA", effective_date=D[3], ratio=2.0, status="dismissed"))
    assert performance(sold_before_its_split(100.0)) == [100.0] * 4
    assert history(sold_before_its_split(100.0)) == [2000.0, 2000.0, 1000.0, 1000.0]


def test_trades_already_on_the_new_count_are_left_alone(stub_market):
    """The statement was exported after the split and shows the new count."""
    stub_market["closes"] = closes(AAA=[50.0] * 4, BBB=[100.0] * 4, SPY=[400.0] * 4)
    add(SplitEvent(ticker="AAA", date=D[3], ratio=2.0), *[PriceBar(ticker="AAA", date=d, close=50.0) for d in D])
    assert performance(sold_before_its_split(50.0)) == [100.0] * 4
    assert history(sold_before_its_split(50.0)) == [1500.0, 1500.0, 1000.0, 1000.0]


# ---------- B5: a buy that is large against the book ----------


def test_a_large_buy_does_not_multiply_the_days_return(stub_market):
    stub_market["closes"] = closes(AAA=[100.0, 100.0, 102.0, 102.0], SPY=[400.0] * 4)
    txs = [tx("AAA", BUY, D[0], 1, 100.0, id=1), tx("AAA", BUY, D[2], 50, 100.0, id=2)]
    assert performance(txs) == [100.0, 100.0, 102.0, 102.0]  # was 202
    report = engine.build_contribution(txs)
    assert report["twr_pct"] == report["sum_pp"] == 2.0
    card = engine.build_share_card(txs, period="max")
    assert card.twr_pct == 2.0 and card.sectors[0].move_pp == 2.0


def test_selling_one_name_to_buy_another_is_no_new_money(stub_market):
    """The whole book moved into a name that then gains 10% that day made
    10%; with the purchase in the base it read half of that."""
    stub_market["closes"] = closes(
        AAA=[100.0, 100.0, 100.0, 100.0], BBB=[50.0, 50.0, 55.0, 55.0], SPY=[400.0] * 4)
    txs = [
        tx("AAA", BUY, D[0], 10, 100.0, id=1),
        tx("AAA", SELL, D[2], 10, 100.0, id=2), tx("BBB", BUY, D[2], 20, 50.0, id=3),
    ]
    assert performance(txs) == [100.0, 100.0, 110.0, 110.0]
    report = engine.build_contribution(txs)
    assert report["twr_pct"] == report["sum_pp"] == 10.0


def test_the_contributions_still_add_up_on_a_day_of_buys_sells_and_dividends(stub_market):
    stub_market["closes"] = closes(
        AAA=[100.0, 103.0, 101.0, 107.0], BBB=[50.0, 49.0, 52.0, 51.0],
        CCC=[20.0, 20.0, 21.0, 24.0], SPY=[400.0] * 4,
    )
    txs = [
        tx("AAA", BUY, D[0], 10, 100.0, fees=1.0, id=1), tx("BBB", BUY, D[0], 20, 50.0, id=2),
        tx("CCC", BUY, D[2], 200, 20.0, fees=2.0, id=3), tx("BBB", SELL, D[2], 15, 51.0, id=4),
        tx("AAA", DIV, D[2], price=30.0, id=5), tx("AAA", SELL, D[3], 10, 105.0, fees=1.0, id=6),
        tx("BBB", RSU, D[3], 40, 50.0, id=7),
    ]
    # D[2]: (1010 + 260 + 4200) + 30 against 2010 + 4002 bought - 765 sold.
    second = (5470 + 30) / (2010 + 4002 - 765)
    # D[3]: 45 x 51 + 4800 against 5470 + 2000 bought - 1049 sold.
    third = (45 * 51 + 4800) / (5470 + 2000 - 1049)
    assert performance(txs) == [
        100.0, 100.5, round(100.5 * second, 2), round(100.5 * second * third, 2)
    ]
    report = engine.build_contribution(txs)
    assert report["sum_pp"] == pytest.approx(report["twr_pct"], abs=0.011)
    assert report["twr_pct"] == pytest.approx(performance(txs)[-1] - 100, abs=0.011)


def test_a_day_after_the_book_was_empty_still_starts_at_zero(stub_market):
    stub_market["closes"] = closes(AAA=[100.0, 110.0, 120.0, 132.0], SPY=[400.0] * 4)
    txs = [
        tx("AAA", BUY, D[0], 1, 90.0, id=1), tx("AAA", SELL, D[1], 1, 110.0, id=2),
        tx("AAA", BUY, D[2], 1, 100.0, id=3),
    ]
    assert performance(txs) == [100.0, 110.0, 110.0, 121.0]


# ---------- B3: the day change of shares traded that day ----------


FRIDAY = TODAY - timedelta(days=(TODAY.weekday() - 4) % 7 or 7)  # the last one before today
THURSDAY = FRIDAY - timedelta(days=1)


def quote(price, prev, session="regular", on=None, close=None):
    q = {"price": price, "prev_close": prev, "close": close if close is not None else prev,
         "session": session}
    if on is not None:
        q["session_date"] = on.isoformat()
    return q


def day_of(txs, base="USD"):
    s = engine.build_summary(txs, base)
    return s.day_change, s.day_change_pct


@pytest.mark.parametrize("session_date", [None, TODAY])
def test_shares_bought_in_the_session_count_from_their_price(stub_market, session_date):
    stub_market["quotes"] = {"AAA": quote(110.0, 100.0, on=session_date)}
    txs = [tx("AAA", BUY, TODAY, 10, 110.0, fees=1.0, id=1)]
    assert day_of(txs) == (0.0, 0.0)  # was +100.0, +10%
    assert engine.build_holdings(txs)[0].day_change_pct == pytest.approx(10.0)  # the row: the price
    stub_market["quotes"]["AAA"]["price"] = 112.0
    txs.append(tx("AAA", BUY, date(2026, 1, 5), 10, 90.0, id=2))
    # 10 held from 100 to 112, 10 bought at 110: 120 + 20 on 1000 + 1100.
    assert day_of(txs) == (140.0, 6.67)


def test_shares_sold_in_the_session_count_up_to_the_sale(stub_market):
    stub_market["quotes"] = {"AAA": quote(120.0, 100.0, on=TODAY), "BBB": quote(50.0, 50.0, on=TODAY)}
    book = [tx("AAA", BUY, D[0], 10, 100.0, id=1), tx("BBB", BUY, D[0], 1, 50.0, id=2)]
    everything = book + [tx("AAA", SELL, TODAY, 10, 110.0, id=3)]
    assert day_of(everything) == (100.0, 9.52)  # was 0.0: AAA is no holding any more
    part = book + [tx("AAA", SELL, TODAY, 4, 110.0, id=3)]
    assert day_of(part) == (6 * 20.0 + 4 * 10.0, 15.24)
    in_and_out = [book[1], tx("AAA", BUY, TODAY, 10, 104.0, id=3), tx("AAA", SELL, TODAY, 10, 110.0, id=4)]
    assert day_of(in_and_out) == (60.0, round(60 / 1090 * 100, 2))
    # More sold than held: only what was held counts, as everywhere.
    too_many = book + [tx("AAA", SELL, TODAY, 25, 110.0, id=3)]
    assert day_of(too_many) == (100.0, 9.52)


def test_on_a_sunday_the_session_is_fridays(stub_market):
    stub_market["quotes"] = {"AAA": quote(111.0, 100.0, "closed", on=FRIDAY, close=110.0)}
    friday = [tx("AAA", BUY, FRIDAY, 10, 108.0, id=1)]
    assert day_of(friday) == (20.0, 1.85)  # Friday's close, not the after-hours print
    thursday = [tx("AAA", BUY, THURSDAY, 10, 108.0, id=1)]
    assert day_of(thursday) == (100.0, 10.0)
    # Dated after that session: no part of it, whatever the quote says since.
    monday = thursday + [tx("AAA", BUY, FRIDAY + timedelta(days=3), 5, 111.0, id=2)]
    assert day_of(monday) == (100.0, 10.0)
    sold = thursday + [tx("AAA", SELL, FRIDAY + timedelta(days=3), 10, 111.0, id=2)]
    assert day_of(sold) == (0.0, 0.0)  # sold out since: no part of the book any more


def test_a_quote_from_daily_bars_alone_names_its_session(stub_market):
    q = {"price": 110.0, "prev_close": 100.0, "close": None, "session": None, "session_date": None,
         "daily": {THURSDAY.isoformat(): 100.0, FRIDAY.isoformat(): 110.0}}
    assert engine._session_day(q) == FRIDAY
    stub_market["quotes"] = {"AAA": q}
    assert day_of([tx("AAA", BUY, FRIDAY, 10, 110.0, id=1)]) == (0.0, 0.0)


def test_a_day_without_trades_reads_as_before(stub_market):
    stub_market["info"] = {"VVV.L": {"currency": "GBp"}}
    stub_market["quotes"] = {
        "AAA": quote(103.37, 101.13, on=TODAY), "CCC": quote(7.0, None, on=TODAY),
        "VVV.L": quote(1013.0, 1021.0, on=TODAY), "GBPUSD=X": quote(1.27, 1.26),
    }
    txs = [tx("AAA", BUY, D[0], 7, 99.0, id=1), tx("VVV.L", BUY, D[1], 31, 9.9, id=2),
           tx("AAA", SELL, D[2], 2, 98.0, id=3), tx("CCC", BUY, D[2], 10, 5.0, id=4)]
    change = 5 * (103.37 - 101.13) + 31 * (10.13 - 10.21) * 1.27
    before = 5 * 101.13 + 31 * 10.21 * 1.27 + 70.0
    assert day_of(txs) == (round(change, 2), round(change / before * 100, 2))


def test_pence_and_another_currency_in_a_traded_session(stub_market):
    stub_market["info"] = {"VVV.L": {"currency": "GBp"}}
    stub_market["quotes"] = {"VVV.L": quote(1100.0, 1000.0, on=TODAY), "GBPUSD=X": quote(1.25, 1.25)}
    txs = [tx("VVV.L", BUY, D[0], 100, 9.0, id=1), tx("VVV.L", BUY, TODAY, 100, 10.5, id=2)]
    # 100 x £1 held, 100 x £0.50 bought, at 1.25.
    assert day_of(txs) == (187.5, round(150 / 2050 * 100, 2))


def test_extra_shares_at_a_token_price_are_no_gain_of_the_day(stub_market):
    # A 2-for-1 typed by hand on the split day, before Yahoo lists the split.
    stub_market["quotes"] = {"AAA": quote(51.0, 50.0, on=TODAY)}
    txs = [tx("AAA", BUY, D[0], 10, 90.0, id=1), tx("AAA", BUY, TODAY, 10, 0.01, id=2)]
    assert day_of(txs) == (20.0, 2.0)


def test_names_sold_this_week_stay_quoted(stub_market):
    from app.services import maintenance

    add(tx("AAA", BUY, D[0], 1, 10.0), tx("AAA", SELL, TODAY - timedelta(days=2), 1, 11.0),
        tx("BBB", BUY, D[0], 1, 10.0), tx("BBB", SELL, D[1], 1, 11.0), tx("CCC", BUY, D[0], 1, 10.0))
    with SessionLocal() as db:
        symbols, _, _ = maintenance.tracked_symbols(db)
    assert set(symbols) == {"AAA", "CCC", "SPY"}


# ---------- G3 G4 G6: XIRR and amounts without a rate ----------


def test_a_dividend_paid_after_a_position_closed_is_not_the_next_ones(stub_market):
    stub_market["quotes"] = {"AAA": {"price": 110.0, "prev_close": 110.0}}
    ago = lambda n: TODAY - timedelta(days=n)  # noqa: E731
    first = [tx("AAA", BUY, ago(700), 10, 100.0, id=1), tx("AAA", SELL, ago(600), 10, 100.0, id=2)]
    late = [tx("AAA", DIV, ago(580), price=5.0, id=3)]
    again = [tx("AAA", BUY, ago(100), 10, 100.0, id=4), tx("AAA", DIV, ago(50), price=20.0, id=5)]
    alone = engine.build_holdings(again)[0].xirr_pct
    assert alone == pytest.approx(12.0, abs=0.2)
    assert engine.build_holdings(first + late + again)[0].xirr_pct == alone  # was None


def test_amounts_without_a_rate_are_left_out_and_named(stub_market):
    stub_market["info"] = {"CCC.T": {"currency": "JPY"}, "DDD.T": {"currency": "JPY"}}
    stub_market["quotes"] = {"AAA": {"price": 100.0, "prev_close": 100.0}}
    txs = [
        tx("AAA", BUY, D[0], 10, 100.0, id=1), tx("AAA", DIV, D[1], price=7.0, id=2),
        tx("CCC.T", BUY, D[0], 100, 1000.0, id=3), tx("CCC.T", SELL, D[1], 100, 2000.0, id=4),
        tx("DDD.T", BUY, D[0], 1, 1000.0, id=5), tx("DDD.T", SELL, D[1], 1, 1000.0, id=6),
        tx("DDD.T", DIV, D[2], price=500.0, id=7),
    ]
    s = engine.build_summary(txs)
    assert (s.realized_pnl, s.dividends) == (0.0, 7.0)  # were 100,000 and 507
    assert s.unconverted_tickers == ["CCC.T", "DDD.T"]
    assert s.xirr_pct == engine.build_summary(txs[:2]).xirr_pct
    stub_market["quotes"]["JPYUSD=X"] = {"price": 0.0065, "prev_close": 0.0065}
    s = engine.build_summary(txs)
    assert (s.realized_pnl, s.dividends) == (650.0, 10.25)
    assert s.unconverted_tickers == []
    assert client.get("/api/portfolio/summary").json()["unconverted_tickers"] == []


def test_a_very_old_trade_does_not_break_the_pages(stub_market):
    stub_market["quotes"]["AAA"] = {"price": 120.0, "prev_close": 119.0}
    add(tx("AAA", BUY, date(1970, 1, 5), 1, 10.0), tx("AAA", BUY, D[0], 1, 100.0))
    quiet = TestClient(app, raise_server_exceptions=False)
    for page in ("/api/portfolio/holdings", "/api/portfolio/summary", "/api/goal"):
        assert quiet.get(page).status_code == 200, page
    # 10 for 56 years and 100 for months became 240.
    assert engine.xirr([(date(1970, 1, 5), -10.0), (date(2026, 1, 5), 120.0)]) == pytest.approx(
        12 ** (1 / 56.0) - 1, abs=1e-4
    )


# ---------- B4: dates in the exchange's own zone ----------


NY, BERLIN, SYDNEY = "America/New_York", "Europe/Berlin", "Australia/Sydney"


def test_every_listing_has_its_exchanges_zone():
    zone = market_data.exchange_zone
    assert [zone(t) for t in ("AAA", "BRK-B", "bbb.de", "EEE.AX", "CCC.T", "VVV.L")] == [
        NY, NY, BERLIN, SYDNEY, "Asia/Tokyo", "Europe/London"]
    assert zone("BTC-USD") == zone("SOL-USDT") == "UTC"
    assert zone("EURUSD=X") == "Europe/London"  # Yahoo's currency day
    for suffix in fx.SUFFIX_CURRENCY:  # no exchange the app knows falls back to New York
        assert suffix in market_data.EXCHANGE_ZONES, suffix
    for name in set(market_data.EXCHANGE_ZONES.values()):
        pd.Timestamp("2026-01-05", tz=name)


@pytest.fixture
def yahoo_batches(monkeypatch):
    """The real yf.download, which hands a batch back in its most common zone;
    only the per-ticker request is faked. Wednesday and Thursday closed at
    100, Friday at 105."""
    import yfinance.multi as multi

    zones = {"AAA": NY, "BBB.DE": BERLIN, "CCC.DE": BERLIN, "DDD": NY, "EEE.AX": SYDNEY}

    def bars(start, end, value, tz):
        idx = pd.date_range(f"2026-12-18 {start}", f"2026-12-18 {end}", freq="1min", tz=tz)
        return pd.DataFrame({c: value for c in ("Open", "High", "Low", "Close")} | {"Volume": 1}, index=idx)

    class FakeTicker:
        _price_history = None

        def __init__(self, ticker):
            self.tz = zones[ticker.upper()]

        def history(self, period=None, interval="1d", prepost=False, **kw):
            if interval == "1d":
                idx = pd.DatetimeIndex([pd.Timestamp(d, tz=self.tz) for d in ("2026-12-16", "2026-12-17", "2026-12-18")])
                v = [100.0, 100.0, 105.0]
                return pd.DataFrame({"Open": v, "High": v, "Low": v, "Close": v, "Volume": 1}, index=idx)
            if interval == "1h":
                return pd.DataFrame()
            if self.tz != NY:
                return bars("10:00", "15:59", 105.0, self.tz)
            regular = bars("09:30", "15:59", 105.0, NY)
            return pd.concat([regular, bars("16:00", "19:59", 105.2, NY)]) if prepost else regular

    monkeypatch.setattr(multi, "Ticker", FakeTicker)
    monkeypatch.setattr(multi, "new_session", lambda: None, raising=False)
    monkeypatch.setattr(market_data, "_cache", {})
    monkeypatch.setattr(market_data, "_intraday_sessions", {})


@pytest.mark.parametrize("batch", [
    ["AAA"], ["AAA", "BBB.DE", "CCC.DE"], ["AAA", "DDD", "BBB.DE"], ["AAA", "DDD", "EEE.AX"],
])
def test_the_day_change_does_not_depend_on_the_rest_of_the_batch(yahoo_batches, batch):
    quotes = market_data.get_quotes(batch, fresh=True)
    for ticker in batch:
        q = quotes[ticker]
        assert (q["prev_close"], q["close"], q["session"]) == (100.0, 105.0, "closed"), ticker
        assert q["session_date"] == "2026-12-18", ticker  # was the 19th for AAA beside two .DE
        assert quote_state(ticker, q, {"currency": "USD"})[2] == pytest.approx(5.0)
        assert q["print_session"] == ("post" if ticker in ("AAA", "DDD") else "regular")


# ---------- B6: a failed refresh keeps a quote that is still good ----------


def test_a_failed_refresh_keeps_the_old_quote_for_its_lifetime(monkeypatch):
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(market_data.time, "time", lambda: clock["t"])
    monkeypatch.setattr(market_data, "_cache", {})
    answers = {"AAA": 100.0, "BBB": 50.0}
    monkeypatch.setattr(market_data, "_fetch_quotes", lambda ts: {
        t: {"price": answers.get(t), "prev_close": 99.0 if t in answers else None} for t in ts
    })
    market_data.get_quotes(["AAA", "BBB"])
    clock["t"] += 15 * 60
    answers.clear()
    answers["BBB"] = 51.0  # AAA fails, BBB answers
    q = market_data.get_quotes(["AAA", "BBB"], fresh=True)
    assert (q["AAA"]["price"], q["BBB"]["price"]) == (100.0, 51.0)
    assert market_data.get_quotes(["AAA"])["AAA"]["price"] == 100.0  # was None
    # Its own time is kept: a minute later it is too old, and nothing covers it.
    clock["t"] += 61
    assert market_data.get_quotes(["AAA"])["AAA"]["price"] is None
    clock["t"] += market_data.EMPTY_TTL + 1
    answers["AAA"] = 101.0
    assert market_data.get_quotes(["AAA"])["AAA"]["price"] == 101.0


# ---------- B2 and E1: the price store ----------


@pytest.fixture
def store(monkeypatch):
    """The real price store on a vendor made up here: `raw` real closes per
    ticker, `paid` {ticker: {ex-date: share of the price}}, both read as of
    `today`. Every download checks that no write is open on the database."""
    for name in ("_last_delta_attempt", "_earliest_requested", "_last_rewrite_attempt",
                 "_dividend_clock", "_heal_tried"):
        monkeypatch.setattr(price_store, name, {}, raising=False)
    monkeypatch.setattr(price_store, "_last_recent_verify", float("-inf"))
    monkeypatch.setattr(price_store, "recent_rewrites", [])
    monkeypatch.setattr(price_store, "recent_fills", [])

    class Vendor:
        def __init__(self):
            self.today, self.clock = TODAY, 0.0
            self.raw, self.paid, self.calls, self.down = {}, {}, [], set()
            self.answer = None  # a stub of its own, when a test wants one

        def adjusted(self, ticker, start=date(2000, 1, 1)):
            """Yahoo's current view: every close before an ex-date scaled down."""
            seen = {d: c for d, c in self.raw[ticker].items() if start <= d < self.today}
            for ex, share in self.paid.get(ticker, {}).items():
                if ex <= self.today:
                    seen = {d: c * (1 - share) if d < ex else c for d, c in seen.items()}
            return pd.Series({pd.Timestamp(d): c for d, c in seen.items()}, dtype=float)

        def fetch(self, tickers, start):
            self.calls.append((tuple(tickers), start))
            other = SessionLocal()  # another save in the app, while Yahoo answers
            try:
                other.connection().exec_driver_sql("PRAGMA busy_timeout=0")
                other.execute(text("INSERT INTO settings (key, value) VALUES ('probe', 'x')"))
            finally:
                other.rollback()
                other.close()
            if self.answer is not None:
                frame = self.answer(tickers, start)
            else:
                frame = pd.DataFrame({
                    t: self.adjusted(t, date.fromisoformat(start)) for t in tickers if t not in self.down
                })
            return frame, pd.DataFrame(), pd.DataFrame()

        def full_fetches(self, ticker):
            first = min(self.raw[ticker]).isoformat()
            return sum(1 for tickers, start in self.calls if ticker in tickers and start <= first)

    vendor = Vendor()

    class FakeDate(date):
        @classmethod
        def today(cls):
            return vendor.today

    monkeypatch.setattr(price_store, "date", FakeDate)
    monkeypatch.setattr(price_store.time, "monotonic", lambda: vendor.clock)
    monkeypatch.setattr(market_data, "fetch_daily_bars", vendor.fetch)
    return vendor


WEEKDAYS = [d.date() for d in pd.bdate_range("2025-01-02", "2026-01-30")]


def stored(ticker):
    with SessionLocal() as db:
        rows = db.execute(
            select(PriceBar.date, PriceBar.close).where(PriceBar.ticker == ticker).order_by(PriceBar.date)
        ).all()
    return pd.Series({pd.Timestamp(d): c for d, c in rows}, dtype=float)


def put(ticker, series):
    add(*[PriceBar(ticker=ticker, date=ts.date(), close=float(c)) for ts, c in series.items()])


def assert_follows(vendor, ticker):
    pd.testing.assert_series_equal(stored(ticker), vendor.adjusted(ticker), check_names=False, rtol=1e-6)


def test_small_dividends_reach_the_stored_history(store):
    # 0.3% a quarter on a share that only falls by them: no return at all.
    quarters = [date(2025, 3, 21), date(2025, 6, 20), date(2025, 9, 19), date(2025, 12, 19)]
    store.paid["SPY"] = {q: 0.003 for q in quarters}
    store.raw["SPY"] = {d: 100.0 * 0.997 ** sum(q <= d for q in quarters) for d in WEEKDAYS}
    start = WEEKDAYS[0].isoformat()
    for d in WEEKDAYS[5:]:
        store.today, store.clock = d, store.clock + 86400
        if d == WEEKDAYS[50]:  # past the days every short look back reaches the start
            store.calls = []
        price_store.get_closes(["SPY"], start)
        price_store.verify_recent(start, ["SPY"])
    assert_follows(store, "SPY")
    kept = stored("SPY")
    assert kept.iloc[-1] / kept.iloc[0] == pytest.approx(1.0, abs=1e-6)  # was -1.19%
    assert len(price_store.recent_rewrites) == 4
    assert store.full_fetches("SPY") == 4  # one per dividend, no more


def seeded(store, ticker="AAA", n=30, share=0.003, ex=None, price=100.0):
    """A store filled just before an ex-date, and today some days after it."""
    days = WEEKDAYS[:n]
    ex = ex or days[-3]
    store.raw[ticker] = {d: price * (1 - share if d >= ex else 1) for d in days}
    store.today = days[-3]
    put(ticker, store.adjusted(ticker).loc[: pd.Timestamp(days[-4])])
    store.paid[ticker] = {ex: share}
    store.today = days[-1] + timedelta(days=1)
    return days


def test_an_ex_date_inside_the_overlap_means_a_rewrite(store):
    days = seeded(store)
    price_store.get_closes(["AAA"], days[0].isoformat())
    assert_follows(store, "AAA")
    assert price_store.recent_rewrites[-1][2] == "a dividend changed the earlier closes"


def test_the_quote_path_and_the_daily_look_back_see_it_too(store):
    days = seeded(store)
    bars = {ts.date().isoformat(): c for ts, c in store.adjusted("AAA").iloc[-5:].items()}
    assert price_store.verify_against_quotes({"AAA": {"daily": bars}}, days[0].isoformat()) == ["AAA"]
    seeded(store, "BBB")
    price_store.verify_recent(days[0].isoformat(), ["BBB"])
    assert price_store.recent_rewrites[-1][0] == "BBB"


def test_float_noise_a_corrected_close_and_a_currency_pair_ask_for_nothing(store):
    days = WEEKDAYS[:30]
    start = days[0].isoformat()
    for ticker in ("AAA", "BBB", "EURUSD=X"):
        store.raw[ticker] = {d: 100.0 for d in days}
        put(ticker, pd.Series({pd.Timestamp(d): 100.0 for d in days[:-3]}))
    store.raw["AAA"] = {d: 100.0 * (1 + 3e-7) for d in days}
    store.raw["BBB"][days[-5]] = 100.2          # one close Yahoo corrected
    store.raw["EURUSD=X"] = {d: 100.1 for d in days}
    store.today = days[-1] + timedelta(days=1)
    price_store.get_closes(["AAA", "BBB", "EURUSD=X"], start)
    assert price_store.recent_rewrites == [] and len(store.calls) == 1
    assert stored("BBB").loc[pd.Timestamp(days[-5])] == 100.2
    assert len(stored("AAA")) == 30


def test_a_ticker_whose_answers_keep_disagreeing_is_not_fetched_in_full_every_time(store):
    # Yahoo's short answers carry the dividend and its long ones never do.
    days = seeded(store)
    start = days[0].isoformat()

    def two_faced(tickers, since):
        frame = store.adjusted("AAA", date.fromisoformat(since))
        if since <= start:
            frame = pd.Series({ts: store.raw["AAA"][ts.date()] for ts in frame.index})
        return pd.DataFrame({"AAA": frame})

    store.answer = two_faced
    price_store.get_closes(["AAA"], start)
    # Not rewritten, and not left behind either: the new sessions are in.
    assert price_store.recent_rewrites == []
    assert stored("AAA").index[-1].date() == days[-1]
    assert stored("AAA").iloc[0] == 100.0
    bars = {ts.date().isoformat(): c for ts, c in store.adjusted("AAA").iloc[-5:].items()}
    for _ in range(7 * 96):  # a week of 15-minute refreshes
        store.clock += 15 * 60
        price_store.verify_against_quotes({"AAA": {"daily": bars}}, start)
    assert store.full_fetches("AAA") <= 6
    # And one that flips back and forth after a rewrite lands: once a day.
    store.answer, store.calls = None, []
    price_store._dividend_clock.clear()
    for tick in range(4 * 96):
        store.clock += 15 * 60
        store.paid["AAA"] = {days[-3]: 0.003 if tick % 2 else 0.002}
        bars = {ts.date().isoformat(): c for ts, c in store.adjusted("AAA").iloc[-5:].items()}
        price_store.verify_against_quotes({"AAA": {"daily": bars}}, start)
    assert store.full_fetches("AAA") <= 5


def test_no_download_while_a_write_is_open(store):
    # The fixture's fetch saves something of its own on every call: with a
    # write open here, that save fails ("database is locked").
    days = seeded(store)                                   # AAA: a rewrite
    start = days[0].isoformat()
    store.raw["BBB"] = {d: 50.0 for d in days}             # BBB: new sessions only
    put("BBB", pd.Series({pd.Timestamp(d): 50.0 for d in days[:-3]}))
    store.raw["CCC"] = {d: 20.0 for d in days}             # CCC: never stored
    price_store.get_closes(["AAA", "BBB", "CCC"], start)
    assert len(store.calls) == 3
    assert all(len(stored(t)) == 30 for t in ("AAA", "BBB", "CCC"))
    # The daily look back, with a session to fill and a history to rewrite.
    seeded(store, "DDD")
    store.raw["EEE"] = {d: 10.0 for d in days}
    put("EEE", pd.Series({pd.Timestamp(d): 10.0 for d in days if d != days[-6]}))
    store.calls = []
    assert price_store.verify_recent(start, ["DDD", "EEE"]) == {"EEE": [days[-6].isoformat()]}
    assert len(store.calls) == 2 and price_store.recent_rewrites[-1][0] == "DDD"


# ---------- B2: the histories stored before the fix ----------


def mixed_store(store, tickers):
    """Histories short of three small dividends, as the old store left them:
    the last week follows Yahoo, everything older was never scaled."""
    days = WEEKDAYS[:200]
    for t in tickers:
        paid = {days[40]: 0.003, days[100]: 0.003, days[160]: 0.003}
        store.raw[t] = {d: 100.0 for d in days}
        store.paid[t] = paid
        put(t, pd.Series({pd.Timestamp(d): 100.0 for d in days}))
    store.today = days[-1] + timedelta(days=1)
    return days[0].isoformat()


def test_mixed_histories_are_healed_once_a_few_per_refresh(store):
    names = [f"T{i:02d}" for i in range(12)]
    start = mixed_store(store, names)
    put("EURUSD=X", pd.Series({pd.Timestamp(WEEKDAYS[0]): 1.1}))
    put("BTC-USD", pd.Series({pd.Timestamp(WEEKDAYS[0]): 9.0}))
    healed = []
    for _ in range(4):
        store.clock += 15 * 60
        healed.append(price_store.heal_dividend_basis(start))
    assert [len(h) for h in healed] == [5, 5, 2, 0]
    assert len(store.calls) == 3 and max(len(t) for t, _ in store.calls) == 5
    for t in names:
        assert_follows(store, t)
    with SessionLocal() as db:
        assert db.get(Setting, price_store.HEAL_KEY).value == "{}"
    # Remembered: neither another refresh nor a restart asks again.
    price_store._heal_tried.clear()
    store.clock += 10 * 86400
    assert price_store.heal_dividend_basis(start) == [] and len(store.calls) == 3


def test_healing_goes_on_after_a_restart_and_skips_a_pruned_name(store):
    names = [f"T{i:02d}" for i in range(8)]
    start = mixed_store(store, names)
    assert len(price_store.heal_dividend_basis(start)) == 5
    price_store._heal_tried.clear()
    with SessionLocal() as db:
        price_store._purge(db, ["T06", "T07"])
        db.commit()
    assert price_store.heal_dividend_basis(start) == ["T05"]
    assert price_store.heal_dividend_basis(start) == [] and len(store.calls) == 2


def test_many_ex_dates_on_one_day_are_taken_a_few_at_a_time(store):
    names = [f"T{i:02d}" for i in range(12)]
    for t in names:
        days = seeded(store, t)
    start = days[0].isoformat()
    price_store.get_closes(names, start)
    assert all(stored(t).index[-1].date() == days[-1] for t in names)  # nobody lags
    for _ in range(2):
        store.clock += 15 * 60
        price_store.verify_against_quotes({
            t: {"daily": {ts.date().isoformat(): c for ts, c in store.adjusted(t).iloc[-5:].items()}}
            for t in names
        }, start)
    for t in names:
        assert_follows(store, t)
    assert max(len(t) for t, since in store.calls if since <= start) == 5


def test_a_healing_answer_that_cannot_be_trusted_changes_nothing(store):
    start = mixed_store(store, ["AAA", "BBB", "CCC", "DDD"])
    before = stored("BBB")
    store.down.add("AAA")                                             # no answer
    good = store.adjusted

    def degraded(ticker, since=date(2000, 1, 1)):
        series = good(ticker, since)
        if ticker == "BBB":
            return series.iloc[20:]                                   # the oldest month is missing
        if ticker == "CCC":
            return series / 2                                         # on another basis
        return series

    store.adjusted = degraded
    for _ in range(10 * 96):  # ten days
        store.clock += 15 * 60
        price_store.heal_dividend_basis(start)
    pd.testing.assert_series_equal(stored("BBB"), before)
    assert stored("CCC").iloc[0] == 100.0 and len(stored("AAA")) == 200
    assert stored("DDD").iloc[0] == pytest.approx(100.0 * 0.997 ** 3)
    assert len(store.calls) == price_store.HEAL_TRIES                 # then it stops asking


def test_a_session_yahoo_has_not_served_yet_is_waited_for_not_a_failure(store):
    """In the morning Yahoo's history can lack yesterday while the store has it.
    Counted as a failed try, once a day at the same hour, it used them all up."""
    start = mixed_store(store, ["AAA"])
    last, good = stored("AAA").index[-1], store.adjusted
    store.adjusted = lambda ticker, since=date(2000, 1, 1): good(ticker, since).loc[lambda s: s.index < last]
    for _ in range(24):  # six hours of refreshes
        store.clock += 15 * 60
        assert price_store.heal_dividend_basis(start) == []
    assert stored("AAA").index[-1] == last and len(store.calls) == 6           # once an hour
    with SessionLocal() as db:
        assert db.get(Setting, price_store.HEAL_KEY).value == '{"AAA": 0}'     # no try used
    store.adjusted = good
    store.clock += 60 * 60
    assert price_store.heal_dividend_basis(start) == ["AAA"]
    assert_follows(store, "AAA")


def test_a_history_that_is_already_right_is_only_checked(store):
    start = mixed_store(store, ["AAA"])
    store.paid.clear()
    assert price_store.heal_dividend_basis(start) == []
    assert price_store.recent_rewrites == [] and len(store.calls) == 1
    assert price_store.heal_dividend_basis(start) == [] and len(store.calls) == 1


def test_the_refresh_heals_the_store(store, stub_market, monkeypatch):
    from app.services import maintenance

    seen = []
    monkeypatch.setattr(market_data, "get_quotes", lambda ts, fresh=False: {})
    monkeypatch.setattr(price_store, "get_closes", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(price_store, "verify_recent", lambda *a, **k: {})
    monkeypatch.setattr(price_store, "heal_dividend_basis", lambda start: seen.append(start), raising=False)
    add(tx("AAA", BUY, D[0], 1, 10.0))
    maintenance.refresh_market_data()
    assert len(seen) == 1


# ---------- G5: rates for a tax currency of its own ----------


def test_a_tax_currency_the_book_does_not_use_gets_rates(stub_market):
    from app.services import maintenance

    add(tx("AAA", BUY, D[0], 1, 10.0), Setting(key="tax_currency", value="CHF"))
    with SessionLocal() as db:
        _, pairs, start = maintenance.tracked_symbols(db)
        assert pairs == ["CHFUSD=X"] and start < D[0].isoformat()
        assert "CHFUSD=X" in price_store.keep_symbols(db)


# ---------- G8: MACD ----------


def test_macd_waits_for_enough_bars():
    series = pd.Series(range(100, 160), dtype=float) ** 1.5
    line, signal, hist = technicals.macd(series)
    assert line.first_valid_index() == 25 and signal.first_valid_index() == hist.first_valid_index() == 33
    # From there on the figures are the ones they always were.
    whole = series.ewm(span=12, adjust=False).mean() - series.ewm(span=26, adjust=False).mean()
    assert line.iloc[-1] == whole.iloc[-1]
    assert signal.iloc[-1] == whole.ewm(span=9, adjust=False).mean().iloc[-1]

    def signals(n):
        frame = pd.DataFrame({c: series.iloc[:n] for c in ("Open", "High", "Low", "Close")})
        return [s["signal"] for s in technicals.build_signals(technicals.compute_indicators(frame))]

    assert "MACD" not in signals(6) and "MACD" not in signals(33) and "MACD" in signals(34)


# ---------- B7: risk figures beside a name that trades every day ----------


def daily_market(days=420):
    """Two years' worth of weekday closes for a share and SPY, and every
    day's for a coin, ending on a Friday."""
    every = pd.date_range(end="2026-01-30", periods=days, freq="D")
    week = every[every.dayofweek < 5]
    rng = np.random.default_rng(5)
    return pd.DataFrame({
        "AAA": pd.Series(100 * np.cumprod(1 + rng.normal(0.0006, 0.011, len(week))), index=week),
        "SPY": pd.Series(400 * np.cumprod(1 + rng.normal(0.0004, 0.008, len(week))), index=week),
        "ZZZ-USD": pd.Series(10 * np.cumprod(1 + rng.normal(0.001, 0.03, days)), index=every),
    })


def risk_of(market, txs, stub_market, **kw):
    stub_market["closes"] = market
    stub_market["quotes"] = {t: quote(float(market[t].dropna().iloc[-1]), None) for t in market}
    return risk.build_risk(txs, **kw)


def test_a_coin_worth_one_percent_leaves_the_annualized_figures_alone(stub_market):
    market = daily_market()
    first = market["AAA"].first_valid_index().date()
    share = [tx("AAA", BUY, first, 100, float(market["AAA"].dropna().iloc[0]), id=1)]
    coin = share + [tx("ZZZ-USD", BUY, first, 10, float(market.loc[pd.Timestamp(first), "ZZZ-USD"]), id=2)]
    alone = risk_of(market.drop(columns="ZZZ-USD").dropna(how="all"), share, stub_market)["metrics"]
    beside = risk_of(market, coin, stub_market)
    m = beside["metrics"]
    assert m["sample_days"] == alone["sample_days"] == len(market["AAA"].dropna())
    # With the weekends as days of their own both read far too low.
    year = (1 + m["period_return_pct"] / 100) ** (252 / len(market["AAA"].dropna())) - 1
    assert m["annualized_return_pct"] == pytest.approx(year * 100, abs=0.02)
    assert m["annualized_volatility_pct"] == pytest.approx(alone["annualized_volatility_pct"], rel=0.02)
    assert m["beta"] == pytest.approx(alone["beta"], abs=0.02)
    # Nothing is lost: the weekend is inside the next market day.
    assert m["period_return_pct"] == round(engine.twr_series(coin).twr.iloc[-1] - 100, 2)
    assert len(beside["drawdown"]) == m["sample_days"]
    assert all(date.fromisoformat(d["date"]).weekday() < 5 for d in beside["drawdown"])


def test_weekend_moves_fold_into_the_next_market_day(stub_market):
    # Friday to Tuesday: the coin doubles on Saturday and halves its gain on Sunday.
    idx = pd.date_range("2026-01-09", "2026-01-13", freq="D")
    nan = float("nan")
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, nan, nan, 100.0, 100.0], "SPY": [400.0, nan, nan, 400.0, 400.0],
         "ZZZ-USD": [100.0, 200.0, 150.0, 150.0, 150.0]}, index=idx)
    txs = [tx("AAA", BUY, date(2026, 1, 9), 1, 100.0, id=1),
           tx("ZZZ-USD", BUY, date(2026, 1, 9), 1, 100.0, id=2)]
    res = engine.twr_series(txs)
    assert len(res.returns) == 5 and not res.every_day       # the chart keeps every day
    folded = res.on_market_days()
    assert [ts.day for ts in folded.index] == [9, 12, 13]
    assert list(folded.returns.round(6)) == [0.0, 0.25, 0.0]
    assert folded.twr.iloc[-1] == pytest.approx(res.twr.iloc[-1])


def test_a_book_of_coins_alone_counts_365_days(stub_market):
    market = daily_market()
    first = market.index[0].date()
    txs = [tx("ZZZ-USD", BUY, first, 10, float(market["ZZZ-USD"].iloc[0]), id=1)]
    m = risk_of(market, txs, stub_market)["metrics"]
    res = engine.twr_series(txs)
    assert res.every_day and m["sample_days"] == 420
    assert m["annualized_volatility_pct"] == round(float(res.returns.std()) * 365 ** 0.5 * 100, 2)
    growth = 1 + m["period_return_pct"] / 100
    assert m["annualized_return_pct"] == pytest.approx((growth ** (365 / 420) - 1) * 100, abs=0.02)


def test_a_book_without_a_coin_reads_exactly_as_before(stub_market):
    market = daily_market().drop(columns="ZZZ-USD").dropna(how="all")
    market.loc[market.index[30:33], "AAA"] = float("nan")     # days only the benchmark traded
    first = market["AAA"].first_valid_index().date()
    stub_market["closes"] = market
    res = engine.twr_series([tx("AAA", BUY, first, 1, 100.0, id=1)])
    assert res.on_market_days() is res
