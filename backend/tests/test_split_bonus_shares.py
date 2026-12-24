"""A split already in the book is never offered (stage 9 follow-up).

A split can be typed by hand the way a broker credits it:
the old buy left as it was, plus a BUY of the extra shares at price 0 on the
split day, then a sell on the new basis. The price reading looked only at
the trade before the split (still at twice the adjusted close) and offered
the split, and Apply would have doubled that buy while the zero-price one
stayed: shares that were never held, on a position long closed."""
from datetime import date, timedelta

import pytest
import yfinance as yf
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import PriceBar, SplitEvent, Transaction, TxType
from app.services import market_data, price_store

client = TestClient(app)
TODAY = date.today()


def day(n: int) -> date:
    return TODAY - timedelta(days=n)


SPLIT_DAY = day(100)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the network was reached")

    monkeypatch.setattr(yf, "download", boom)
    monkeypatch.setattr(yf, "Ticker", boom)
    monkeypatch.setattr(market_data, "fetch_daily_bars", boom)
    monkeypatch.setattr(market_data, "fetch_actions", boom)
    monkeypatch.setattr(market_data, "get_quotes", boom)
    monkeypatch.setattr(market_data, "get_info", boom)
    monkeypatch.setattr(price_store, "get_closes", boom)


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def trade(kind, when, qty, price, notes="", ticker="AAA"):
    add(Transaction(ticker=ticker, type=kind, date=when, quantity=qty, price=price, notes=notes))


def setup_split(ratio=2.0, ticker="AAA"):
    """Stored closes on the new basis; one buy before the split at
    ratio x the close of its day (the old basis)."""
    add(
        PriceBar(ticker=ticker, date=day(300), close=50.0),
        PriceBar(ticker=ticker, date=day(40), close=80.0),
        SplitEvent(ticker=ticker, date=SPLIT_DAY, ratio=ratio),
    )
    trade(TxType.BUY, day(300), 10, 50.0 * ratio, ticker=ticker)


def offered():
    body = client.get("/api/portfolio/splits/offers").json()
    return [(o["ticker"], o["date"], o["state"]) for o in body["offers"]]


def test_bonus_shares_on_a_closed_position_are_not_offered_again():
    # The case prod showed: bonus BUY at 0 on the split day, then all sold.
    setup_split()
    trade(TxType.BUY, SPLIT_DAY, 10, 0.0, notes="2:1 stock split")
    trade(TxType.SELL, day(40), 20, 80.0)
    assert offered() == []


def test_bonus_shares_on_a_held_position_are_not_offered_and_dividends_do_not_wait():
    setup_split()
    trade(TxType.BUY, SPLIT_DAY + timedelta(days=2), 10, 0.0)  # credited two days late
    assert offered() == []
    waiting = client.get("/api/portfolio/dividends/suggestions").json()["waiting"]
    assert [w for w in waiting if w["reason"] == "split"] == []


def test_bonus_shares_rounded_down_by_the_broker_still_count():
    # 3-for-2 on 7 shares: 3.5 extra, the broker credits 3 (cash in lieu).
    setup_split(ratio=1.5)
    with SessionLocal() as db:
        db.query(Transaction).delete()
        db.commit()
    trade(TxType.BUY, day(300), 7, 75.0)
    trade(TxType.BUY, SPLIT_DAY, 3, 0.0)
    assert offered() == []


def test_a_reverse_split_typed_as_a_zero_price_sell_is_not_offered():
    setup_split(ratio=0.25)                       # 1-for-4 on 10 shares
    trade(TxType.SELL, SPLIT_DAY, 7.5, 0.0)       # 7.5 shares taken away
    assert offered() == []


def test_a_zero_price_buy_far_from_the_split_is_no_evidence():
    setup_split()
    trade(TxType.BUY, SPLIT_DAY + timedelta(days=60), 10, 0.0)  # a grant, two months on
    assert offered() == [("AAA", SPLIT_DAY.isoformat(), "offer")]


def test_a_zero_price_buy_of_the_wrong_size_is_no_evidence():
    setup_split()
    trade(TxType.BUY, SPLIT_DAY, 4, 0.0)
    assert offered() == [("AAA", SPLIT_DAY.isoformat(), "offer")]


def test_a_closed_position_that_balances_is_never_offered():
    # Typed on the old basis throughout (the sell after the split at twice
    # the close): the book balances, and Apply would leave 10 shares behind.
    setup_split()
    trade(TxType.SELL, day(40), 10, 160.0)
    assert offered() == []


def test_old_basis_buys_sold_on_the_new_basis_are_still_offered():
    # The book does not balance today (10 bought, 20 sold); applying the
    # split is exactly what makes it balance.
    setup_split()
    trade(TxType.SELL, day(40), 20, 80.0)
    assert offered() == [("AAA", SPLIT_DAY.isoformat(), "offer")]


# ---------- extra shares typed at a token price, and the dividends before them ----------
#
# Two more things about such a split. The form refuses a BUY at
# price 0, so extra shares typed by hand carry a token price (well under 1% of
# the close), which the zero-price rule never matched. And for an ex-date
# before such a split the book's shares are on the old count while Yahoo's
# amount is on today's, so the suggestion came out at half the payment and a
# recorded dividend for it (net of tax, at 1.7x) no longer covered it.

from app.models import DividendEvent  # noqa: E402


def dividend_listed(*events, ticker="AAA"):
    add(*[DividendEvent(ticker=ticker, ex_date=d, amount=a, currency="") for d, a in events])


def suggested():
    body = client.get("/api/portfolio/dividends/suggestions").json()
    return [(s["ticker"], s["ex_date"], s["amount"]) for s in body["suggestions"]], body["waiting"]


def token_bonus_book():
    """10 shares bought on the old count; the 2-for-1's extra 10 typed at a
    token price (1% of that day's close) on the split day."""
    setup_split()
    add(PriceBar(ticker="AAA", date=SPLIT_DAY, close=50.0))
    trade(TxType.BUY, SPLIT_DAY, 10, 0.5, notes="split")


def test_extra_shares_at_a_token_price_are_not_offered_again():
    token_bonus_book()
    assert offered() == []


def test_a_cent_counts_as_a_token_price_when_no_close_is_stored():
    setup_split()
    trade(TxType.BUY, SPLIT_DAY + timedelta(days=3), 10, 0.01)  # no close within a week
    assert offered() == []


def test_a_real_price_is_not_a_token_price():
    setup_split()
    add(PriceBar(ticker="AAA", date=SPLIT_DAY, close=50.0))
    trade(TxType.BUY, SPLIT_DAY, 10, 49.0)  # a real buy of 10 more, on the old count
    assert [o[2] for o in offered()] == ["offer"]


def test_a_dividend_before_extra_shares_is_scaled_to_the_old_count():
    token_bonus_book()
    dividend_listed((day(150), 0.50), (day(60), 0.50))  # Yahoo's amounts, today's basis
    rows, waiting = suggested()
    assert waiting == []
    assert sorted(rows) == [
        ("AAA", day(150).isoformat(), 10.0),  # 10 old shares x 0.50 x 2
        ("AAA", day(60).isoformat(), 10.0),   # 20 shares x 0.50
    ]


def test_a_recorded_dividend_before_the_split_covers_its_suggestion():
    # The prod case: extra shares at a token price, all sold later, and the
    # dividend before the split recorded net of 15% tax (0.85 x 10.00).
    token_bonus_book()
    trade(TxType.SELL, day(40), 20, 80.0)
    dividend_listed((day(150), 0.50))
    add(Transaction(ticker="AAA", type=TxType.DIVIDEND, date=day(130), quantity=0, price=8.5))
    assert suggested() == ([], [])


def test_a_dismissed_offer_with_extra_shares_is_still_on_the_old_count():
    token_bonus_book()
    from app.models import SplitDecision
    add(SplitDecision(ticker="AAA", effective_date=SPLIT_DAY, ratio=2.0, status="dismissed"))
    dividend_listed((day(150), 0.50))
    assert suggested()[0] == [("AAA", day(150).isoformat(), 10.0)]


def test_an_applied_split_is_on_the_new_count_and_is_not_scaled():
    # Applied through the form: the old buy is rescaled to 20, no extra trade.
    setup_split()
    with SessionLocal() as db:
        db.query(Transaction).delete()
        db.commit()
    trade(TxType.BUY, day(300), 20, 50.0, notes="split 2-for-1 applied " + SPLIT_DAY.isoformat())
    dividend_listed((day(150), 0.50))
    assert suggested()[0] == [("AAA", day(150).isoformat(), 10.0)]  # 20 x 0.50
