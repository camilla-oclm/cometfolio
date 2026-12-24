"""Price store: delta fetching, offline fallback and self-healing."""
from datetime import date, timedelta

import pandas as pd
import pytest
from sqlalchemy import select

from app.services import market_data, price_store

TODAY = date.today()


def days_ago(n: int) -> pd.Timestamp:
    return pd.Timestamp(TODAY - timedelta(days=n))


@pytest.fixture
def fetch_log(monkeypatch):
    """Stub market_data.fetch_daily_bars, recording every call. Closes-only
    by default (lows/highs empty — the store keeps NULL ranges); a test that
    cares about ranges seeds state["bars"] with (closes, lows, highs)."""
    state = {"calls": [], "frames": [], "bars": []}

    def fake_fetch(tickers, start):
        state["calls"].append((tuple(tickers), start))
        if state["bars"]:
            return state["bars"].pop(0)
        closes = state["frames"].pop(0) if state["frames"] else pd.DataFrame()
        return closes, pd.DataFrame(), pd.DataFrame()

    monkeypatch.setattr(market_data, "fetch_daily_bars", fake_fetch)
    monkeypatch.setattr(price_store, "_earliest_requested", {})
    monkeypatch.setattr(price_store, "_last_delta_attempt", {})
    return state


def frame(values: dict[str, list[float]], start_days_ago: int) -> pd.DataFrame:
    n = len(next(iter(values.values())))
    idx = pd.DatetimeIndex([days_ago(start_days_ago - i) for i in range(n)])
    return pd.DataFrame(values, index=idx)


def test_first_call_fetches_and_stores(db_session, fetch_log):
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0]}, 4)]
    start = (TODAY - timedelta(days=10)).isoformat()

    out = price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 1
    assert list(out.columns) == ["AAPL"]
    assert len(out) == 3
    assert price_store.row_count(db_session) == 3


def test_fresh_store_serves_without_fetching(db_session, fetch_log):
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0]}, 3)]  # up to yesterday
    start = (TODAY - timedelta(days=10)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 1

    out = price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 1  # no second network call
    assert len(out) == 3


def test_stale_store_fetches_only_the_delta(db_session, fetch_log):
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, 9)]  # ends 8 days ago
    start = (TODAY - timedelta(days=30)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)

    fetch_log["frames"] = [frame({"AAPL": [101.0, 103.0, 104.0]}, 8)]
    out = price_store.get_closes(["AAPL"], start, session=db_session)

    assert len(fetch_log["calls"]) == 2
    _, delta_start = fetch_log["calls"][1]
    # Delta starts near the stored edge (with overlap), not at `start`.
    assert delta_start > start
    assert len(out) == 4  # 2 stored + overlap update + 2 new days
    assert float(out["AAPL"].iloc[-1]) == 104.0


def test_offline_serves_stored_data(db_session, fetch_log):
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, 9)]
    start = (TODAY - timedelta(days=30)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)

    # Network now fails (empty frames forever)
    out = price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(out) == 2
    assert float(out["AAPL"].iloc[-1]) == 101.0


def test_adjustment_triggers_full_refetch(db_session, fetch_log):
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0]}, 9)]
    start = (TODAY - timedelta(days=30)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)

    # Delta overlap disagrees by 50% (e.g. a 2:1 split) -> full refetch
    fetch_log["frames"] = [
        frame({"AAPL": [51.0, 52.0, 53.0]}, 8),          # delta (mismatching overlap)
        frame({"AAPL": [50.0, 51.0, 52.0, 53.0]}, 9),    # full history, adjusted
    ]
    out = price_store.get_closes(["AAPL"], start, session=db_session)

    assert len(fetch_log["calls"]) == 3  # initial, delta, full refetch
    assert fetch_log["calls"][2][1] == start
    assert float(out["AAPL"].iloc[0]) == 50.0  # old unadjusted rows purged
    assert len(out) == 4


def test_failed_adjustment_refetch_keeps_existing_rows(db_session, fetch_log):
    """If the post-adjustment full refetch returns empty (Yahoo down mid-run),
    keep the stored rows instead of purging a ticker's whole history to nothing."""
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0]}, 9)]
    start = (TODAY - timedelta(days=30)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert price_store.row_count(db_session) == 2

    # Delta overlap mismatches (triggers a full refetch), but the refetch fails.
    fetch_log["frames"] = [
        frame({"AAPL": [51.0, 52.0, 53.0]}, 8),  # delta (mismatching overlap)
        pd.DataFrame(),                           # full refetch returns nothing
    ]
    out = price_store.get_closes(["AAPL"], start, session=db_session)

    assert len(fetch_log["calls"]) == 3          # initial, delta, refetch attempt
    assert price_store.row_count(db_session) > 0  # NOT wiped to zero
    assert not out.empty and "AAPL" in out.columns


def test_failed_deep_fetch_is_retried_not_memoized(db_session, fetch_log):
    """A failed full-history fetch must not memoize the requested depth, or deep
    history would never be re-requested until the process restarts."""
    recent = (TODAY - timedelta(days=6)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, 5)]  # ends ~4d ago
    price_store.get_closes(["AAPL"], recent, session=db_session)
    assert len(fetch_log["calls"]) == 1

    older = (TODAY - timedelta(days=60)).isoformat()
    fetch_log["frames"] = [pd.DataFrame()]  # deep fetch fails
    price_store.get_closes(["AAPL"], older, session=db_session)
    assert len(fetch_log["calls"]) == 2  # attempted the deep fetch

    # Yahoo recovers: the same deep request must retry, not be silently skipped.
    fetch_log["frames"] = [frame({"AAPL": [90.0, 92.0, 95.0, 100.0, 101.0]}, 59)]
    out = price_store.get_closes(["AAPL"], older, session=db_session)
    assert len(fetch_log["calls"]) == 3          # retried (would be 2 with the bug)
    assert float(out["AAPL"].iloc[0]) == 90.0     # deep history now present


def test_low_high_persist_and_survive_rangeless_refetch(db_session, fetch_log):
    """Fetched daily ranges land beside the close, and a later fetch that
    comes back without ranges must not blank them (COALESCE upsert) — the
    scorecard's was-the-level-offered check reads them."""
    from app.models import PriceBar

    # The store ends two WEEKDAYS ago (not two calendar days: on a Sunday
    # that is Friday's session, which the store rightly does not refetch),
    # so the second read below is stale on every day of the week.
    end = _weekdays_ago(2)
    closes = frame({"AAPL": [100.0, 101.0]}, end + 1)
    fetch_log["bars"] = [(closes, closes - 1.0, closes + 1.0)]
    start = (TODAY - timedelta(days=10)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)

    rows = db_session.query(PriceBar).order_by(PriceBar.date).all()
    assert [(r.low, r.high) for r in rows] == [(99.0, 101.0), (100.0, 102.0)]

    # Store ends two weekdays ago -> stale -> a delta fetch, closes-only this time.
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, end + 1)]
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 2
    rows = db_session.query(PriceBar).order_by(PriceBar.date).all()
    assert [(r.low, r.high) for r in rows] == [(99.0, 101.0), (100.0, 102.0)]


def _weekdays_ago(n: int) -> int:
    """Calendar days back to the n-th previous weekday (n >= 1)."""
    d = TODAY
    steps = 0
    while n > 0:
        d -= timedelta(days=1)
        steps += 1
        if d.weekday() < 5:
            n -= 1
    return steps


def test_todays_in_progress_bar_is_never_stored(db_session, fetch_log):
    """A frame ending with today's row (the session in progress) keeps only
    the completed sessions — the opening-minute print is not a close."""
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0]}, 2)]  # ..., yesterday, today
    start = (TODAY - timedelta(days=10)).isoformat()
    out = price_store.get_closes(["AAPL"], start, session=db_session)
    assert price_store.row_count(db_session) == 2
    assert out.index[-1].date() < TODAY


def test_store_holding_the_last_session_does_not_refetch_over_the_weekend(db_session, fetch_log):
    """Stored through the previous weekday = nothing is missing; the old
    calendar-day gate re-downloaded every name on every tick from Sunday
    until Monday's open."""
    n = _weekdays_ago(1)
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, n + 1)]  # ends on the last weekday
    start = (TODAY - timedelta(days=30)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 1
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 1  # no delta fetch


def test_missing_session_is_retried_at_most_every_few_hours(db_session, fetch_log, monkeypatch):
    n = _weekdays_ago(3)
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, n + 1)]  # two sessions behind
    start = (TODAY - timedelta(days=30)).isoformat()
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 1

    clock = {"t": 1000.0}
    monkeypatch.setattr(price_store.time, "monotonic", lambda: clock["t"])
    fetch_log["frames"] = [pd.DataFrame()]  # Yahoo has nothing new yet
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 2  # first retry goes out
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 2  # ...but not again on the next tick
    clock["t"] += price_store.DELTA_RETRY_SECONDS
    fetch_log["frames"] = [pd.DataFrame()]
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert len(fetch_log["calls"]) == 3


# --- quote-path cross-check: a store left on a stale adjustment basis ---------


def _stored(db) -> list[float]:
    """Closes in date order, read from the table (get_closes would schedule
    a delta fetch whenever the fixture bars end before the last weekday)."""
    from app.models import PriceBar

    return [r.close for r in db.query(PriceBar).order_by(PriceBar.date).all()]


def _quotes(daily_by_days_ago: dict[int, float], ticker: str = "AAPL") -> dict:
    """A get_quotes-shaped dict whose `daily` map holds one bar per entry
    (days ago -> close), the way _fetch_quotes anchors a quote."""
    daily = {(TODAY - timedelta(days=n)).isoformat(): v for n, v in daily_by_days_ago.items()}
    return {ticker: {"price": 1.0, "prev_close": 1.0, "close": 1.0, "session": "closed", "daily": daily}}


@pytest.fixture
def rewrite_state(monkeypatch):
    monkeypatch.setattr(price_store, "_last_rewrite_attempt", {})
    monkeypatch.setattr(price_store, "recent_rewrites", [])


def test_verify_rewrites_a_history_on_a_stale_basis(db_session, fetch_log, rewrite_state):
    """After a split: the newest stored bar already matches Yahoo (post-split),
    the older ones are still pre-split (2x). Nothing in the delta path would
    ever look at them again; the quote path's daily bars catch it."""
    start = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0, 104.0, 53.0]}, 5)]  # 5,4,3,2 days ago
    price_store.get_closes(["AAPL"], start, session=db_session)

    quotes = _quotes({4: 51.0, 3: 52.0, 2: 53.0})
    fetch_log["frames"] = [frame({"AAPL": [50.0, 51.0, 52.0, 53.0]}, 5)]  # full history, adjusted
    healed = price_store.verify_against_quotes(quotes, start, session=db_session)

    assert healed == ["AAPL"]
    assert len(fetch_log["calls"]) == 2 and fetch_log["calls"][1][1] == start
    assert _stored(db_session) == [50.0, 51.0, 52.0, 53.0]
    assert price_store.recent_rewrites[-1][0] == "AAPL"


def test_verify_rewrite_is_never_shallower_than_the_store(db_session, fetch_log, rewrite_state):
    """A rewrite replaces a ticker's rows, so it reaches back as far as the
    store already does, however little the caller asks for. Otherwise the
    closes kept for the year-to-date move would go at the next adjustment."""
    deep = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0, 104.0, 53.0]}, 5)]  # 5,4,3,2 days ago
    price_store.get_closes(["AAPL"], deep, session=db_session)

    shallow = (TODAY - timedelta(days=3)).isoformat()  # this caller needs less
    quotes = _quotes({4: 51.0, 3: 52.0, 2: 53.0})
    fetch_log["frames"] = [frame({"AAPL": [50.0, 51.0, 52.0, 53.0]}, 5)]
    assert price_store.verify_against_quotes(quotes, shallow, session=db_session) == ["AAPL"]

    assert fetch_log["calls"][1][1] == (TODAY - timedelta(days=5)).isoformat()  # the first stored bar
    assert _stored(db_session) == [50.0, 51.0, 52.0, 53.0]


def test_a_stale_delta_rewrite_is_never_shallower_than_the_store(db_session, fetch_log):
    """The same rule on the delta path: a caller that asks for a short window
    and trips over an adjustment refetches from the store's first bar."""
    deep = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0]}, 9)]  # 9 and 8 days ago
    price_store.get_closes(["AAPL"], deep, session=db_session)

    shallow = (TODAY - timedelta(days=8)).isoformat()
    fetch_log["frames"] = [
        frame({"AAPL": [51.0, 52.0, 53.0]}, 8),              # the delta, on the new basis
        frame({"AAPL": [50.0, 51.0, 52.0, 53.0]}, 9),        # the full refetch
    ]
    price_store.get_closes(["AAPL"], shallow, session=db_session)

    assert fetch_log["calls"][-1][1] == (TODAY - timedelta(days=9)).isoformat()  # the first stored bar
    assert _stored(db_session) == [50.0, 51.0, 52.0, 53.0]


def test_verify_fills_a_hole_inside_the_covered_range(db_session, fetch_log, rewrite_state):
    """Sessions missing between stored bars (the vendor once answered with the
    last three days absent) count as disagreement — ffill would otherwise
    carry a stale close across them forever."""
    start = (TODAY - timedelta(days=30)).isoformat()
    idx = pd.DatetimeIndex([days_ago(5), days_ago(2)])
    fetch_log["frames"] = [pd.DataFrame({"AAPL": [100.0, 103.0]}, index=idx)]
    price_store.get_closes(["AAPL"], start, session=db_session)
    assert price_store.row_count(db_session) == 2

    quotes = _quotes({4: 101.0, 3: 102.0, 2: 103.0})
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0, 103.0]}, 5)]
    assert price_store.verify_against_quotes(quotes, start, session=db_session) == ["AAPL"]
    assert price_store.row_count(db_session) == 4


def test_verify_agreeing_store_costs_no_network(db_session, fetch_log, rewrite_state):
    """Bars that match, plus sessions NEWER than the store's last bar (the
    delta fetch's business), trigger nothing."""
    start = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0]}, 4)]  # 4, 3 days ago
    price_store.get_closes(["AAPL"], start, session=db_session)

    quotes = _quotes({4: 100.0, 3: 101.004, 2: 150.0, 1: 160.0})  # newer sessions ignored
    assert price_store.verify_against_quotes(quotes, start, session=db_session) == []
    assert len(fetch_log["calls"]) == 1
    # A ticker the store never held is get_closes' business, not a rewrite.
    assert price_store.verify_against_quotes(_quotes({2: 9.0}, "MSFT"), start, session=db_session) == []
    assert len(fetch_log["calls"]) == 1


def test_verify_rejects_a_refetch_on_yet_another_basis(db_session, fetch_log, rewrite_state, monkeypatch):
    """A rewrite only lands when the refetched history agrees with the bars
    that prompted it; otherwise the stored rows stay and the retry waits
    for the delta clock — Yahoo flip-flopping must not churn the store."""
    start = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0, 104.0]}, 4)]
    price_store.get_closes(["AAPL"], start, session=db_session)

    clock = {"t": 1000.0}
    monkeypatch.setattr(price_store.time, "monotonic", lambda: clock["t"])
    quotes = _quotes({4: 50.0, 3: 51.0, 2: 52.0})
    fetch_log["frames"] = [frame({"AAPL": [25.0, 25.5, 26.0]}, 4)]  # disagrees with the daily bars
    assert price_store.verify_against_quotes(quotes, start, session=db_session) == []
    assert len(fetch_log["calls"]) == 2
    assert _stored(db_session) == [100.0, 102.0, 104.0]  # untouched
    assert price_store.recent_rewrites == []

    # Still disagreeing on the next tick -> no second attempt until the clock allows.
    price_store.verify_against_quotes(quotes, start, session=db_session)
    assert len(fetch_log["calls"]) == 2
    clock["t"] += price_store.DELTA_RETRY_SECONDS
    fetch_log["frames"] = [frame({"AAPL": [50.0, 51.0, 52.0]}, 4)]  # vendor consistent now
    assert price_store.verify_against_quotes(quotes, start, session=db_session) == ["AAPL"]


def test_verify_rejects_a_refetch_missing_reference_sessions(db_session, fetch_log, rewrite_state):
    start = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0, 104.0]}, 4)]
    price_store.get_closes(["AAPL"], start, session=db_session)

    quotes = _quotes({4: 50.0, 3: 51.0, 2: 52.0})
    fetch_log["frames"] = [frame({"AAPL": [50.0, 51.0]}, 4)]  # the newest session is missing
    assert price_store.verify_against_quotes(quotes, start, session=db_session) == []
    assert _stored(db_session) == [100.0, 102.0, 104.0]


# --- the daily look further back: sessions Yahoo served late -------------------


@pytest.fixture
def recent_state(monkeypatch, rewrite_state):
    monkeypatch.setattr(price_store, "_last_recent_verify", float("-inf"))
    monkeypatch.setattr(price_store, "recent_fills", [])


def _bars(db) -> dict[str, tuple[float, float | None, float | None]]:
    from app.models import PriceBar

    return {
        r.date.isoformat(): (r.close, r.low, r.high)
        for r in db.query(PriceBar).order_by(PriceBar.date).all()
    }


def test_recent_verify_fills_a_session_yahoo_served_late(db_session, fetch_log, recent_state):
    """2026-09-07: the European session came a week late, long after the
    quote path's five bars had moved past it. The neighbours agree, so the
    session is filled in place — with its range — and nothing is refetched
    in full."""
    start = (TODAY - timedelta(days=60)).isoformat()
    idx = pd.DatetimeIndex([days_ago(n) for n in (12, 11, 10, 8, 7)])  # 9 days ago missing
    fetch_log["frames"] = [pd.DataFrame({"SAN.PA": [100.0, 101.0, 102.0, 104.0, 105.0]}, index=idx)]
    price_store.get_closes(["SAN.PA"], start, session=db_session)
    assert price_store.row_count(db_session) == 5

    closes = frame({"SAN.PA": [100.0, 101.0, 102.0, 103.0, 104.0, 105.0]}, 12)
    fetch_log["bars"] = [(closes, closes - 1.0, closes + 1.0)]
    hole = (TODAY - timedelta(days=9)).isoformat()
    assert price_store.verify_recent(start, session=db_session) == {"SAN.PA": [hole]}

    assert len(fetch_log["calls"]) == 2  # the window fetch, no full refetch
    since = (TODAY - timedelta(days=price_store.RECENT_VERIFY_DAYS)).isoformat()
    assert fetch_log["calls"][1] == (("SAN.PA",), since)
    bars = _bars(db_session)
    assert bars[hole] == (103.0, 102.0, 104.0)
    assert len(bars) == 6
    assert price_store.recent_fills == [("SAN.PA", TODAY.isoformat(), [hole])]
    assert price_store.recent_rewrites == []


def test_recent_verify_runs_once_a_day(db_session, fetch_log, recent_state, monkeypatch):
    start = (TODAY - timedelta(days=60)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0]}, 4)]
    price_store.get_closes(["AAPL"], start, session=db_session)

    clock = {"t": 1000.0}
    monkeypatch.setattr(price_store.time, "monotonic", lambda: clock["t"])
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0]}, 4)]
    assert price_store.verify_recent(start, session=db_session) == {}
    assert len(fetch_log["calls"]) == 2
    clock["t"] += price_store.RECENT_VERIFY_SECONDS - 1
    price_store.verify_recent(start, session=db_session)
    assert len(fetch_log["calls"]) == 2  # still today's answer
    clock["t"] += 1
    price_store.verify_recent(start, session=db_session)
    assert len(fetch_log["calls"]) == 3


def test_recent_verify_retries_a_failed_fetch_on_the_delta_clock(
    db_session, fetch_log, recent_state, monkeypatch
):
    start = (TODAY - timedelta(days=60)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0]}, 4)]
    price_store.get_closes(["AAPL"], start, session=db_session)

    clock = {"t": 1000.0}
    monkeypatch.setattr(price_store.time, "monotonic", lambda: clock["t"])
    price_store.verify_recent(start, session=db_session)  # Yahoo down: empty frame
    assert len(fetch_log["calls"]) == 2
    clock["t"] += price_store.DELTA_RETRY_SECONDS - 1
    price_store.verify_recent(start, session=db_session)
    assert len(fetch_log["calls"]) == 2
    clock["t"] += 1
    price_store.verify_recent(start, session=db_session)
    assert len(fetch_log["calls"]) == 3


def test_recent_verify_leaves_newer_sessions_and_unvouched_holes_alone(
    db_session, fetch_log, recent_state
):
    """Sessions after the last stored bar are the delta fetch's business,
    and a hole is only filled when enough stored neighbours agree with the
    fetch — two bars vouch for nothing."""
    start = (TODAY - timedelta(days=60)).isoformat()
    idx = pd.DatetimeIndex([days_ago(6), days_ago(4)])
    fetch_log["frames"] = [pd.DataFrame({"AAPL": [100.0, 102.0]}, index=idx)]
    price_store.get_closes(["AAPL"], start, session=db_session)

    fetch_log["frames"] = [frame({"AAPL": [100.0, 101.0, 102.0, 103.0, 104.0]}, 6)]
    assert price_store.verify_recent(start, session=db_session) == {}
    assert _stored(db_session) == [100.0, 102.0]


def test_recent_verify_rewrites_a_stale_basis_at_the_stored_depth(
    db_session, fetch_log, recent_state
):
    """Shared sessions that disagree are a basis change, not a hole: the
    validated rewrite, from as far back as the store already reaches."""
    deep = (TODAY - timedelta(days=90)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0, 104.0, 106.0]}, 5)]
    price_store.get_closes(["AAPL"], deep, session=db_session)

    start = (TODAY - timedelta(days=3)).isoformat()  # the warmer asks for less
    adjusted = frame({"AAPL": [50.0, 51.0, 52.0, 53.0]}, 5)
    fetch_log["frames"] = [adjusted, adjusted]  # the window fetch, then the full refetch
    assert price_store.verify_recent(start, session=db_session) == {}
    assert fetch_log["calls"][2][1] == (TODAY - timedelta(days=5)).isoformat()
    assert _stored(db_session) == [50.0, 51.0, 52.0, 53.0]
    assert price_store.recent_rewrites[-1][0] == "AAPL"


def test_stale_delta_rows_never_land_on_the_old_basis(db_session, fetch_log):
    """Delta overlap disagrees (adjustment) but the full refetch is unusable:
    the delta's rows must not be upserted beside the old-basis rows — that
    mixed series (one post-split bar among pre-split ones) is what a chart
    reads as a crash."""
    from app.models import PriceBar

    start = (TODAY - timedelta(days=30)).isoformat()
    fetch_log["frames"] = [frame({"AAPL": [100.0, 102.0]}, 9)]
    price_store.get_closes(["AAPL"], start, session=db_session)

    fetch_log["frames"] = [
        frame({"AAPL": [51.0, 52.0, 53.0]}, 8),  # delta on the new basis
        frame({"AAPL": [50.0, 51.0]}, 9),        # refetch truncated: rejected
    ]
    price_store.get_closes(["AAPL"], start, session=db_session)
    rows = db_session.query(PriceBar).order_by(PriceBar.date).all()
    assert [r.close for r in rows] == [100.0, 102.0]  # exactly the old rows, no 51/52/53


# ---------- retention: the keep-set and the nightly prune ----------


def _seed_tracked(db):
    """A little of everything a reader of the store asks for: an open and a
    closed position, a EUR-listed one, watchlist (incl. a CHF name), an
    alert, a resting and a cancelled order, a standing call outside its
    window, a v1 hold row the scorecard ignores, a USD deposit, a benchmark
    typed sloppily, EUR as the base."""
    from datetime import datetime

    from app.models import (
        Alert, AlertRule, AdviceCall, CashFlow, OpenOrder, Setting, Transaction,
        TxType, WatchlistItem,
    )

    d = TODAY - timedelta(days=30)
    db.add_all([
        Transaction(ticker="AAPL", type=TxType.BUY, date=d, quantity=10, price=100.0),
        Transaction(ticker="MSFT", type=TxType.BUY, date=d, quantity=5, price=300.0),
        Transaction(ticker="MSFT", type=TxType.SELL, date=d + timedelta(days=1), quantity=5, price=310.0),
        Transaction(ticker="SAP.DE", type=TxType.BUY, date=d, quantity=3, price=150.0),
        WatchlistItem(ticker="NVDA"),
        WatchlistItem(ticker="ROG.SW"),
        Alert(ticker="AMD", rule=AlertRule.PRICE_ABOVE, threshold=100.0),
        OpenOrder(ticker="INTC", side="BUY", order_type="limit", quantity=1, limit_price=20.0,
                  currency="USD", placed_at=d, status="open"),
        OpenOrder(ticker="XOM", side="BUY", order_type="limit", quantity=1, limit_price=90.0,
                  currency="USD", placed_at=d, status="cancelled"),
        AdviceCall(report_id=1, kind="moves", created_at=datetime.now() - timedelta(days=200),
                   ticker="HLT", action="buy"),
        AdviceCall(report_id=1, kind="moves", created_at=datetime.now(), ticker="TSLA",
                   action="hold"),
        CashFlow(date=d, amount=1000.0, currency="USD"),
        Setting(key="benchmark", value=" qqq "),
        Setting(key="base_currency", value="EUR"),
    ])
    db.commit()


def _seed_bars(db, ticker: str, n: int) -> None:
    from app.models import PriceBar

    for i in range(n):
        db.add(PriceBar(ticker=ticker, date=TODAY - timedelta(days=i + 1), close=1.0 + i))
    db.commit()


def _stored_tickers(db) -> set[str]:
    from app.models import PriceBar

    return set(db.scalars(select(PriceBar.ticker).distinct()).all())


def test_keep_set_spans_every_reader_of_the_store(db_session, stub_market):
    _seed_tracked(db_session)

    kept = price_store.keep_set(db_session)

    assert kept["positions"] == {"AAPL", "SAP.DE"}
    assert kept["transactions"] == {"AAPL", "MSFT", "SAP.DE"}  # closed MSFT: history replays it
    assert kept["watchlist"] == {"NVDA", "ROG.SW"}
    assert kept["alerts"] == {"AMD"}
    assert kept["orders"] == {"INTC"}  # cancelled XOM is withdrawn intent
    assert kept["calls"] == {"HLT"}  # outside its 90-day window but still scored on read; hold ignored
    assert kept["benchmark"] == {"QQQ"}
    # One pair per foreign currency of anything kept (by exchange suffix, no
    # network) plus the deposits' currencies; EUR names need nothing.
    assert kept["fx"] == {"USDEUR=X", "CHFEUR=X"}
    assert price_store.keep_symbols(db_session) == {
        "AAPL", "MSFT", "SAP.DE", "NVDA", "ROG.SW", "AMD", "INTC", "HLT", "QQQ",
        "USDEUR=X", "CHFEUR=X",
    }


def test_keep_set_covers_everything_the_warmer_writes(db_session, stub_market):
    """The 15-minute warmer must never refill what the prune deletes."""
    from app.services import maintenance

    _seed_tracked(db_session)
    symbols, pairs, _ = maintenance.tracked_symbols(db_session)

    assert set(symbols) | set(pairs) <= price_store.keep_symbols(db_session)


def test_prune_removes_only_untracked_histories(db_session, stub_market, fetch_log, caplog):
    _seed_tracked(db_session)
    for ticker, n in (("AAPL", 4), ("MSFT", 3), ("USDEUR=X", 2), ("ZZZ", 3), ("GBPEUR=X", 2)):
        _seed_bars(db_session, ticker, n)
    price_store._earliest_requested["ZZZ"] = TODAY - timedelta(days=400)
    price_store._last_delta_attempt["ZZZ"] = 1.0

    assert price_store.untracked(db_session) == {"ZZZ": 3, "GBPEUR=X": 2}  # the dry run

    with caplog.at_level("WARNING", logger="app.services.price_store"):
        out = price_store.prune_untracked(db_session)

    assert out["removed"] == {"GBPEUR=X": 2, "ZZZ": 3}
    assert (out["tickers"], out["rows"], out["date"]) == (2, 5, TODAY.isoformat())
    assert _stored_tickers(db_session) == {"AAPL", "MSFT", "USDEUR=X"}
    assert price_store.row_count(db_session) == 9
    assert "ZZZ" not in price_store._earliest_requested
    assert "ZZZ" not in price_store._last_delta_attempt
    assert "pruned 5 rows of 2 untracked ticker(s)" in caplog.text

    caplog.clear()
    again = price_store.prune_untracked(db_session)
    assert again["removed"] == {} and again["rows"] == 0
    assert "pruned" not in caplog.text  # nothing to say when nothing went


def test_prune_leaves_a_store_alone_when_nothing_is_tracked(db_session, stub_market):
    """No position, watchlist name, alert, order or call anywhere: a fresh
    or half-seeded database. Refuse to empty the store rather than
    "correctly" delete every row."""
    from app.models import Setting

    db_session.add(Setting(key="benchmark", value="SPY"))
    db_session.commit()
    _seed_bars(db_session, "ZZZ", 3)

    assert price_store.untracked(db_session) == {}
    assert price_store.prune_untracked(db_session)["removed"] == {}
    assert _stored_tickers(db_session) == {"ZZZ"}
