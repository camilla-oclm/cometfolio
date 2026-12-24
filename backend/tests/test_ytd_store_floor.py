"""The year-to-date price move needs a close from the last days of the year
before (F4 follow-up). The 15-minute refresh therefore keeps stored closes
back to 20 December of the year before, however late the book started."""
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import select

from app.database import SessionLocal
from app.models import PriceBar, Transaction, TxType
from app.services import maintenance, market_data, price_moves, price_store

TODAY = date.today()
FLOOR = date(TODAY.year - 1, 12, 20)


def buy(db, ticker, day):
    db.add(Transaction(ticker=ticker, type=TxType.BUY, date=day, quantity=1, price=10.0, fees=0))
    db.commit()


def test_the_floor_is_20_december_of_the_year_before():
    assert price_moves.store_floor(date(2026, 11, 16)) == date(2025, 12, 20)
    assert price_moves.store_floor(date(2027, 1, 2)) == date(2026, 12, 20)
    # Early enough for the year-to-date base: 31 December, found up to 5 days back.
    base = price_moves.base_dates(date(2026, 11, 13))["ytd"]
    assert price_moves.store_floor(date(2026, 11, 16)) < base - timedelta(days=price_moves.MAX_GAP_DAYS)


def test_a_book_that_started_this_year_is_tracked_back_to_the_floor(db_session):
    buy(db_session, "AAA", TODAY)
    tickers, start = maintenance._tracked_tickers(db_session)
    assert tickers == ["AAA"]
    assert start == FLOOR.isoformat()


def test_an_older_first_trade_still_sets_the_start(db_session):
    first = TODAY - timedelta(days=3 * 365)
    buy(db_session, "AAA", first)
    _, start = maintenance._tracked_tickers(db_session)
    assert start == (first - timedelta(days=5)).isoformat()


def test_no_trades_means_no_start(db_session):
    assert maintenance._tracked_tickers(db_session) == ([], None)


def test_one_refresh_stores_the_december_close_for_a_book_that_started_this_year(monkeypatch):
    """The store held only closes since the first trade; after one run of the
    15-minute refresh it holds the close the year-to-date move starts from."""
    year_end = date(TODAY.year - 1, 12, 31)
    asked: list[tuple[tuple[str, ...], str]] = []

    def fake_fetch(tickers, start):
        asked.append((tuple(tickers), start))
        closes = pd.DataFrame(
            {t: [100.0] for t in tickers}, index=pd.DatetimeIndex([pd.Timestamp(year_end)])
        )
        return closes, pd.DataFrame(), pd.DataFrame()

    monkeypatch.setattr(market_data, "fetch_daily_bars", fake_fetch)
    monkeypatch.setattr(market_data, "get_quotes", lambda symbols, fresh=False: {})
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {"currency": "USD"})
    monkeypatch.setattr(price_store, "verify_recent", lambda *a, **k: {})
    monkeypatch.setattr(price_store, "_earliest_requested", {})
    monkeypatch.setattr(price_store, "_last_delta_attempt", {})
    with SessionLocal() as db:
        buy(db, "AAA", TODAY)

    maintenance.refresh_market_data()

    assert asked and all(start == FLOOR.isoformat() for _, start in asked)
    with SessionLocal() as db:
        kept = db.scalars(
            select(PriceBar.close).where(PriceBar.ticker == "AAA", PriceBar.date == year_end)
        ).all()
    assert kept == [100.0]
