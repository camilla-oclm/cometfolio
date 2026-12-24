"""The 15-minute refresh stops asking Yahoo every cycle about a sold name it
no longer knows: a few tries in a row, then once a day, and the count
survives a restart. Before: one info call per cycle, 96 a day, no cap.

Yahoo is stubbed at market_data (get_info, get_quotes) and the store's
fetches are no-ops; the clock is maintenance._utcnow, moved 15 minutes per
cycle."""
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.database import SessionLocal
from app.models import Alert, AlertRule, Setting, Transaction, TxType, WatchlistItem
from app.services import fx, maintenance, market_data, price_store

CYCLE = timedelta(seconds=maintenance.REFRESH_INTERVAL_SECONDS)
PER_DAY = 96
START = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)
ANSWERED = {"AAA": "USD", "WWW": "EUR", "ALR": "USD", "SPY": "USD"}


@pytest.fixture
def yahoo(monkeypatch):
    """Counts Yahoo's info and quote requests per symbol. ``knows`` is what
    it answers a currency for; ``state["now"]`` the refresh clock."""
    state = {"now": START, "knows": dict(ANSWERED), "info": Counter(), "quoted": Counter()}

    def get_info(ticker):
        state["info"][ticker] += 1
        ccy = state["knows"].get(ticker)
        return {"currency": ccy} if ccy else {}

    def get_quotes(symbols, fresh=False):
        for s in symbols:
            state["quoted"][s] += 1
        return {s: {"price": 10.0, "prev_close": 10.0} for s in symbols if s in state["knows"]}

    monkeypatch.setattr(market_data, "get_info", get_info)
    monkeypatch.setattr(market_data, "get_quotes", get_quotes)
    monkeypatch.setattr(price_store, "get_closes", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(price_store, "verify_against_quotes", lambda *a, **k: [])
    monkeypatch.setattr(price_store, "verify_recent", lambda *a, **k: {})
    # raising=False: the same stubs run against the code before the fix.
    monkeypatch.setattr(maintenance, "_utcnow", lambda: state["now"], raising=False)
    with SessionLocal() as db:
        db.add(Transaction(ticker="AAA", type=TxType.BUY, date=date(2026, 1, 5), quantity=1, price=10))
        # Sold out, and Yahoo no longer lists it.
        db.add(Transaction(ticker="GONE", type=TxType.BUY, date=date(2026, 1, 5), quantity=1, price=10))
        db.add(Transaction(ticker="GONE", type=TxType.SELL, date=date(2026, 2, 5), quantity=1, price=11))
        db.add(WatchlistItem(ticker="WWW"))
        db.add(Alert(ticker="ALR", rule=AlertRule.PRICE_ABOVE, threshold=20.0))
        db.commit()
    return state


def run(state, cycles: int) -> None:
    for _ in range(cycles):
        maintenance.refresh_market_data()
        state["now"] += CYCLE


def tally() -> dict:
    with SessionLocal() as db:
        row = db.get(Setting, "yahoo_unanswered")
        return json.loads(row.value) if row else {}


def test_a_sold_name_yahoo_does_not_know_is_asked_at_most_once_a_day(yahoo):
    asked_per_day = []
    for _ in range(3):
        before = yahoo["info"]["GONE"]
        run(yahoo, PER_DAY)
        asked_per_day.append(yahoo["info"]["GONE"] - before)
    # Three tries in a row on the first day, then one a day (before: 96 a day).
    assert asked_per_day == [3, 1, 1]
    assert maintenance.UNANSWERED_FREE_TRIES == 3
    assert tally()["GONE"]["fails"] == 5
    # The holding, the watchlist name, the alert's ticker and the benchmark
    # are quoted and read on every one of the 288 refreshes, as before.
    for symbol in ANSWERED:
        assert yahoo["quoted"][symbol] == 3 * PER_DAY, symbol
        assert yahoo["info"][symbol] == 3 * PER_DAY, symbol
    assert yahoo["quoted"]["GONE"] == 0  # a sold name is never quoted


def test_the_count_survives_a_restart(yahoo):
    run(yahoo, 3)
    assert yahoo["info"]["GONE"] == 3
    # A new process: fx's memory is gone, the count is in the database.
    fx.forget_stored()
    run(yahoo, PER_DAY - 3)
    assert yahoo["info"]["GONE"] == 3


def test_the_first_answer_clears_the_count(yahoo):
    run(yahoo, 2)
    assert tally() == {"GONE": {"fails": 2, "last": (START + CYCLE).isoformat()}}
    yahoo["knows"]["GONE"] = "USD"  # Yahoo lists it again
    run(yahoo, 1)
    assert tally() == {}
    assert fx.stored_currency("GONE") == "USD"
    run(yahoo, 10)
    assert yahoo["info"]["GONE"] == 3  # stored: never asked again


def test_an_answer_from_elsewhere_clears_the_count(yahoo):
    run(yahoo, 4)
    assert tally()["GONE"]["fails"] == 3
    # The Research page read the name's info and Yahoo named a currency.
    fx.ticker_currency("GONE", {"currency": "GBP"})
    run(yahoo, 1)
    assert tally() == {}


def test_a_watchlist_name_yahoo_misses_is_read_as_soon_as_it_answers(yahoo):
    """A tracked name is read by tracked_symbols on every refresh, so a few
    missed answers never hold it back a day."""
    with SessionLocal() as db:
        db.add(WatchlistItem(ticker="NEW"))
        db.commit()
    for cycle in range(5):
        before = yahoo["info"]["NEW"]
        run(yahoo, 1)
        # Read on every refresh (the stub has no info cache, so the first
        # refreshes count the store's own try too; the app's cache serves it).
        assert yahoo["info"]["NEW"] > before, cycle
    # Counted (the store's own tries stop after three), but the reads go on.
    assert tally()["NEW"]["fails"] == maintenance.UNANSWERED_FREE_TRIES
    yahoo["knows"]["NEW"] = "USD"
    run(yahoo, 1)
    assert fx.stored_currency("NEW") == "USD"
    assert "NEW" not in tally()


def test_a_name_whose_trades_are_deleted_leaves_the_count(yahoo):
    run(yahoo, 1)
    assert "GONE" in tally()
    with SessionLocal() as db:
        db.query(Transaction).filter(Transaction.ticker == "GONE").delete()
        db.commit()
    run(yahoo, 1)
    assert tally() == {}
