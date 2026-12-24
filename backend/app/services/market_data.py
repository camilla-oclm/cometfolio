"""Thin wrapper around yfinance with an in-process TTL cache.

All Yahoo Finance calls go through this module so the rest of the app
stays testable (tests monkeypatch these functions) and we never hammer
the data source. Quotes are cached PER TICKER: any subset request (the
dashboard's holdings, an alert's ticker, one FX pair) assembles from warm
entries and batch-fetches only what's missing, so the 15-minute background
refresh actually serves every reader. QUOTE_TTL exceeds that cadence — the
feed itself is ~15 min delayed, so a shorter TTL bought no real freshness,
only a multi-second Yahoo round trip on almost every dashboard open. A
live pull on demand goes through get_quotes(fresh=True) (the maintenance
warmer and the dashboard's ↻ button).
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

import multitasking
import pandas as pd
import yfinance as yf

log = logging.getLogger(__name__)

# yfinance narrates every miss at ERROR level ("possibly delisted", "Invalid
# Crumb", "1 Failed download") — ~1,700 journal lines a fortnight on prod for
# fetches this module already handles and reports on its own terms. Keep the
# journal for real errors.
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

_cache: dict[str, tuple[float, Any]] = {}
_cache_lock = threading.Lock()
# Per-key single-flight locks: concurrent misses on one key wait for the
# first loader instead of hammering Yahoo twice (the dashboard fires several
# quote-needing requests at once).
_inflight: dict[str, threading.Lock] = {}
# One fetch at a time for quote batches — the waiter re-checks the cache
# under the lock, so overlapping subsets collapse into a single Yahoo hit.
_quote_fetch_lock = threading.Lock()

QUOTE_TTL = 16 * 60     # > the 15-min background refresh, so entries never
                        # expire between ticks; the feed is ~15min delayed anyway
HISTORY_TTL = 15 * 60
INFO_TTL = 15 * 60
EMPTY_TTL = 60          # retry empty/failed fetches sooner
# The cache lives for the process lifetime on an always-on host — cap it so
# accumulating key shapes (ticker combos, start dates) can't grow unbounded.
MAX_CACHE_ENTRIES = 512
STALE_SWEEP_AGE = 60 * 60  # entries this old are dead under every TTL
PAST_CLOSE_REACH_DAYS = 10  # how far back a day without a session looks

# Yahoo suffix -> the exchange's time zone. A batch of minute bars comes back
# in the zone most of its tickers share, so a date read from it as delivered
# is another market's: a US after-hours print beside European names falls on
# the next day. Everything without a suffix here trades in New York.
DEFAULT_ZONE = "America/New_York"
EXCHANGE_ZONES = {
    ".DE": "Europe/Berlin", ".F": "Europe/Berlin", ".BE": "Europe/Berlin",
    ".DU": "Europe/Berlin", ".HM": "Europe/Berlin", ".MU": "Europe/Berlin",
    ".SG": "Europe/Berlin", ".PA": "Europe/Paris", ".MI": "Europe/Rome",
    ".AS": "Europe/Amsterdam", ".BR": "Europe/Brussels", ".MC": "Europe/Madrid",
    ".LS": "Europe/Lisbon", ".VI": "Europe/Vienna", ".HE": "Europe/Helsinki",
    ".IR": "Europe/Dublin", ".L": "Europe/London", ".IL": "Europe/London",
    ".SW": "Europe/Zurich", ".ST": "Europe/Stockholm", ".OL": "Europe/Oslo",
    ".CO": "Europe/Copenhagen", ".IC": "Atlantic/Reykjavik", ".WA": "Europe/Warsaw",
    ".PR": "Europe/Prague", ".BD": "Europe/Budapest", ".AT": "Europe/Athens",
    ".IS": "Europe/Istanbul", ".TA": "Asia/Jerusalem", ".JO": "Africa/Johannesburg",
    ".T": "Asia/Tokyo", ".HK": "Asia/Hong_Kong", ".SS": "Asia/Shanghai",
    ".SZ": "Asia/Shanghai", ".TW": "Asia/Taipei", ".TWO": "Asia/Taipei",
    ".KS": "Asia/Seoul", ".KQ": "Asia/Seoul", ".SI": "Asia/Singapore",
    ".NS": "Asia/Kolkata", ".BO": "Asia/Kolkata", ".JK": "Asia/Jakarta",
    ".KL": "Asia/Kuala_Lumpur", ".BK": "Asia/Bangkok", ".AX": "Australia/Sydney",
    ".NZ": "Pacific/Auckland", ".TO": "America/Toronto", ".V": "America/Toronto",
    ".NE": "America/Toronto", ".CN": "America/Toronto", ".SA": "America/Sao_Paulo",
    ".MX": "America/Mexico_City", ".BA": "America/Argentina/Buenos_Aires",
    ".SN": "America/Santiago",
}


def is_crypto_pair(ticker: str) -> bool:
    """A Yahoo crypto pair ends in a dash + a 3-4 letter quote currency
    (BTC-USD, SOL-USDT); a share class ends in a dash + 1-2 letters (BRK-B,
    BF-B) and is not one. Crypto trades seven days a week, on UTC days."""
    head, _, tail = ticker.rpartition("-")
    return bool(head) and 3 <= len(tail) <= 4 and tail.isalpha()


def exchange_zone(ticker: str) -> str:
    """The time zone a ticker's trading days are counted in."""
    ticker = ticker.upper()
    if is_crypto_pair(ticker):
        return "UTC"
    if ticker.endswith("=X"):  # currency pairs: Yahoo's day is London's
        return "Europe/London"
    head, dot, suffix = ticker.rpartition(".")
    return EXCHANGE_ZONES.get(dot + suffix, DEFAULT_ZONE) if head else DEFAULT_ZONE


# Wall-clock time of the last real fetch per data kind (None = never).
# Loaders run only on cache misses, so this tracks actual Yahoo hits.
last_fetch: dict[str, float | None] = {"quotes": None, "history": None, "info": None}


def _extract_closes(data: pd.DataFrame, ticker: str) -> pd.Series:
    """Close series for one ticker from a yf.download frame.

    Different yfinance versions/settings produce flat columns, (ticker, field)
    or (field, ticker) MultiIndex layouts — especially for single-ticker
    downloads. Accept all of them.
    """
    cols = data.columns
    if isinstance(cols, pd.MultiIndex):
        if ticker in cols.get_level_values(0):
            sub = data[ticker]["Close"]
        elif "Close" in cols.get_level_values(0):
            close = data["Close"]
            if isinstance(close, pd.DataFrame):
                sub = close[ticker] if ticker in close.columns else close.iloc[:, 0]
            else:
                sub = close
        else:
            raise KeyError(ticker)
    else:
        sub = data["Close"]
    if isinstance(sub, pd.DataFrame):
        sub = sub.iloc[:, 0]
    return sub.dropna()


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    try:
        return len(value) == 0
    except TypeError:
        return False


def _store(key: str, value: Any, now: float | None = None) -> None:
    """Cache write with the size guard: sweep dead entries first, then drop
    the oldest if the cap is still exceeded. Caller must NOT hold the lock."""
    with _cache_lock:
        _cache[key] = (now if now is not None else time.time(), value)
        if len(_cache) > MAX_CACHE_ENTRIES:
            cutoff = time.time() - STALE_SWEEP_AGE
            for k in [k for k, (ts, _) in _cache.items() if ts < cutoff]:
                del _cache[k]
            if len(_cache) > MAX_CACHE_ENTRIES:
                for k in sorted(_cache, key=lambda k: _cache[k][0])[
                    : len(_cache) - MAX_CACHE_ENTRIES
                ]:
                    del _cache[k]


def _read(key: str, ttl: int) -> tuple[Any] | None:
    """The cached value as a 1-tuple when still fresh, else None — wrapped so
    a cached falsy value (empty frame, None quote) is distinguishable."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit:
            effective_ttl = EMPTY_TTL if _is_empty(hit[1]) else ttl
            if now - hit[0] < effective_ttl:
                return (hit[1],)
    return None


def _cached(key: str, ttl: int, loader: Callable[[], Any]) -> Any:
    hit = _read(key, ttl)
    if hit:
        return hit[0]
    with _cache_lock:
        flight = _inflight.setdefault(key, threading.Lock())
    with flight:
        hit = _read(key, ttl)  # the racer that beat us here filled it
        if hit:
            return hit[0]
        try:
            value = loader()
            _store(key, value)
        finally:
            with _cache_lock:
                _inflight.pop(key, None)
    return value


def get_history(ticker: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
    """OHLCV history with columns Open/High/Low/Close/Volume, DatetimeIndex."""
    def load() -> pd.DataFrame:
        try:
            df = yf.Ticker(ticker).history(period=period, interval=interval, auto_adjust=True)
        except Exception as exc:
            log.warning("history fetch failed for %s: %s", ticker, exc)
            return pd.DataFrame()
        if df.empty:
            return df
        last_fetch["history"] = time.time()
        df.index = pd.to_datetime(df.index).tz_localize(None)
        # Yahoo sometimes prints a session's Volume before backfilling its
        # OHLC (seen on European exchanges) — a trailing NaN-Close row would
        # otherwise silently poison any "last price" read (SMA/RSI already
        # tolerate it via rolling-NaN + dropna, but a raw .iloc[-1] doesn't).
        return df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])

    return _cached(f"hist:{ticker}:{period}:{interval}", HISTORY_TTL, load)


def get_past_close(ticker: str, day: date) -> dict[str, Any] | None:
    """What the share closed at on ``day`` or on the last session before it
    (a weekend, a holiday), for a form about a past trade. Returns ``{"date",
    "close", "splits": [(day, ratio)]}``, or None when Yahoo has no close in
    the ten days up to ``day``.

    The close is in the ticker's quote unit and without Yahoo's dividend
    adjustment, but Yahoo always divides it by the splits that came later:
    ``splits`` are the ones in the same answer (a few days before ``day`` up
    to now), for corporate_actions.price_on_book_count to undo. The bar of
    the exchange's own today is the session in progress, never a close."""
    ticker = ticker.upper()

    def load() -> dict[str, Any] | None:
        try:
            df = yf.Ticker(ticker).history(
                start=(day - timedelta(days=PAST_CLOSE_REACH_DAYS)).isoformat(),
                interval="1d", auto_adjust=False, actions=True,
            )
        except Exception as exc:
            log.warning("past close fetch failed for %s: %s", ticker, exc)
            return None
        if df is None or df.empty or "Close" not in df.columns:
            return None
        last_fetch["history"] = time.time()
        today = datetime.now(ZoneInfo(exchange_zone(ticker))).date()
        closes = [
            (pd.Timestamp(ts).date(), float(c)) for ts, c in df["Close"].dropna().items()
        ]
        closes = [(d, c) for d, c in closes if d <= day and d < today and c > 0]
        if not closes:
            return None
        splits = df["Stock Splits"] if "Stock Splits" in df.columns else pd.Series(dtype=float)
        return {
            "date": closes[-1][0],
            "close": closes[-1][1],
            "splits": [
                (pd.Timestamp(ts).date(), float(r)) for ts, r in splits.items()
                if r and r > 0
            ],
        }

    return _cached(f"pastclose:{ticker}:{day.isoformat()}", HISTORY_TTL, load)


_reap_lock = threading.Lock()


def _reap_download_threads() -> None:
    """Release the worker threads yf.download leaves behind.

    yfinance runs the per-ticker workers of a threaded download through
    `multitasking`, which appends every Thread to a module-level list it
    never prunes and never joins. A retained, un-joined Thread keeps its
    exited pthread un-detached, so glibc keeps the 8 MB stack mapped
    (~40 KB resident each): ~170 stacks per 15-minute warm cycle on the
    Pi, 5.5 GB resident and 1 TB virtual after eight days of uptime
    (found 2026-09-02). Join the finished workers and drop them from the
    list so the stacks are freed; live ones stay for the next sweep.
    """
    tasks = multitasking.config.get("TASKS")
    if not tasks:
        return
    with _reap_lock:
        for task in list(tasks):
            if task.is_alive():
                continue
            try:
                task.join(0)
            except Exception:  # pragma: no cover - never started, already joined
                pass
            try:
                tasks.remove(task)
            except ValueError:  # pragma: no cover - a concurrent reaper got it
                pass


def _download_frame(tickers: list[str], **kwargs) -> pd.DataFrame | None:
    """Batched yf.download that never raises; None on failure or no data."""
    try:
        data = yf.download(
            tickers=" ".join(tickers),
            auto_adjust=True,
            progress=False,
            group_by="ticker",
            threads=True,
            **kwargs,
        )
    except Exception as exc:
        log.warning("download failed for %s (%s): %s", tickers, kwargs, exc)
        return None
    finally:
        _reap_download_threads()
    if data is None or data.empty:
        return None
    return data


def _try_closes(data: pd.DataFrame | None, ticker: str) -> pd.Series | None:
    if data is None:
        return None
    try:
        closes = _extract_closes(data, ticker)
    except (KeyError, IndexError):
        return None
    return closes if not closes.empty else None


def _try_intraday(data: pd.DataFrame | None, ticker: str) -> pd.Series | None:
    """`_try_closes` of an intraday frame, in the ticker's own exchange's
    zone, so that `.date()` of a bar is that exchange's day. Daily frames
    carry plain dates and must not go through here."""
    closes = _try_closes(data, ticker)
    if closes is None or closes.index.tz is None:
        return closes
    return closes.tz_convert(exchange_zone(ticker))


# Session inference thresholds. The prepost and regular frames are fetched
# seconds apart, so during a live regular session they may legitimately
# differ by one in-progress bar — EXT_MIN_GAP absorbs that skew before a
# print counts as extended-hours. A last bar older than REGULAR_MAX_AGE
# means no live session (bars land every minute while trading; a thin name
# gapping past it reads "closed" for a stretch — cosmetic, self-heals on
# the next print).
EXT_MIN_GAP_SECONDS = 300
REGULAR_MAX_AGE_SECONDS = 30 * 60


def _session_and_close(
    m: pd.Series | None, r: pd.Series | None, d: pd.Series | None,
    now: pd.Timestamp | None = None,
) -> tuple[str | None, float | None, str | None]:
    """(session of the latest print, last completed official close, the
    print's raw session label).

    session: "pre" | "regular" | "post" | "closed" | None (underivable).
    Derived without exchange calendars: extended-hours prints are the bars
    the prepost frame carries beyond the regular frame — opening a newer
    date means pre-market, extending the same date means after-hours.
    Every label additionally requires the print to be FRESH: an overnight
    or weekend fetch still ends with the last session's final post print,
    and labeling that hours-old bar "post" once told resting market orders
    the open had happened all weekend long. Stale prints read "closed",
    whatever frame they came from. The third value is that label BEFORE
    the freshness rule ("pre" | "regular" | "post" | None) — what kind of
    print the price is, which the rows show even on a weekend (Friday's
    after-hours print stays labeled) while the order logic keeps reading
    "closed". The close is the daily frame's last bar, except mid-session
    when that bar is today-in-progress and the real close is the one
    before it. `now` is injectable for tests only.
    """
    if m is None:
        # Daily-only fallback: the price already IS a close; no session.
        return None, None, None
    session = raw = None
    if r is not None:
        gap = (m.index[-1] - r.index[-1]).total_seconds()
        age = ((now or pd.Timestamp.now(tz=m.index.tz)) - m.index[-1]).total_seconds()
        if gap > EXT_MIN_GAP_SECONDS:
            raw = "pre" if m.index[-1].date() > r.index[-1].date() else "post"
        else:
            raw = "regular"
        session = "closed" if age >= REGULAR_MAX_AGE_SECONDS else raw
    close = None
    if d is not None:
        if session == "regular" and d.index[-1].date() == m.index[-1].date():
            close = float(d.iloc[-2]) if len(d) > 1 else None
        else:
            close = float(d.iloc[-1])
    return session, close, raw


# Completed sessions read from hourly bars for a ticker whose daily anchor
# looked old: {ticker: (the print date they were read for, {date: close},
# monotonic time of the answer)}. A completed session never changes, so one
# hourly download per ticker and print date is enough. An empty dict is an
# answer too — an exchange holiday, nothing was missing — but also what a
# ticker dropped from one batch looks like, so an empty answer is asked
# again after LATE_SESSIONS_RETRY_SECONDS. Touched only under
# _quote_fetch_lock.
LATE_SESSIONS_RETRY_SECONDS = 60 * 60
_intraday_sessions: dict[str, tuple[date, dict[date, float], float]] = {}
# {ticker: [ISO dates]} of the sessions the latest quote of each ticker took
# from intraday bars because Yahoo's daily frame lacked them (/api/status).
_daily_gaps: dict[str, list[str]] = {}


def _weekday_before(day: date) -> date:
    """The last weekday strictly before `day`: the newest session a daily
    frame should hold once the latest print is dated `day`."""
    d = day - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _anchor_is_old(d: pd.Series | None, day: date) -> bool:
    """True when the newest daily bar before `day` is older than the
    previous weekday — an exchange holiday, or a session Yahoo's daily
    frame is missing. Only intraday bars can tell the two apart."""
    if d is None:
        return False
    before = [ts.date() for ts in d.index if ts.date() < day]
    return bool(before) and before[-1] < _weekday_before(day)


def _with_sessions(d: pd.Series, sessions: dict[date, float]) -> pd.Series:
    """`d` plus the sessions it lacks. A bar the daily frame does carry is
    never replaced: Yahoo's official close beats an intraday last print."""
    have = {ts.date() for ts in d.index}
    extra = {
        pd.Timestamp(day, tz=d.index.tz): close
        for day, close in sessions.items()
        if day not in have
    }
    if not extra:
        return d
    return pd.concat([d, pd.Series(extra, dtype=float)]).sort_index()


def _own_session(
    m: pd.Series, r: pd.Series | None, session: str | None
) -> dict[date, float]:
    """The regular frame's session as {date: last regular print} once it is
    COMPLETE — dated before the latest print (pre-market of a new day), or
    the print's own day with the session over. Free: both frames are
    already in hand."""
    if r is None:
        return {}
    ran, day = r.index[-1].date(), m.index[-1].date()
    if ran < day or (ran == day and session in ("closed", "post")):
        return {ran: float(r.iloc[-1])}
    return {}


def _late_sessions(views: dict[str, tuple[pd.Series, date]]) -> dict[str, dict[date, float]]:
    """Completed sessions before each ticker's print date, read from hourly
    bars, for the tickers whose daily anchor looks old. `views` maps a
    ticker to (its daily closes, its print date). One batched download for
    the tickers not answered yet for that print date."""
    old = [t for t, (d, day) in views.items() if _anchor_is_old(d, day)]
    now = time.monotonic()

    def answered(t: str) -> bool:
        day, sessions, at = _intraday_sessions.get(t, (None, {}, 0.0))
        if day != views[t][1]:
            return False
        return bool(sessions) or now - at < LATE_SESSIONS_RETRY_SECONDS

    ask = [t for t in old if not answered(t)]
    if ask:
        hourly = _download_frame(ask, period="5d", interval="1h")
        if hourly is not None:  # a failed download is asked again next fetch
            for t in ask:
                day = views[t][1]
                closes = _try_intraday(hourly, t)
                sessions = {} if closes is None else {
                    ts.date(): float(v) for ts, v in closes.items()
                }
                _intraday_sessions[t] = (
                    day, {k: v for k, v in sessions.items() if k < day}, now
                )
    return {
        t: _intraday_sessions[t][1]
        for t in old
        if t in _intraday_sessions and _intraday_sessions[t][0] == views[t][1]
    }


def daily_frame_gaps() -> dict[str, list[str]]:
    """{ticker: [ISO dates]}: the sessions each ticker's latest quote read
    from intraday bars because Yahoo's daily frame lacked them."""
    with _cache_lock:
        return {t: list(days) for t, days in sorted(_daily_gaps.items())}


def _fetch_quotes(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """The raw three-batch Yahoo fetch (no caching): freshest print, the
    day-change anchor, the last completed close, and the market session.

    Price comes from 1-minute bars with pre/after-market included (LIVE in
    practice — measured ~0 delay). Daily bars anchor prev_close: when the
    latest minute bar falls on the last daily bar's date, that session is
    in progress or just ended and the anchor is the bar before it; on a
    newer date (pre-market of a new day) the last daily bar itself is the
    anchor. So "today's change" is intraday vs the last completed close in
    every market state. A second, regular-hours-only minute frame tells
    the extended prints apart (_session_and_close): `session` labels the
    latest print and `close` is the last completed official close — during
    after-hours those differ from prev_close's anchoring on purpose
    (day change stays vs yesterday; the after-hours move is price vs
    close). Falls back to daily bars alone when minute data is missing
    (close/session None then). A completed session the daily frame lacks
    is read from intraday bars, so neither anchor skips it.
    """
    daily = _download_frame(tickers, period="5d", interval="1d")
    minute = _download_frame(tickers, period="1d", interval="1m", prepost=True)
    regular = _download_frame(tickers, period="1d", interval="1m")
    if daily is None and minute is None:
        return {
            t: {"price": None, "prev_close": None, "close": None, "session": None}
            for t in tickers
        }
    last_fetch["quotes"] = time.time()
    # The anchors below read the daily frame, and Yahoo's daily frame can
    # lack a COMPLETED session: a trailing bar without a close on European
    # listings most evenings, whole sessions for days (2026-09-17/18: the
    # rows read 0.00% all weekend, then a three-session move as "today").
    # Such sessions are read from intraday bars instead — the regular frame
    # for the print's own day, one hourly download for older ones. `daily`
    # in the quote stays Yahoo's own bars: the price store verifies against
    # it and must never be told about a bar the vendor's history lacks.
    parts: dict[str, tuple] = {}
    views: dict[str, tuple[pd.Series, date]] = {}
    for t in tickers:
        d = _try_closes(daily, t)
        m = _try_intraday(minute, t)
        r = _try_intraday(regular, t)
        now = pd.Timestamp.now(tz=m.index.tz) if m is not None else None
        session = _session_and_close(m, r, None, now)[0]
        parts[t] = (d, m, r, now)
        if d is not None and m is not None:
            views[t] = (_with_sessions(d, _own_session(m, r, session)), m.index[-1].date())
    late = _late_sessions(views)
    gaps: dict[str, list[str]] = {}
    out: dict[str, dict[str, Any]] = {}
    for t in tickers:
        raw_daily, m, r, now = parts[t]
        d = raw_daily
        if t in views:
            d = _with_sessions(views[t][0], late.get(t, {}))
            have = {ts.date() for ts in raw_daily.index}
            missing = sorted(ts.date().isoformat() for ts in d.index if ts.date() not in have)
            if missing:
                gaps[t] = missing
        price = prev = None
        if m is not None:
            price = float(m.iloc[-1])
            if d is not None:
                if d.index[-1].date() == m.index[-1].date():
                    prev = float(d.iloc[-2]) if len(d) > 1 else None
                else:
                    prev = float(d.iloc[-1])
        elif d is not None:
            price = float(d.iloc[-1])
            # No prior bar -> no prev_close (None), not a fabricated prev ==
            # price that would display a fake 0.00% day change.
            prev = float(d.iloc[-2]) if len(d) > 1 else None
        session, close, print_session = _session_and_close(m, r, d, now)
        out[t] = {
            "price": price,
            "prev_close": prev,
            "close": close,
            "session": session,
            # The print's kind regardless of freshness (quotes.extended_state
            # turns it into the rows' "extended" badge); `session` alone
            # drives anything that acts on the market being open.
            "print_session": print_session,
            # Exchange-local date of the latest print: lets order logic
            # compare "which session is this" against an order's placed_at
            # without guessing the exchange calendar from server time.
            "session_date": m.index[-1].date().isoformat() if m is not None else None,
            # The daily bars this quote was anchored on, ISO date -> close:
            # Yahoo's CURRENT view of the last sessions. The price store
            # cross-checks its rows against them every refresh, which is how
            # a history left on a stale adjustment basis (a split Yahoo
            # applied inconsistently) gets rewritten instead
            # of feeding charts and digests a phantom move until the next
            # delta fetch happens to disagree.
            "daily": _daily_map(raw_daily),
        }
    _note_daily_gaps(tickers, gaps)
    return out


def _note_daily_gaps(tickers: list[str], gaps: dict[str, list[str]]) -> None:
    """Remember which of the just-quoted tickers leaned on intraday bars,
    and say so once per change (a warning reaches the journal)."""
    with _cache_lock:
        changed = {t: days for t, days in gaps.items() if _daily_gaps.get(t) != days}
        for t in tickers:
            if t in gaps:
                _daily_gaps[t] = gaps[t]
            else:
                _daily_gaps.pop(t, None)
    if changed:
        log.warning(
            "quotes: Yahoo's daily frame lacks completed sessions — anchored "
            "on their intraday close instead: %s", changed,
        )


def _daily_map(closes: pd.Series | None) -> dict[str, float] | None:
    """{ISO date: close} for a per-ticker daily close series (NaN dropped);
    None when the daily frame was missing so consumers can tell "no data"
    from "no bars"."""
    if closes is None:
        return None
    out: dict[str, float] = {}
    for ts, value in closes.dropna().items():
        out[pd.Timestamp(ts).date().isoformat()] = float(value)
    return out


def _warm_quote(ticker: str, now: float) -> dict[str, float | None] | None:
    """A still-fresh per-ticker entry, or None. Caller holds _cache_lock.
    Failed quotes (price None) retry on the short EMPTY_TTL."""
    hit = _cache.get(f"quote:{ticker}")
    if not hit:
        return None
    ttl = EMPTY_TTL if hit[1].get("price") is None else QUOTE_TTL
    return hit[1] if now - hit[0] < ttl else None


def get_quotes(
    tickers: list[str], fresh: bool = False
) -> dict[str, dict[str, float | None]]:
    """Price + prev_close per ticker, cached PER TICKER.

    Any subset assembles from warm entries and batch-fetches only the
    missing tickers — so the 15-minute background warmer serves every
    reader (summary, alerts, FX pairs, watchlist) regardless of how each
    slices the symbol set. fresh=True skips the cache read (but still
    refills it): the maintenance warmer uses it so entries never expire
    between ticks, and the dashboard's ↻ button uses it for a live pull.
    A ticker the fetch got no price for keeps the quote it had, with that
    quote's own time, until its normal lifetime is over: one failed refresh
    must not turn a holding unpriced.
    """
    tickers = sorted({t.upper() for t in tickers if t})
    if not tickers:
        return {}
    out: dict[str, dict[str, float | None]] = {}

    def take_warm(pending: list[str]) -> None:
        now = time.time()
        with _cache_lock:
            for t in list(pending):
                v = _warm_quote(t, now)
                if v is not None:
                    out[t] = v
                    pending.remove(t)

    missing = list(tickers)
    if not fresh:
        take_warm(missing)
    if missing:
        with _quote_fetch_lock:
            if not fresh:
                take_warm(missing)  # a concurrent fetch may have covered us
            if missing:
                fetched = _fetch_quotes(missing)
                now = time.time()
                for t, quote in fetched.items():
                    if quote.get("price") is None:
                        with _cache_lock:
                            old = _warm_quote(t, now)
                        if old is not None and old.get("price") is not None:
                            out[t] = old
                            continue
                    _store(f"quote:{t}", quote, now)
                    out[t] = quote
    return {
        t: out.get(t, {"price": None, "prev_close": None, "close": None, "session": None})
        for t in tickers
    }


def get_info(ticker: str) -> dict[str, Any]:
    """Company info/fundamentals dict from yfinance (best-effort, may be sparse)."""
    def load() -> dict[str, Any]:
        try:
            info = yf.Ticker(ticker).info or {}
            if info:
                last_fetch["info"] = time.time()
        except Exception as exc:  # yfinance raises various errors on bad tickers
            log.warning("info fetch failed for %s: %s", ticker, exc)
            info = {}
        return info

    return _cached(f"info:{ticker}", INFO_TTL, load)


def get_news(ticker: str, limit: int = 8) -> list[dict[str, Any]]:
    def load() -> list[dict[str, Any]]:
        try:
            raw = yf.Ticker(ticker).news or []
        except Exception as exc:
            log.warning("news fetch failed for %s: %s", ticker, exc)
            return []
        items = []
        for n in raw[:limit]:
            content = n.get("content", n)  # yfinance >=0.2.50 nests under "content"
            items.append(
                {
                    "title": content.get("title"),
                    "publisher": (content.get("provider") or {}).get("displayName")
                    if isinstance(content.get("provider"), dict)
                    else content.get("publisher"),
                    "link": (content.get("canonicalUrl") or {}).get("url")
                    if isinstance(content.get("canonicalUrl"), dict)
                    else content.get("link"),
                    "published": content.get("pubDate") or content.get("providerPublishTime"),
                }
            )
        return [i for i in items if i["title"]]

    return _cached(f"news:{ticker}", INFO_TTL, load)


def get_close_series(tickers: list[str], start: str) -> pd.DataFrame:
    """Daily close prices since `start`, one column per ticker.

    Served from the local price store (backed by delta fetches from Yahoo),
    with a short in-memory cache on top to absorb request bursts.
    """
    tickers = sorted({t.upper() for t in tickers if t})
    if not tickers:
        return pd.DataFrame()

    def load() -> pd.DataFrame:
        from app.services import price_store  # late import: store uses fetch below

        return price_store.get_closes(tickers, start)

    return _cached(f"closes:{','.join(tickers)}:{start}", HISTORY_TTL, load)


def forget_close_series(ticker: str) -> None:
    """Drop every cached close frame that includes ``ticker``. Its rows in
    the store were just purged (a split): served from memory, a frame would
    keep the old basis for HISTORY_TTL, and since the loader above is what
    refills the store, nothing would refetch the history in the meantime."""
    ticker = ticker.upper()

    def includes(key: str) -> bool:
        if not key.startswith("closes:"):
            return False
        # key = closes:<tickers csv>:<start> — neither part carries a colon.
        return ticker in key[len("closes:"):].rsplit(":", 1)[0].split(",")

    with _cache_lock:
        for key in [k for k in _cache if includes(k)]:
            del _cache[key]


def _field_frame(data: pd.DataFrame, field: str, tickers: list[str]) -> pd.DataFrame:
    """One yf.download field as a per-ticker frame (empty when absent)."""
    try:
        part = data[field] if isinstance(data.columns, pd.MultiIndex) else data[[field]]
    except KeyError:
        return pd.DataFrame()
    if not isinstance(part, pd.DataFrame):
        part = part.to_frame(name=tickers[0])
    if list(part.columns) == [field]:
        part.columns = [tickers[0]]
    part.index = pd.to_datetime(part.index).tz_localize(None)
    return part


def fetch_daily_bars(
    tickers: list[str], start: str
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Raw network fetch of daily (closes, lows, highs) frames — no caching,
    no store; the price store is the only caller. All three share the fetch's
    index; lows/highs come back empty when Yahoo's shape omits them (the
    store then keeps whatever low/high it already has)."""
    tickers = sorted({t.upper() for t in tickers if t})
    if not tickers:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    try:
        data = yf.download(
            tickers=" ".join(tickers),
            start=start,
            # Exclusive end: Yahoo's daily frame carries TODAY's bar while the
            # session is still open, and the store once persisted those
            # opening-minute prints as closes (2026-09-02). The store trails
            # by one session; live prices come from the quote cache.
            end=date.today().isoformat(),
            interval="1d",
            auto_adjust=True,
            progress=False,
            group_by="column",
            threads=True,
        )
    except Exception as exc:
        log.warning("close-series fetch failed for %s: %s", tickers, exc)
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    finally:
        _reap_download_threads()
    if data is None or data.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    last_fetch["history"] = time.time()
    return (
        _field_frame(data, "Close", tickers),
        _field_frame(data, "Low", tickers),
        _field_frame(data, "High", tickers),
    )


def fetch_close_series(tickers: list[str], start: str) -> pd.DataFrame:
    """Raw network fetch of daily closes (no caching, no store). Kept as the
    closes-only face of fetch_daily_bars."""
    return fetch_daily_bars(tickers, start)[0]


def fetch_actions(ticker: str) -> dict | None:
    """Raw network fetch of a ticker's whole dividend and split history (no
    caching, no store; services/actions.py is the only caller, once a day
    per ticker). Returns ``{"dividends": [(ex_date, amount, currency)],
    "splits": [(date, ratio)]}``, or None when Yahoo gave no answer.

    One chart request: yfinance reads both lists from it. Amounts come as
    Yahoo gives them, per share, in the ticker's quote unit (pence for a
    London listing quoted in GBp) and on today's split basis; ``currency``
    is "" unless Yahoo names one for the dividend itself. Dates are the
    exchange's own calendar days. yfinance swallows a failed request and
    hands back empty lists, which would read as "pays no dividends": the
    chart's metadata tells the two apart (it names the symbol only when the
    request was answered). Never raises."""
    try:
        tk = yf.Ticker(ticker)
        dividends = tk.get_dividends(period="max")
        splits = tk.get_splits(period="max")
        meta = tk.get_history_metadata() or {}
        answered = bool(meta.get("symbol") or meta.get("currency"))
    except Exception as exc:
        log.warning("dividend/split fetch failed for %s: %s", ticker, exc)
        return None
    if not answered:
        return None
    last_fetch["history"] = time.time()

    def day(ts) -> date:
        # The index is in the exchange's time zone: its own date is the ex-date.
        return pd.Timestamp(ts).date()

    out: dict[str, list] = {"dividends": [], "splits": []}
    try:
        if isinstance(dividends, pd.DataFrame):
            amounts = dividends["Dividends"] if "Dividends" in dividends.columns else None
            currencies = dividends["currency"] if "currency" in dividends.columns else None
        else:
            amounts, currencies = dividends, None
        if amounts is not None:
            for i, (ts, amount) in enumerate(amounts.items()):
                ccy = "" if currencies is None else str(currencies.iloc[i] or "")
                out["dividends"].append((day(ts), float(amount), ccy))
        if splits is not None:
            for ts, ratio in splits.items():
                out["splits"].append((day(ts), float(ratio)))
    except Exception as exc:  # an answer in a shape this code does not know
        log.warning("dividend/split answer for %s could not be read: %s", ticker, exc)
        return None
    return out
