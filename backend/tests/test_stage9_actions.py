"""Stage 9: the daily read of each holding's dividends and splits from Yahoo
(services/actions.py), its place in the maintenance loop, the fetch wrapper
and /api/status. Yahoo is always a stub here."""
import asyncio
from datetime import date, datetime, timedelta

import pandas as pd
import pytest
import yfinance as yf
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import ActionCheck, DividendEvent, SplitEvent, Transaction, TxType
from app.services import actions, maintenance, market_data

client = TestClient(app)
TODAY = date.today()


def day(n: int) -> date:
    """n days ago."""
    return TODAY - timedelta(days=n)


def trade(ticker, kind, when, qty=10.0, price=50.0):
    with SessionLocal() as db:
        db.add(Transaction(ticker=ticker, type=kind, date=when, quantity=qty, price=price))
        db.commit()


def stored(ticker):
    with SessionLocal() as db:
        divs = {e.ex_date: (e.amount, e.currency) for e in db.scalars(
            select(DividendEvent).where(DividendEvent.ticker == ticker))}
        splits = {e.date: e.ratio for e in db.scalars(
            select(SplitEvent).where(SplitEvent.ticker == ticker))}
    return divs, splits


@pytest.fixture
def yahoo(monkeypatch):
    """A stub Yahoo: ``answers[ticker]`` is what fetch_actions returns (a
    dict, None for no answer, or an exception to raise). Counts the calls."""
    state = {"answers": {}, "calls": []}

    def fake(ticker):
        state["calls"].append(ticker)
        answer = state["answers"].get(ticker)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(market_data, "fetch_actions", fake)
    return state


def answer(divs=(), splits=()):
    return {
        "dividends": [(d, a, "") if not isinstance(a, tuple) else (d, *a) for d, a in divs],
        "splits": list(splits),
    }


# ---------- what is read, and what is stored ----------


def test_reads_each_holding_and_stores_what_yahoo_lists(yahoo):
    trade("AAA", TxType.BUY, day(300))
    trade("BBB", TxType.BUY, day(200))
    yahoo["answers"]["AAA"] = answer(
        divs=[(day(250), 0.5), (day(160), 0.5), (day(70), 0.55)], splits=[(day(100), 2.0)]
    )
    yahoo["answers"]["BBB"] = answer()  # pays nothing, never split

    result = actions.sync_due(pause=0)

    assert result == {"read": 2, "failed": [], "skipped": []}
    assert sorted(yahoo["calls"]) == ["AAA", "BBB"]
    divs, splits = stored("AAA")
    assert divs == {day(250): (0.5, ""), day(160): (0.5, ""), day(70): (0.55, "")}
    assert splits == {day(100): 2.0}
    assert stored("BBB") == ({}, {})
    with SessionLocal() as db:
        for ticker in ("AAA", "BBB"):
            check = db.get(ActionCheck, ticker)
            assert check.fetched_at is not None and check.error == ""


def test_watchlist_only_and_dividend_only_tickers_are_not_read(yahoo):
    with SessionLocal() as db:
        db.add(Transaction(ticker="CCC", type=TxType.DIVIDEND, date=day(30), price=5.0))
        db.commit()
    assert actions.sync_due(pause=0)["read"] == 0
    assert yahoo["calls"] == []


def test_events_far_before_the_first_trade_and_nonsense_are_not_kept(yahoo):
    trade("AAA", TxType.BUY, day(100))
    yahoo["answers"]["AAA"] = {
        "dividends": [
            (day(100 + actions.KEEP_BEFORE_FIRST_TRADE_DAYS + 5), 0.4, ""),  # too old
            (day(200), 0.5, ""),            # inside the year before the first trade: kept
            (day(50), 0.0, ""),             # no amount
            (day(40), float("nan"), ""),    # not a number
            (day(-3), 0.6, ""),             # dated in the future
            ("not a date", 0.6, ""),
            (day(20), 0.6, "USD"),
        ],
        "splits": [(day(30), 1.0), (day(25), -2.0), (day(10), 3.0)],
    }
    actions.sync_due(pause=0)
    divs, splits = stored("AAA")
    assert divs == {day(200): (0.5, ""), day(20): (0.6, "USD")}
    assert splits == {day(10): 3.0}


# ---------- once a day, across restarts ----------


def test_runs_once_a_day_and_a_restart_does_not_ask_again(yahoo):
    trade("AAA", TxType.BUY, day(300))
    yahoo["answers"]["AAA"] = answer(divs=[(day(70), 0.5)])
    actions.sync_due(pause=0)
    assert yahoo["calls"] == ["AAA"]

    # The next 15-minute ticks, and a restart: the stamps are in the
    # database, the module keeps nothing in memory.
    for _ in range(3):
        assert actions.sync_due(pause=0) == {"read": 0, "failed": [], "skipped": []}
    assert not [n for n in vars(actions) if n.startswith("_last") or n.startswith("last_")]
    assert yahoo["calls"] == ["AAA"]

    # The next day it is read again, once.
    tomorrow = TODAY + timedelta(days=1)
    with SessionLocal() as db:
        later = actions._now() + timedelta(hours=actions.RETRY_SECONDS / 3600 + 1)
        assert actions.due_tickers(db, now=later, today=tomorrow) == ["AAA"]
        assert actions.due_tickers(db, now=later, today=TODAY) == []


def test_a_ticker_bought_today_is_read_at_the_next_tick(yahoo):
    trade("AAA", TxType.BUY, day(300))
    yahoo["answers"]["AAA"] = answer()
    yahoo["answers"]["BBB"] = answer(divs=[(day(1), 0.2)])
    actions.sync_due(pause=0)
    trade("BBB", TxType.BUY, day(5))
    assert actions.sync_due(pause=0)["read"] == 1
    assert yahoo["calls"] == ["AAA", "BBB"]


def test_a_sold_ticker_is_read_until_one_answer_lands_after_its_last_trade(yahoo):
    trade("AAA", TxType.BUY, day(300))
    trade("AAA", TxType.SELL, day(2))
    yahoo["answers"]["AAA"] = answer(divs=[(day(2), 0.5)])
    now = actions._now()
    with SessionLocal() as db:
        assert actions.due_tickers(db) == ["AAA"]  # never read
        actions.store(db, "AAA", yahoo["answers"]["AAA"], day(300))
        db.commit()
        # Read today, 2 days after the sale: not covered yet, asked again
        # tomorrow, and for the last time once 10 days have passed.
        soon = TODAY + timedelta(days=1)
        assert actions.due_tickers(db, now=now + timedelta(days=1), today=soon) == ["AAA"]
        check = db.get(ActionCheck, "AAA")
        check.fetched_at = check.checked_at = now + timedelta(days=9)
        db.commit()
        much_later = TODAY + timedelta(days=60)
        assert actions.due_tickers(db, now=now + timedelta(days=60), today=much_later) == []


# ---------- failures ----------


def test_one_failing_ticker_does_not_stop_the_others(yahoo):
    for ticker in ("AAA", "BBB", "CCC"):
        trade(ticker, TxType.BUY, day(300))
    yahoo["answers"]["AAA"] = answer(divs=[(day(70), 0.5)])
    yahoo["answers"]["BBB"] = RuntimeError("yahoo fell over")  # raises
    yahoo["answers"]["CCC"] = answer(divs=[(day(60), 0.3)])

    result = actions.sync_due(pause=0)

    assert result["read"] == 2 and result["failed"] == ["BBB"]
    assert stored("AAA")[0] and stored("CCC")[0]
    with SessionLocal() as db:
        check = db.get(ActionCheck, "BBB")
        assert check.fetched_at is None and check.error


def test_a_ticker_that_is_not_on_yahoo_is_stamped_and_left_for_a_day(yahoo):
    trade("NOTREAL", TxType.BUY, day(300))
    yahoo["answers"]["NOTREAL"] = None
    assert actions.sync_due(pause=0)["failed"] == ["NOTREAL"]
    assert actions.sync_due(pause=0)["failed"] == []  # not asked again
    assert yahoo["calls"] == ["NOTREAL"]
    now = actions._now()
    with SessionLocal() as db:
        almost = now + timedelta(seconds=actions.UNKNOWN_RETRY_SECONDS - 60)
        assert actions.due_tickers(db, now=almost) == []
        assert actions.due_tickers(
            db, now=now + timedelta(seconds=actions.UNKNOWN_RETRY_SECONDS + 60)
        ) == ["NOTREAL"]


def test_a_failed_read_of_a_known_ticker_waits_before_it_is_tried_again(yahoo):
    trade("AAA", TxType.BUY, day(300))
    yahoo["answers"]["AAA"] = answer(divs=[(day(70), 0.5)])
    with SessionLocal() as db:
        yesterday = actions._now() - timedelta(days=1)
        actions.store(db, "AAA", yahoo["answers"]["AAA"], day(300), now=yesterday)
        db.commit()
    yahoo["answers"]["AAA"] = None  # today Yahoo does not answer
    assert actions.sync_due(pause=0)["failed"] == ["AAA"]
    for _ in range(4):  # the next ticks do not hammer it
        actions.sync_due(pause=0)
    assert yahoo["calls"] == ["AAA"]
    with SessionLocal() as db:
        retry_at = actions._now() + timedelta(seconds=actions.RETRY_SECONDS + 60)
        assert actions.due_tickers(db, now=retry_at) == ["AAA"]
    assert stored("AAA")[0] == {day(70): (0.5, "")}  # nothing stored was lost


def test_a_failure_storm_ends_the_run_and_the_next_ticks_stay_quiet(yahoo):
    tickers = [f"T{i:02d}" for i in range(12)]
    for ticker in tickers:
        trade(ticker, TxType.BUY, day(300))  # every answer is None: an outage

    result = actions.sync_due(pause=0)

    assert len(yahoo["calls"]) == actions.STORM_FAILURES
    assert result["failed"] == tickers[: actions.STORM_FAILURES]
    assert result["skipped"] == tickers[actions.STORM_FAILURES:]
    for _ in range(5):
        assert actions.sync_due(pause=0) == {"read": 0, "failed": [], "skipped": []}
    assert len(yahoo["calls"]) == actions.STORM_FAILURES


def test_no_more_than_a_batch_per_tick(yahoo, monkeypatch):
    monkeypatch.setattr(actions, "MAX_PER_RUN", 3)
    for i in range(7):
        trade(f"T{i}", TxType.BUY, day(300))
        yahoo["answers"][f"T{i}"] = answer()
    assert actions.sync_due(pause=0)["read"] == 3
    assert actions.sync_due(pause=0)["read"] == 3
    assert actions.sync_due(pause=0)["read"] == 1
    assert actions.sync_due(pause=0)["read"] == 0


@pytest.mark.parametrize("bad", [None, {"dividends": [], "splits": []}, "garbage", {}])
def test_a_failed_or_empty_answer_never_wipes_a_stored_history(yahoo, bad):
    trade("AAA", TxType.BUY, day(300))
    good = answer(divs=[(day(250), 0.5), (day(70), 0.55)], splits=[(day(100), 2.0)])
    with SessionLocal() as db:
        actions.store(db, "AAA", good, day(300))
        actions.store(db, "AAA", bad, day(300))
        db.commit()
    assert stored("AAA") == ({day(250): (0.5, ""), day(70): (0.55, "")}, {day(100): 2.0})


def test_yahoo_revising_its_history_is_followed_but_a_cut_off_answer_is_not(yahoo):
    trade("AAA", TxType.BUY, day(400))
    first = answer(
        divs=[(day(340), 0.5), (day(250), 0.5), (day(160), 0.5), (day(70), 0.55)],
        splits=[(day(300), 3.0), (day(100), 2.0)],
    )
    # Next day: one amount revised, one ex-date moved a day, one split gone
    # (it was a mistake), and the answer starts later than the first did.
    second = answer(
        divs=[(day(250), 0.5), (day(159), 0.5), (day(70), 0.6)], splits=[(day(300), 3.0)]
    )
    with SessionLocal() as db:
        actions.store(db, "AAA", first, day(400))
        db.commit()
        actions.store(db, "AAA", second, day(400))
        db.commit()
    divs, splits = stored("AAA")
    assert divs == {
        day(340): (0.5, ""),   # older than the second answer's first event: kept
        day(250): (0.5, ""),
        day(159): (0.5, ""),   # moved: the old date is gone, inside the span
        day(70): (0.6, ""),    # revised
    }
    assert splits == {day(300): 3.0}


# ---------- the maintenance loop ----------


def test_the_loop_runs_the_step_and_its_failure_stops_nothing(monkeypatch):
    ran = []
    for name in ("refresh_market_data", "check_alerts", "daily_tasks", "backup_daily",
                 "summarize_transcripts"):
        monkeypatch.setattr(maintenance, name, lambda n=name: ran.append(n))

    def broken():
        ran.append("sync_actions")
        raise RuntimeError("the step blew up")

    monkeypatch.setattr(maintenance, "sync_actions", broken)
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:  # the boot pause, then two full rounds
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(maintenance.run_forever())

    one_round = ["refresh_market_data", "check_alerts", "daily_tasks", "backup_daily",
                 "sync_actions", "summarize_transcripts"]
    assert ran == one_round * 2


def test_the_step_itself_calls_the_daily_read(yahoo):
    trade("AAA", TxType.BUY, day(300))
    yahoo["answers"]["AAA"] = answer(divs=[(day(70), 0.5)])
    maintenance.sync_actions()
    maintenance.sync_actions()
    assert yahoo["calls"] == ["AAA"]


def test_status_reports_the_last_read_and_the_failures(yahoo):
    body = client.get("/api/status").json()
    assert body["last_dividend_check"] is None and body["dividend_check_failed"] == []

    trade("AAA", TxType.BUY, day(300))
    trade("BBB", TxType.BUY, day(300))
    yahoo["answers"]["AAA"] = answer(divs=[(day(70), 0.5)])
    actions.sync_due(pause=0)

    body = client.get("/api/status").json()
    assert body["dividend_check_failed"] == ["BBB"]
    read_at = datetime.fromisoformat(body["last_dividend_check"])
    assert read_at.tzinfo is not None
    assert abs((datetime.now(read_at.tzinfo) - read_at).total_seconds()) < 120


# ---------- the yfinance wrapper ----------


class FakeTicker:
    """What yfinance's Ticker gives for the three calls the wrapper makes."""
    dividends = None
    splits = None
    meta: dict = {}
    raises = None

    def __init__(self, symbol):
        self.symbol = symbol

    def get_dividends(self, period="max"):
        if self.raises:
            raise self.raises
        return self.dividends

    def get_splits(self, period="max"):
        return self.splits

    def get_history_metadata(self):
        return self.meta


def series(rows, tz="America/New_York"):
    index = pd.DatetimeIndex([pd.Timestamp(d, tz=tz) for d, _ in rows])
    return pd.Series([v for _, v in rows], index=index, dtype=float)


def test_fetch_actions_reads_dates_in_the_exchanges_own_day(monkeypatch):
    class T(FakeTicker):
        # 09:30 New York is 14:30 UTC; 08:00 London in summer is 07:00 UTC.
        dividends = series([("2026-08-13 09:30", 0.64), ("2026-05-14 09:30", 0.64)])
        splits = series([("2004-03-16 09:30", 2.0)])
        meta = {"symbol": "AAA", "currency": "USD"}

    monkeypatch.setattr(yf, "Ticker", T)
    out = market_data.fetch_actions("AAA")
    assert out == {
        "dividends": [(date(2026, 8, 13), 0.64, ""), (date(2026, 5, 14), 0.64, "")],
        "splits": [(date(2004, 3, 16), 2.0)],
    }


def test_fetch_actions_keeps_a_dividends_own_currency(monkeypatch):
    index = pd.DatetimeIndex([pd.Timestamp("2026-06-04 08:00", tz="Europe/London")])

    class T(FakeTicker):
        dividends = pd.DataFrame({"Dividends": [0.39], "currency": ["USD"]}, index=index)
        splits = pd.Series(dtype=float)
        meta = {"symbol": "AAA.L", "currency": "GBp"}

    monkeypatch.setattr(yf, "Ticker", T)
    assert market_data.fetch_actions("AAA.L") == {
        "dividends": [(date(2026, 6, 4), 0.39, "USD")], "splits": [],
    }


def test_fetch_actions_tells_no_answer_from_no_dividends(monkeypatch):
    class Empty(FakeTicker):  # a real ticker that pays nothing
        dividends = pd.Series(dtype=float)
        splits = pd.Series(dtype=float)
        meta = {"symbol": "AAA", "currency": "USD"}

    class Failed(FakeTicker):  # yfinance swallowed an error: same empty lists
        dividends = pd.Series(dtype=float)
        splits = pd.Series(dtype=float)
        meta = {"YF repair?": False}

    class Raises(FakeTicker):
        raises = RuntimeError("rate limited")

    monkeypatch.setattr(yf, "Ticker", Empty)
    assert market_data.fetch_actions("AAA") == {"dividends": [], "splits": []}
    monkeypatch.setattr(yf, "Ticker", Failed)
    assert market_data.fetch_actions("AAA") is None
    monkeypatch.setattr(yf, "Ticker", Raises)
    assert market_data.fetch_actions("AAA") is None
