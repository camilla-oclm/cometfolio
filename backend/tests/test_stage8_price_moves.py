"""1W / 1M / YTD price moves on Holdings (F4): stored closes only."""
from datetime import date

import pytest
import yfinance as yf
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import PriceBar, Transaction, TxType
from app.services import market_data, price_moves, price_store

END = date(2026, 11, 13)  # a Friday


def bars(db, ticker, rows):
    for d, close in rows:
        db.add(PriceBar(ticker=ticker, date=d, close=close))
    db.commit()


@pytest.fixture
def no_network(monkeypatch):
    """Any Yahoo call from the code under test fails the test."""
    def boom(*a, **k):
        raise AssertionError("the network was reached")

    monkeypatch.setattr(yf, "download", boom)
    monkeypatch.setattr(yf, "Ticker", boom)
    monkeypatch.setattr(yf, "Search", boom)
    monkeypatch.setattr(market_data, "fetch_daily_bars", boom)
    monkeypatch.setattr(price_store, "get_closes", boom)


def test_exact_figures_on_hand_made_bars(db_session, no_network):
    bars(db_session, "AAA", [
        (date(2025, 12, 31), 80.0),   # YTD base
        (date(2026, 10, 13), 90.0),   # 1M base (same day, a month earlier)
        (date(2026, 11, 6), 95.0),    # 1W base (end minus 7 days)
        (END, 100.0),
    ])
    out = price_moves.period_moves(db_session, ["AAA"], today=END)
    assert out == {"AAA": {"1w": 5.26, "1m": 11.11, "ytd": 25.0}}


def test_weekend_or_holiday_base_uses_the_last_close_before_it(db_session, no_network):
    # End Wed 2026-11-11: the week base is Wed 11-04 (no bar), the month base
    # Sat 10-11 (no bar), the year base 12-31 (a holiday, bar on 12-30).
    bars(db_session, "AAA", [
        (date(2025, 12, 30), 50.0),
        (date(2026, 10, 9), 40.0),    # Friday before the Saturday base
        (date(2026, 11, 3), 80.0),    # Tuesday before the Wednesday base
        (date(2026, 11, 11), 100.0),
    ])
    out = price_moves.period_moves(db_session, ["AAA"], today=date(2026, 11, 12))["AAA"]
    assert out == {"1w": 25.0, "1m": 150.0, "ytd": 100.0}


def test_month_base_clips_to_a_shorter_month():
    assert price_moves.base_dates(date(2026, 3, 31))["1m"] == date(2026, 2, 28)
    assert price_moves.base_dates(date(2026, 1, 15))["1m"] == date(2025, 12, 15)
    assert price_moves.base_dates(date(2026, 1, 15))["ytd"] == date(2025, 12, 31)


def test_pence_quoted_ticker_is_compared_with_itself(db_session, no_network):
    # Stored London closes are in pence: both ends are, so the ratio is right
    # whatever the pound-normalised quote says.
    bars(db_session, "BBB.L", [(date(2026, 11, 6), 20000.0), (END, 21000.0)])
    out = price_moves.period_moves(db_session, ["BBB.L"], today=END)["BBB.L"]
    assert out["1w"] == 5.0


def test_stale_store_gives_none(db_session, no_network):
    bars(db_session, "AAA", [(date(2026, 10, 30), 90.0), (date(2026, 11, 6), 100.0)])
    # Latest close is 7 days old at "today" = 13 Nov.
    assert price_moves.period_moves(db_session, ["AAA"], today=END)["AAA"] == {
        "1w": None, "1m": None, "ytd": None,
    }
    # Five days old is still fine.
    out = price_moves.period_moves(db_session, ["AAA"], today=date(2026, 11, 11))["AAA"]
    assert out["1w"] == pytest.approx(11.11)


def test_short_history_gives_none_for_the_periods_it_cannot_cover(db_session, no_network):
    bars(db_session, "NEW", [(date(2026, 11, 9), 10.0), (END, 11.0)])  # listed last week
    out = price_moves.period_moves(db_session, ["NEW"], today=END)["NEW"]
    assert out == {"1w": None, "1m": None, "ytd": None}  # no close within 5 days before any base
    bars(db_session, "MID", [(date(2026, 10, 20), 10.0), (date(2026, 11, 5), 12.0), (END, 15.0)])
    out = price_moves.period_moves(db_session, ["MID"], today=END)["MID"]
    assert out["1w"] == 25.0 and out["1m"] is None and out["ytd"] is None


def test_zero_base_and_unknown_ticker(db_session, no_network):
    bars(db_session, "ZED", [(date(2026, 11, 6), 0.0), (END, 5.0)])
    assert price_moves.period_moves(db_session, ["ZED", "none"], today=END) == {
        "ZED": {"1w": None, "1m": None, "ytd": None},
        "NONE": {"1w": None, "1m": None, "ytd": None},
    }
    assert price_moves.period_moves(db_session, [], today=END) == {}


def test_holdings_endpoint_carries_the_new_fields_without_the_network(stub_market, monkeypatch):
    today = date.today()
    from datetime import timedelta

    with SessionLocal() as db:
        db.add(Transaction(ticker="AAA", type=TxType.BUY, date=today - timedelta(days=60),
                           quantity=2, price=50.0, fees=0))
        bars(db, "AAA", [(today - timedelta(days=7), 80.0), (today, 100.0)])
    stub_market["quotes"]["AAA"] = {"price": 100.0, "prev_close": 99.0}
    stub_market["info"]["AAA"] = {"currency": "USD"}
    # Past this point only stored closes may be read for the moves.
    monkeypatch.setattr(yf, "download", lambda *a, **k: (_ for _ in ()).throw(AssertionError("net")))
    monkeypatch.setattr(price_store, "get_closes", lambda *a, **k: (_ for _ in ()).throw(AssertionError("net")))

    rows = TestClient(app).get("/api/portfolio/holdings").json()
    assert len(rows) == 1
    assert rows[0]["return_1w"] == 25.0
    assert rows[0]["return_1m"] is None and rows[0]["return_ytd"] is None
    assert {"ticker", "market_value", "unrealized_pnl", "sector", "currency"} <= rows[0].keys()
