"""Earnings-calendar cache: fetch/filter/stamp mechanics and the digest read."""
from datetime import date, timedelta

import pytest

from app.models import Setting, Transaction, TxType, WatchlistItem
from app.services import earnings

TODAY = date.today()
D1 = (TODAY + timedelta(days=1)).isoformat()
D40 = (TODAY + timedelta(days=40)).isoformat()
PAST = (TODAY - timedelta(days=10)).isoformat()

CSV = (
    "symbol,name,reportDate,fiscalDateEnding,estimate,currency\n"
    f"AAPL,Apple Inc,{D40},2026-09-30,1.5,USD\n"
    f"NVDA,NVIDIA,{D1},2026-07-31,0.9,USD\n"
    f"NVDA,NVIDIA,{D40},2026-10-31,1.0,USD\n"
    f"ZZZZ,Untracked Corp,{D1},2026-09-30,,USD\n"
)


@pytest.fixture
def fetch_stub(monkeypatch):
    """Stub the HTTP layer under the alphavantage gate — the gate's budget
    accounting stays real, so these tests also exercise it."""
    from app.services import alphavantage

    monkeypatch.setattr(alphavantage, "MIN_CALL_INTERVAL_SECONDS", 0.0)
    state = {"calls": 0, "body": CSV, "status": 200}

    class Resp:
        def __init__(self):
            self.text = state["body"]

        def raise_for_status(self):
            if state["status"] != 200:
                raise RuntimeError(f"HTTP {state['status']}")

    def fake_get(url, params=None, timeout=None):
        state["calls"] += 1
        state["params"] = params
        return Resp()

    monkeypatch.setattr(alphavantage.httpx, "get", fake_get)
    # The refresh also captures dividend fields via market_data.get_info —
    # keep that offline here (test_calendar covers the parse).
    from app.services import market_data

    monkeypatch.setattr(market_data, "get_info", lambda t: {})
    return state


def seed(db):
    db.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 2),
                        quantity=1, price=100),
            WatchlistItem(ticker="NVDA", target_price=None),
            Setting(key="alphavantage_api_key", value="k"),
        ]
    )
    db.commit()


def test_refresh_filters_to_tracked_and_reads_next(db_session, fetch_stub):
    seed(db_session)
    earnings.ensure_fresh(db_session)

    assert fetch_stub["calls"] == 1
    assert fetch_stub["params"]["function"] == "EARNINGS_CALENDAR"
    c = earnings.cache(db_session)
    assert set(c["events"]) == {"AAPL", "NVDA"}  # ZZZZ filtered out
    assert c["events"]["NVDA"] == sorted({D1, D40})
    nxt = earnings.next_earnings(db_session, ["aapl", "NVDA", "MSFT"])
    assert nxt == {"AAPL": D40, "NVDA": D1}  # earliest upcoming per name


def test_refresh_stamps_once_per_day(db_session, fetch_stub):
    seed(db_session)
    earnings.ensure_fresh(db_session)
    earnings.ensure_fresh(db_session)
    assert fetch_stub["calls"] == 1  # second call same day = no-op


def test_error_response_keeps_stale_cache(db_session, fetch_stub):
    seed(db_session)
    earnings.ensure_fresh(db_session)
    good = earnings.cache(db_session)

    # Next day the endpoint answers a JSON notice (rate limit / bad key).
    stale = dict(good)
    stale["fetched_at"] = "2000-01-01T00:00:00"
    from app.routers.settings import _set_setting
    import json

    _set_setting(db_session, earnings.CACHE_KEY, json.dumps(stale))
    db_session.commit()
    fetch_stub["body"] = '{"Information": "rate limited"}'
    earnings.ensure_fresh(db_session)
    assert fetch_stub["calls"] == 2  # it tried
    assert earnings.cache(db_session)["events"] == good["events"]  # kept


def test_no_key_never_calls(db_session, fetch_stub):
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY,
                               date=date(2025, 1, 2), quantity=1, price=100))
    db_session.commit()
    earnings.ensure_fresh(db_session)
    assert fetch_stub["calls"] == 0
    assert earnings.next_earnings(db_session, ["AAPL"]) == {}


def test_past_dates_never_surface(db_session, fetch_stub):
    seed(db_session)
    fetch_stub["body"] = (
        "symbol,name,reportDate,fiscalDateEnding,estimate,currency\n"
        f"AAPL,Apple Inc,{PAST},2026-06-30,1.5,USD\n"
    )
    earnings.ensure_fresh(db_session)
    assert earnings.next_earnings(db_session, ["AAPL"]) == {}


def test_refresh_carries_recent_past_dates_through(db_session, fetch_stub):
    """AV's calendar is forward-only — yesterday's print vanishes from the
    next fetch. The refresh carries KEEP_PAST_DAYS (~13 months) from the old
    cache: the transcript retry window survives, and the Calendar tab's
    history accumulates without ever spending a backfill call."""
    import json as _json
    from app.routers.settings import _set_setting

    seed(db_session)
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    old_gone = (TODAY - timedelta(days=earnings.KEEP_PAST_DAYS + 20)).isoformat()
    _set_setting(db_session, earnings.CACHE_KEY, _json.dumps({
        "fetched_at": "2000-01-01T00:00:00",
        "events": {"AAPL": [yesterday, old_gone]},
        "fiscal_ends": {"AAPL": {yesterday: "2026-06-30"}},
    }))
    db_session.commit()

    earnings.ensure_fresh(db_session)  # fresh CSV has only future AAPL/NVDA dates
    c = earnings.cache(db_session)
    assert yesterday in c["events"]["AAPL"]          # carried over
    assert old_gone not in c["events"]["AAPL"]       # past the keep window
    assert c["fiscal_ends"]["AAPL"][yesterday] == "2026-06-30"


def test_bodiless_or_non_csv_answer_keeps_the_stale_cache(db_session, fetch_stub):
    seed(db_session)
    earnings.ensure_fresh(db_session)
    good = earnings.cache(db_session)
    stale = dict(good)
    stale["fetched_at"] = "2000-01-01T00:00:00"
    from app.routers.settings import _set_setting
    import json

    _set_setting(db_session, earnings.CACHE_KEY, json.dumps(stale))
    db_session.commit()
    fetch_stub["body"] = ""  # a 200 with nothing in it
    earnings.ensure_fresh(db_session)
    assert fetch_stub["calls"] == 2
    assert earnings.cache(db_session)["events"] == good["events"]


@pytest.fixture
def far_east_clock(monkeypatch):
    """Run under a local zone 14h ahead of UTC: from 10:00 UTC the local
    calendar day is already tomorrow, the skew that made the once-per-day
    jobs repeat on every tick after local midnight in Europe."""
    import os
    import time

    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    yield
    os.environ.pop("TZ", None)
    time.tzset()


def test_daily_gate_survives_a_local_day_ahead_of_utc(db_session, fetch_stub, far_east_clock):
    seed(db_session)
    earnings.ensure_fresh(db_session)
    earnings.ensure_fresh(db_session)
    assert fetch_stub["calls"] == 1
