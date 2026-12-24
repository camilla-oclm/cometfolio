"""market_data: yf.download column-layout tolerance + the cache layer.

The layout tests are a regression for the bug where single-symbol downloads
(used for FX pairs like EURUSD=X) returned a (ticker, field) MultiIndex the
parser didn't expect, so FX rates came back None and EUR holdings showed no
value. The cache tests cover the per-ticker quote cache (subset assembly,
the fresh=True force path, the short retry TTL for failed quotes), the
size-capped store, and the single-flight behavior that keeps concurrent
misses from double-fetching Yahoo.
"""
import threading
import time

import pandas as pd
import pytest

from app.models import Setting, Transaction, TxType
from app.services import market_data

IDX = pd.to_datetime(["2026-06-09", "2026-06-10"])


@pytest.fixture(autouse=True)
def clear_cache():
    def clear():
        with market_data._cache_lock:
            market_data._cache.clear()
            market_data._inflight.clear()
            market_data._daily_gaps.clear()
        market_data._intraday_sessions.clear()

    clear()
    yield
    clear()


def fake_download(result):
    def _download(tickers="", **kwargs):
        return result
    return _download


def ohlc(values):
    return {"Open": values, "High": values, "Low": values, "Close": values,
            "Volume": [1, 1]}


def test_flat_columns_single_ticker(monkeypatch):
    df = pd.DataFrame(ohlc([1.10, 1.12]), index=IDX)
    monkeypatch.setattr(market_data.yf, "download", fake_download(df))
    q = market_data.get_quotes(["EURUSD=X"])["EURUSD=X"]
    assert q["price"] == pytest.approx(1.12)
    assert q["prev_close"] == pytest.approx(1.10)


def test_ticker_first_multiindex_single_ticker(monkeypatch):
    flat = pd.DataFrame(ohlc([1.10, 1.12]), index=IDX)
    df = pd.concat({"EURUSD=X": flat}, axis=1)  # columns: (ticker, field)
    monkeypatch.setattr(market_data.yf, "download", fake_download(df))
    q = market_data.get_quotes(["EURUSD=X"])["EURUSD=X"]
    assert q["price"] == pytest.approx(1.12)


def test_field_first_multiindex_single_ticker(monkeypatch):
    flat = pd.DataFrame(ohlc([1.10, 1.12]), index=IDX)
    df = pd.concat({"EURUSD=X": flat}, axis=1).swaplevel(axis=1)  # (field, ticker)
    monkeypatch.setattr(market_data.yf, "download", fake_download(df))
    q = market_data.get_quotes(["EURUSD=X"])["EURUSD=X"]
    assert q["price"] == pytest.approx(1.12)


def test_multi_ticker_grouped_by_ticker(monkeypatch):
    df = pd.concat(
        {
            "AAPL": pd.DataFrame(ohlc([100.0, 102.0]), index=IDX),
            "MSFT": pd.DataFrame(ohlc([400.0, 404.0]), index=IDX),
        },
        axis=1,
    )
    monkeypatch.setattr(market_data.yf, "download", fake_download(df))
    out = market_data.get_quotes(["AAPL", "MSFT"])
    assert out["AAPL"]["price"] == pytest.approx(102.0)
    assert out["MSFT"]["price"] == pytest.approx(404.0)


def test_missing_ticker_in_batch_yields_none(monkeypatch):
    df = pd.concat({"AAPL": pd.DataFrame(ohlc([100.0, 102.0]), index=IDX)}, axis=1)
    monkeypatch.setattr(market_data.yf, "download", fake_download(df))
    out = market_data.get_quotes(["AAPL", "BAD"])
    assert out["AAPL"]["price"] == pytest.approx(102.0)
    assert out["BAD"]["price"] is None


def test_download_exception_yields_all_none(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("network down")
    monkeypatch.setattr(market_data.yf, "download", boom)
    out = market_data.get_quotes(["AAPL"])
    assert out["AAPL"] == {
        "price": None, "prev_close": None, "close": None, "session": None,
    }


# ---------- get_history: a trailing NaN-Close session must not leak out ----------


class _FakeTicker:
    """Stands in for yf.Ticker(ticker) — .history() returns the given frame."""

    def __init__(self, frame):
        self._frame = frame

    def history(self, **kwargs):
        return self._frame


def test_history_drops_a_trailing_nan_close_row(monkeypatch):
    # Yahoo printed Volume for the latest session (seen on European
    # exchanges) before backfilling its OHLC — the row is otherwise real.
    idx = pd.to_datetime(["2026-07-16", "2026-07-17", "2026-07-20"])
    df = pd.DataFrame(
        {
            "Open": [21.25, 21.25, float("nan")],
            "High": [21.5, 21.75, float("nan")],
            "Low": [21.0, 21.20, float("nan")],
            "Close": [21.30, 21.645, float("nan")],
            "Volume": [1_000, 2_000, 3_000],
        },
        index=idx,
    )
    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: _FakeTicker(df))
    out = market_data.get_history("SRG.MI", period="1y")

    assert len(out) == 2  # the NaN-Close session is dropped, not just masked
    assert out["Close"].iloc[-1] == pytest.approx(21.645)
    assert not out["Close"].isna().any()


def test_history_keeps_a_fully_populated_frame_untouched(monkeypatch):
    idx = pd.to_datetime(["2026-07-16", "2026-07-17"])
    df = pd.DataFrame(ohlc([21.30, 21.645]), index=idx)
    monkeypatch.setattr(market_data.yf, "Ticker", lambda t: _FakeTicker(df))
    out = market_data.get_history("SRG.MI", period="1y")

    assert len(out) == 2
    assert out["Close"].iloc[-1] == pytest.approx(21.645)


# ---------- intraday "today" semantics (minute bars + daily anchor) ----------

def split_download(daily, minute):
    """Fake yf.download dispatching on the interval kwarg."""
    def _download(tickers="", **kwargs):
        return minute if kwargs.get("interval") == "1m" else daily
    return _download


DAILY = pd.DataFrame(ohlc([100.0, 102.0]), index=IDX)  # 9th, 10th


def minute_frame(values, day, tz=None):
    idx = pd.date_range(f"{day} 09:30", periods=len(values), freq="min", tz=tz)
    return pd.DataFrame(
        {"Open": values, "High": values, "Low": values, "Close": values,
         "Volume": [1] * len(values)},
        index=idx,
    )


def test_premarket_anchors_to_last_daily_close(monkeypatch):
    # New day (11th) pre-market trades; last daily bar is the 10th.
    minute = minute_frame([104.0, 105.0], "2026-06-11")
    monkeypatch.setattr(market_data.yf, "download", split_download(DAILY, minute))
    q = market_data.get_quotes(["AAPL"])["AAPL"]
    assert q["price"] == pytest.approx(105.0)       # latest pre-market print
    assert q["prev_close"] == pytest.approx(102.0)  # yesterday's close, not 100


def test_open_session_anchors_to_previous_daily_bar(monkeypatch):
    # Session of the 10th in progress: daily already shows a partial 10th bar.
    minute = minute_frame([102.5, 103.0], "2026-06-10")
    monkeypatch.setattr(market_data.yf, "download", split_download(DAILY, minute))
    q = market_data.get_quotes(["AAPL"])["AAPL"]
    assert q["price"] == pytest.approx(103.0)
    assert q["prev_close"] == pytest.approx(100.0)  # the bar before the 10th


def test_quote_carries_the_raw_print_label(monkeypatch):
    """The prepost and regular frames agree on the 10th's bars (an old
    fetch) -> session reads closed (stale), while print_session keeps the
    raw label so the rows can still badge the kind of print."""
    minute = minute_frame([102.5, 103.0], "2026-06-10")
    monkeypatch.setattr(market_data.yf, "download", split_download(DAILY, minute))
    q = market_data.get_quotes(["AAPL"])["AAPL"]
    assert q["session"] == "closed"
    assert q["print_session"] == "regular"


def test_tz_aware_minute_index_compares_dates(monkeypatch):
    minute = minute_frame([103.0], "2026-06-10", tz="UTC")
    monkeypatch.setattr(market_data.yf, "download", split_download(DAILY, minute))
    q = market_data.get_quotes(["AAPL"])["AAPL"]
    assert q["price"] == pytest.approx(103.0)
    assert q["prev_close"] == pytest.approx(100.0)


def test_missing_minute_data_falls_back_to_daily(monkeypatch):
    monkeypatch.setattr(
        market_data.yf, "download", split_download(DAILY, pd.DataFrame())
    )
    q = market_data.get_quotes(["AAPL"])["AAPL"]
    assert q["price"] == pytest.approx(102.0)
    assert q["prev_close"] == pytest.approx(100.0)


def test_minute_without_daily_gives_price_but_no_prev(monkeypatch):
    minute = minute_frame([105.0], "2026-06-11")
    monkeypatch.setattr(
        market_data.yf, "download", split_download(pd.DataFrame(), minute)
    )
    q = market_data.get_quotes(["AAPL"])["AAPL"]
    assert q["price"] == pytest.approx(105.0)
    assert q["prev_close"] is None


# ---------- a completed session the daily frame lacks ----------
#
# 2026-09-17/18: Yahoo's daily bars for a dozen European listings had no bar
# for Thursday and a bar without a close for Friday, while its intraday bars
# were whole. The anchors skipped both sessions: the rows read 0.00% all
# weekend (close == prev_close == Wednesday) and Monday's "day change" was a
# three-session move — Sanofi -0.6% on a day it was up 0.9%.


def closes_frame(points: dict[str, float]) -> pd.DataFrame:
    idx = pd.to_datetime(list(points))
    values = list(points.values())
    return pd.DataFrame(
        {"Open": values, "High": values, "Low": values, "Close": values,
         "Volume": [1] * len(values)},
        index=idx,
    )


def interval_download(daily, minute, hourly, calls=None):
    """Fake yf.download dispatching on the interval kwarg, counting calls."""
    def _download(tickers="", **kwargs):
        interval = kwargs.get("interval")
        if calls is not None:
            calls.append(interval)
        return {"1m": minute, "1h": hourly}.get(interval, daily)
    return _download


def test_sessions_missing_from_the_daily_frame_are_read_from_intraday_bars(monkeypatch):
    """The weekend view: the print's own session (Thursday) and the one
    before it (Wednesday) are both missing from the daily frame."""
    daily = closes_frame({"2026-06-08": 100.0, "2026-06-09": 101.0})
    minute = minute_frame([104.0, 105.0], "2026-06-11")
    hourly = closes_frame({
        "2026-06-09 15:00": 101.0, "2026-06-10 14:00": 102.5, "2026-06-10 15:00": 103.0,
        "2026-06-11 15:00": 105.0,
    })
    monkeypatch.setattr(market_data.yf, "download", interval_download(daily, minute, hourly))
    q = market_data.get_quotes(["SAN.PA"])["SAN.PA"]
    assert q["session"] == "closed"
    assert q["close"] == pytest.approx(105.0)       # Thursday's, from the regular frame
    assert q["prev_close"] == pytest.approx(103.0)  # Wednesday's, from the hourly bars
    # The store verifies against `daily`: Yahoo's own bars, nothing added.
    assert q["daily"] == {"2026-06-08": 100.0, "2026-06-09": 101.0}
    assert market_data.daily_frame_gaps() == {"SAN.PA": ["2026-06-10", "2026-06-11"]}


def test_open_session_anchors_on_a_session_the_daily_frame_lacks(monkeypatch):
    """Monday's view, the session in progress: the anchor is the last
    completed session (from the hourly bars), not the bar before the gap."""
    now = pd.Timestamp.now().floor("min")
    today = now.date()
    last = market_data._weekday_before(today)
    older = market_data._weekday_before(last)
    daily = closes_frame({older.isoformat(): 100.0, today.isoformat(): 106.0})
    idx = pd.date_range(end=now, periods=2, freq="min")
    minute = pd.DataFrame(
        {"Open": [105.5, 106.0], "High": [105.5, 106.0], "Low": [105.5, 106.0],
         "Close": [105.5, 106.0], "Volume": [1, 1]},
        index=idx,
    )
    hourly = closes_frame({
        f"{older.isoformat()} 15:00": 100.0, f"{last.isoformat()} 15:00": 103.0,
        f"{today.isoformat()} 00:00": 106.0,
    })
    monkeypatch.setattr(market_data.yf, "download", interval_download(daily, minute, hourly))
    q = market_data.get_quotes(["SAN.PA"])["SAN.PA"]
    assert q["session"] == "regular"
    assert q["price"] == pytest.approx(106.0)
    assert q["prev_close"] == pytest.approx(103.0)
    assert q["close"] == pytest.approx(103.0)  # the last COMPLETED close
    assert market_data.daily_frame_gaps() == {"SAN.PA": [last.isoformat()]}


def test_a_trailing_bar_without_a_close_costs_no_extra_download(monkeypatch):
    """Most evenings on European listings: the day's bar is there without
    its close. The regular minute frame already holds that session."""
    daily = closes_frame({"2026-06-09": 100.0, "2026-06-10": 102.0, "2026-06-11": float("nan")})
    minute = minute_frame([103.5, 104.0], "2026-06-11")
    calls: list[str] = []
    monkeypatch.setattr(
        market_data.yf, "download", interval_download(daily, minute, pd.DataFrame(), calls)
    )
    q = market_data.get_quotes(["SAN.PA"])["SAN.PA"]
    assert q["prev_close"] == pytest.approx(102.0)
    assert q["close"] == pytest.approx(104.0)  # was 102.0: a 0.00% day
    assert "1h" not in calls


def test_an_exchange_holiday_is_asked_about_once(monkeypatch):
    """An old anchor with no session in between is a holiday: the anchors
    stand, and the hourly bars are not downloaded again on the next fetch."""
    daily = closes_frame({"2026-06-05": 100.0, "2026-06-09": 102.0})  # Mon the 8th closed
    minute = minute_frame([101.5, 102.0], "2026-06-09")
    hourly = closes_frame({"2026-06-05 15:00": 100.0, "2026-06-09 15:00": 102.0})
    calls: list[str] = []
    monkeypatch.setattr(
        market_data.yf, "download", interval_download(daily, minute, hourly, calls)
    )
    for _ in range(2):
        q = market_data.get_quotes(["AAPL"], fresh=True)["AAPL"]
        assert q["prev_close"] == pytest.approx(100.0)
    assert calls.count("1h") == 1
    assert market_data.daily_frame_gaps() == {}


def test_a_failed_hourly_download_keeps_the_daily_anchor_and_asks_again(monkeypatch):
    daily = closes_frame({"2026-06-08": 100.0, "2026-06-09": 101.0, "2026-06-11": 105.0})
    minute = minute_frame([104.0, 105.0], "2026-06-11")
    calls: list[str] = []
    monkeypatch.setattr(
        market_data.yf, "download", interval_download(daily, minute, pd.DataFrame(), calls)
    )
    for _ in range(2):
        q = market_data.get_quotes(["SAN.PA"], fresh=True)["SAN.PA"]
        assert q["prev_close"] == pytest.approx(101.0)
    assert calls.count("1h") == 2


def test_a_bar_the_daily_frame_carries_is_never_replaced(monkeypatch):
    """Intraday last prints fill holes only: where Yahoo has the official
    close, a slightly different last hourly print does not override it."""
    daily = closes_frame({"2026-06-08": 100.0, "2026-06-10": 103.0, "2026-06-11": 105.0})
    minute = minute_frame([104.0, 105.0], "2026-06-11")
    hourly = closes_frame({
        "2026-06-08 15:00": 99.9, "2026-06-09 15:00": 101.0, "2026-06-10 15:00": 102.9,
    })
    monkeypatch.setattr(market_data.yf, "download", interval_download(daily, minute, hourly))
    q = market_data.get_quotes(["SAN.PA"])["SAN.PA"]
    assert q["prev_close"] == pytest.approx(103.0)


# ---------- the per-ticker quote cache ----------


def stub_fetch(monkeypatch, price: float = 10.0):
    """Counting _fetch_quotes stub; records the batches it was asked for."""
    calls: list[list[str]] = []

    def fake_fetch(tickers):
        calls.append(list(tickers))
        return {t: {"price": price, "prev_close": price - 1} for t in tickers}

    monkeypatch.setattr(market_data, "_fetch_quotes", fake_fetch)
    return calls


def test_quotes_assemble_subsets_from_per_ticker_entries(monkeypatch):
    """The core fix: a warm superset serves any subset, and a mixed request
    fetches only the genuinely missing tickers — this is what lets the
    15-minute background warmer serve the dashboard, alerts and FX no
    matter how each slices the symbol set."""
    calls = stub_fetch(monkeypatch)

    market_data.get_quotes(["AAA", "BBB", "CCC"])  # cold: one batch
    q = market_data.get_quotes(["AAA", "BBB"])  # subset: fully warm
    assert q["AAA"]["price"] == 10.0
    q = market_data.get_quotes(["BBB", "DDD"])  # only DDD is missing
    assert q["BBB"]["price"] == 10.0 and q["DDD"]["price"] == 10.0
    assert calls == [["AAA", "BBB", "CCC"], ["DDD"]]


def test_fresh_bypasses_the_cache_but_refills_it(monkeypatch):
    calls = stub_fetch(monkeypatch)

    market_data.get_quotes(["AAA"])
    market_data.get_quotes(["AAA"], fresh=True)  # forced live pull
    assert len(calls) == 2
    market_data.get_quotes(["AAA"])  # warm again from the forced fill
    assert len(calls) == 2


def test_failed_quotes_retry_on_the_short_ttl(monkeypatch):
    """A ticker Yahoo couldn't price is cached (no hammering) but retries
    after EMPTY_TTL instead of sitting dead for the whole QUOTE_TTL."""
    calls = []
    answers = [
        {"AAA": {"price": None, "prev_close": None}},
        {"AAA": {"price": 5.0, "prev_close": 4.0}},
    ]

    def fake_fetch(tickers):
        calls.append(list(tickers))
        return answers.pop(0)

    monkeypatch.setattr(market_data, "_fetch_quotes", fake_fetch)

    assert market_data.get_quotes(["AAA"])["AAA"]["price"] is None
    assert market_data.get_quotes(["AAA"])["AAA"]["price"] is None  # cached failure
    assert len(calls) == 1
    # Age the failed entry past EMPTY_TTL (still far under QUOTE_TTL).
    with market_data._cache_lock:
        ts, v = market_data._cache["quote:AAA"]
        market_data._cache["quote:AAA"] = (ts - market_data.EMPTY_TTL - 1, v)
    assert market_data.get_quotes(["AAA"])["AAA"]["price"] == 5.0
    assert len(calls) == 2


def test_cache_write_sweeps_stale_and_caps_size():
    """The cache lives for the process lifetime on an always-on host —
    writes sweep dead entries first, then cap to the newest MAX."""
    now = time.time()
    for i in range(100):
        market_data._store(f"stale:{i}", i, now - market_data.STALE_SWEEP_AGE - 10)
    for i in range(market_data.MAX_CACHE_ENTRIES + 50):
        market_data._store(f"fresh:{i}", i)
    with market_data._cache_lock:
        assert len(market_data._cache) <= market_data.MAX_CACHE_ENTRIES
        assert not any(k.startswith("stale:") for k in market_data._cache)
        # the newest entries survived the cap
        assert f"fresh:{market_data.MAX_CACHE_ENTRIES + 49}" in market_data._cache


def test_cached_single_flight_dedupes_concurrent_misses():
    """Two threads missing the same key run the loader once — the second
    waits on the flight lock and reads the first one's result."""
    calls = []
    release = threading.Event()

    def slow_loader():
        calls.append(1)
        release.wait(1)
        return "value"

    results: list[str] = []

    def run():
        results.append(market_data._cached("k", 60, slow_loader))

    t1 = threading.Thread(target=run)
    t2 = threading.Thread(target=run)
    t1.start()
    t2.start()
    time.sleep(0.05)  # let both reach the miss path
    release.set()
    t1.join(2)
    t2.join(2)
    assert calls == [1]
    assert results == ["value", "value"]


def test_concurrent_quote_misses_fetch_once(monkeypatch):
    """The quote fetch lock's re-check: the waiter finds the first fetch's
    per-ticker entries and never hits Yahoo itself."""
    calls = []
    release = threading.Event()

    def fake_fetch(tickers):
        calls.append(list(tickers))
        release.wait(1)
        return {t: {"price": 1.0, "prev_close": 1.0} for t in tickers}

    monkeypatch.setattr(market_data, "_fetch_quotes", fake_fetch)
    results: list[dict] = []

    def run():
        results.append(market_data.get_quotes(["AAA"]))

    t1 = threading.Thread(target=run)
    t2 = threading.Thread(target=run)
    t1.start()
    t2.start()
    time.sleep(0.05)
    release.set()
    t1.join(2)
    t2.join(2)
    assert calls == [["AAA"]]
    assert all(r["AAA"]["price"] == 1.0 for r in results)


def test_refresh_endpoint_forces_everything_tracked(db_session, monkeypatch):
    """The dashboard's ↻ button: one live pull across holdings + benchmark
    (+ FX pairs when the base differs), bypassing the cache."""
    from datetime import date

    from app.routers.portfolio import refresh_quotes

    db_session.add(
        Transaction(
            ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 10), quantity=1, price=100
        )
    )
    db_session.add(Setting(key="benchmark", value="SPY"))
    db_session.commit()

    seen: dict = {}

    def fake_quotes(tickers, fresh=False):
        seen["tickers"] = list(tickers)
        seen["fresh"] = fresh
        return {}

    monkeypatch.setattr(market_data, "get_quotes", fake_quotes)
    out = refresh_quotes(db_session)
    assert seen["fresh"] is True
    assert "AAPL" in seen["tickers"] and "SPY" in seen["tickers"]
    assert out.refreshed == len(seen["tickers"])


def test_download_reaps_yfinance_worker_threads(monkeypatch):
    """yf.download's per-ticker workers are multitasking @task threads that
    the library parks forever in config["TASKS"] without joining them; each
    retained thread keeps an 8 MB stack mapped (the 2026-09-02 prod leak:
    ~170 stacks per warm cycle). Every download must leave that list empty."""
    import multitasking

    def _download(tickers="", **kwargs):
        @multitasking.task
        def worker():
            time.sleep(0.01)

        worker()
        worker()
        time.sleep(0.2)  # let both finish, as yfinance's poll loop does
        return pd.DataFrame(ohlc([1.0, 2.0]), index=IDX)

    monkeypatch.setattr(market_data.yf, "download", _download)
    monkeypatch.setitem(multitasking.config, "TASKS", [])
    market_data._download_frame(["AAA"], period="5d", interval="1d")
    assert multitasking.config["TASKS"] == []
    market_data.fetch_daily_bars(["AAA"], "2026-06-01")
    assert multitasking.config["TASKS"] == []


def test_daily_bars_ask_yahoo_for_an_exclusive_end_today(monkeypatch):
    """Yahoo's daily frame carries today's bar while the session is open;
    the store once persisted those opening-minute prints as closes."""
    from datetime import date

    seen = {}

    def _download(tickers="", **kwargs):
        seen.update(kwargs)
        return pd.DataFrame()

    monkeypatch.setattr(market_data.yf, "download", _download)
    market_data.fetch_daily_bars(["AAA"], "2026-06-01")
    assert seen["end"] == date.today().isoformat()


def test_daily_map_carries_completed_bars_without_nans():
    """_fetch_quotes anchors each quote on Yahoo's daily bars and hands them
    on as {ISO date: close} — the price store's cross-check reads them."""
    import pandas as pd

    idx = pd.DatetimeIndex(["2026-09-08", "2026-09-09", "2026-09-10"])
    series = pd.Series([71.4, float("nan"), 71.95], index=idx)
    assert market_data._daily_map(series) == {"2026-09-08": 71.4, "2026-09-10": 71.95}
    assert market_data._daily_map(None) is None


def test_forget_close_series_evicts_only_frames_with_the_ticker(monkeypatch):
    """A split purges a ticker's stored history; the cached close frames
    that include it must go too — readers reach the store only through
    this cache, so a warm frame would keep the old basis for HISTORY_TTL
    and nothing would refetch. Frames without the ticker stay warm."""
    from app.services import price_store

    loads: list[list[str]] = []

    def fake_closes(tickers, start):
        loads.append(list(tickers))
        return pd.DataFrame({t: [1.0, 2.0] for t in tickers}, index=IDX)

    monkeypatch.setattr(price_store, "get_closes", fake_closes)
    for tickers in (["DIS", "MSFT"], ["MSFT"], ["DIS"], ["A"]):
        market_data.get_close_series(tickers, "2026-06-01")
    assert len(loads) == 4

    market_data.forget_close_series("dis")
    market_data.get_close_series(["MSFT"], "2026-06-01")  # untouched: still cached
    market_data.get_close_series(["A"], "2026-06-01")  # "A" is not "DIS"
    assert len(loads) == 4
    market_data.get_close_series(["DIS", "MSFT"], "2026-06-01")
    market_data.get_close_series(["DIS"], "2026-06-01")
    assert len(loads) == 6

