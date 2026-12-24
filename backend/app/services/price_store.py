"""Local daily-close store.

Closes are persisted in SQLite as they are fetched, so analytics keep working
through Yahoo outages and only missing date ranges are ever requested again.

Self-healing: delta fetches overlap the last stored week; if the overlap
disagrees with what we stored (split/adjustment), that ticker's history is
refetched in full. A dividend counts however small: it scales every close
before its ex-date by one factor, so the oldest shared sessions are all off
by the same ratio (_verdict), and leaving them would lose it from the
history for good. Every quote refresh also cross-checks the stored closes
against the daily bars the quote path just downloaded (Yahoo's current
view) and rewrites a ticker whose rows disagree or have a hole. A rewrite
only lands when the refetched history agrees with the bars that prompted
it — a vendor answer on yet another basis, or one missing recent sessions,
is rejected and the stored rows kept (retried after DELTA_RETRY_SECONDS).
The quote path's bars reach five sessions back; once a day verify_recent
runs the same check over the last weeks against a fresh fetch and fills
the sessions Yahoo served late.

A download never happens while a write is open: everything is fetched
first, then written and committed. SQLite has one writer, and a slow Yahoo
answer inside the transaction made every other save in the app wait and
fail.

Why both: around a split Yahoo can serve the history on the pre-split
basis with the last sessions missing for part of a day.
The delta reconcile would trust that answer, and because the store then
agrees with itself nothing would re-examine it: history, TWR, risk and the
advisor digests would carry a phantom halving for days.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import DividendEvent, PriceBar, Setting
from app.services import market_data

log = logging.getLogger(__name__)

OVERLAP_DAYS = 7        # delta fetches re-cover this much stored history
RECONCILE_TOLERANCE = 0.005  # >0.5% disagreement on overlap -> full refetch
# Two answers for one close differ by float noise, well under this; a
# dividend of 0.01% of the price is ten times this.
BASIS_NOISE = 1e-5
UPSERT_CHUNK_ROWS = 500  # rows per INSERT (5 bound values each), see _upsert

# Earliest start already requested per ticker (this process). Prevents
# re-fetching the full history of tickers that simply don't have data as far
# back as the caller asks (recent IPOs) on every call.
_earliest_requested: dict[str, date] = {}

# A ticker missing its latest session's bar is retried at most this often.
# The old calendar-day gate re-downloaded every tracked name on every
# 15-minute tick from Sunday until Monday's open (nothing new came back)
# and then stored Monday's in-progress bar as its close.
DELTA_RETRY_SECONDS = 4 * 60 * 60
_last_delta_attempt: dict[str, float] = {}

# A ticker whose rewrite was rejected (vendor answer inconsistent with the
# bars that prompted it) is retried at most this often, on the same clock.
_last_rewrite_attempt: dict[str, float] = {}

# The same for a rewrite a dividend asked for, which is wanted after every
# ex-date: once one landed the next waits a day; one that did not land waits
# DELTA_RETRY_SECONDS, then twice as long each time. So a ticker whose
# answers keep disagreeing with each other costs one full fetch a day at
# most. {ticker: (not before, tries in a row that did not land)}.
DIVIDEND_REWRITE_SECONDS = 24 * 60 * 60
DIVIDEND_RETRY_MAX_SECONDS = 7 * 24 * 60 * 60
DIVIDEND_REWRITES_AT_ONCE = 5  # funds share their ex-dates: the rest wait a tick
_dividend_clock: dict[str, tuple[float, int]] = {}

# Rewrites this process performed, newest last: (ticker, ISO date, reason).
# Surfaced by /api/status — a vendor adjustment event is worth seeing.
RECENT_REWRITES_KEEP = 20
recent_rewrites: list[tuple[str, str, str]] = []

# verify_recent: how far back it looks, how often it runs, and the sessions
# it filled, newest last: (ticker, ISO date of the fill, [ISO sessions]).
RECENT_VERIFY_DAYS = 45
RECENT_VERIFY_SECONDS = 24 * 60 * 60
MIN_SHARED_FOR_FILL = 3  # agreeing neighbours that vouch for the basis
RECENT_FILLS_KEEP = 40
recent_fills: list[tuple[str, str, list[str]]] = []
_last_recent_verify = float("-inf")


def _previous_weekday(today: date) -> date:
    """The last weekday before `today` — the newest session whose final bar
    the store should hold. Exchange holidays read as a missing bar and cost
    one retry per DELTA_RETRY_SECONDS until the next real session lands."""
    d = today - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _wants_delta(ticker: str, last: date, today: date, now: float) -> bool:
    if last >= _previous_weekday(today):
        return False
    return now - _last_delta_attempt.get(ticker, float("-inf")) >= DELTA_RETRY_SECONDS


def _before_today(frame: pd.DataFrame | None, today: date) -> pd.DataFrame | None:
    """Drop any bar dated today: it is the session in progress, never a
    close (fetch_daily_bars already asks Yahoo for an exclusive end, this
    keeps the store honest whatever the vendor returns)."""
    if frame is None or frame.empty:
        return frame
    keep = [ts for ts in frame.index if ts.date() < today]
    return frame.loc[keep]


def get_closes(tickers: list[str], start: str, session: Session | None = None) -> pd.DataFrame:
    """Daily closes since `start` for `tickers`, columns per ticker.

    Reads from the store, fetches only what's missing, persists new bars,
    and falls back to whatever is stored if the network is down.
    """
    tickers = sorted({t.upper() for t in tickers if t})
    if not tickers:
        return pd.DataFrame()
    start_date = date.fromisoformat(start[:10])

    own_session = session is None
    db = session or SessionLocal()
    try:
        coverage = _coverage(db, tickers)
        today = date.today()
        now = time.monotonic()

        full_fetch: list[str] = []
        delta_fetch: list[str] = []
        for t in tickers:
            first, last = coverage.get(t, (None, None))
            wants_older = (
                first is not None
                and first > start_date + timedelta(days=OVERLAP_DAYS)
                and _earliest_requested.get(t, date.max) > start_date
            )
            if first is None or wants_older:
                full_fetch.append(t)
            elif _wants_delta(t, last, today, now):
                delta_fetch.append(t)

        # Every download comes before the first write (see the module doc).
        full = delta = None
        rewrite = _Refetched()
        if full_fetch:
            full = market_data.fetch_daily_bars(full_fetch, start)
        if delta_fetch:
            for t in delta_fetch:
                _last_delta_attempt[t] = now
            fetch_from = min(coverage[t][1] for t in delta_fetch) - timedelta(days=OVERLAP_DAYS)
            delta = market_data.fetch_daily_bars(delta_fetch, fetch_from.isoformat())
            verdicts = _reconcile(db, _before_today(delta[0], today), delta_fetch)
            stale = [t for t, v in verdicts.items() if v == "moved"]
            paid = [t for t, v in verdicts.items() if v == "dividend"]
            rewrite = _refetch(
                db, stale, [t for t in paid if _dividend_due(t, now)], start, today,
                _before_today(delta[0], today), "delta overlap disagreed",
            )

        if full is not None:
            fetched, lows, highs = full
            fetched = _before_today(fetched, today)
            _upsert(db, fetched, lows, highs)
            for t in full_fetch:
                # Only memoize the requested depth for tickers that actually
                # came back. fetch_close_series returns empty on any error, and
                # stamping a failed fetch would wedge wants_older False forever,
                # truncating deep-history charts until the process restarts.
                if fetched is not None and t in fetched.columns and not fetched[t].dropna().empty:
                    _earliest_requested[t] = min(
                        _earliest_requested.get(t, date.max), start_date
                    )

        if delta is not None:
            fetched, lows, highs = delta
            fetched = _before_today(fetched, today)
            # Tickers whose overlap still agrees take the new bars as-is. A
            # stale ticker's delta rows are NOT upserted onto the old basis
            # (that is how one pre-split bar once landed among adjusted
            # ones): its whole history is rewritten, or nothing is.
            if fetched is not None and not fetched.empty:
                clean = [t for t in fetched.columns if t not in verdicts]
                _upsert(db, fetched[clean], lows, highs)
                # Off by one dividend and not rewritten now: the sessions the
                # store lacks go in (half a percent at most between them and
                # the rest), the shared ones stay as they are, so the next
                # check still sees the difference.
                for t in paid:
                    if t in fetched.columns and t not in rewrite.tickers:
                        newer = [ts for ts in fetched.index if ts.date() > coverage[t][1]]
                        _upsert(db, fetched.loc[newer, [t]], lows, highs)
            _replace(db, rewrite, today)

        db.commit()
        _forget(rewrite.tickers)
        return _load(db, tickers, start_date)
    finally:
        if own_session:
            db.close()


def verify_against_quotes(
    quotes: dict[str, dict], start: str, session: Session | None = None
) -> list[str]:
    """Cross-check stored closes against the daily bars the quote path just
    downloaded (``quote["daily"]``, Yahoo's current view of the last
    sessions) and rewrite tickers whose rows disagree or have a hole inside
    the range the store claims to cover. Sessions newer than the store's
    last bar are the delta fetch's business and are ignored here. Returns
    the tickers rewritten. Cheap: no network unless something disagrees."""
    tickers = sorted(t.upper() for t, q in quotes.items() if q and q.get("daily"))
    if not tickers:
        return []
    today = date.today()
    now = time.monotonic()
    reference = _reference_frame(quotes, tickers, today)
    if reference.empty:
        return []

    own_session = session is None
    db = session or SessionLocal()
    try:
        coverage = _coverage(db, tickers)
        stored = _load(db, tickers, reference.index.min().date())
        ex_dates = _ex_dates(db, tickers, reference.index.min().date())
        suspects: list[str] = []
        paid: list[str] = []
        for t in tickers:
            if t not in coverage or t not in reference.columns:
                continue  # nothing stored yet: get_closes fills it on demand
            _, last = coverage[t]
            ref = reference[t].dropna()
            ref = ref[[ts.date() <= last for ts in ref.index]]
            old = stored[t] if t in stored.columns else pd.Series(dtype=float)
            if _agrees(old, ref):
                if _verdict(t, old, ref, ex_dates) == "dividend" and _dividend_due(t, now):
                    paid.append(t)
                continue
            if now - _last_rewrite_attempt.get(t, float("-inf")) < DELTA_RETRY_SECONDS:
                continue  # a rejected rewrite is retried on the delta clock
            suspects.append(t)
        if not suspects and not paid:
            return []
        for t in suspects:
            _last_rewrite_attempt[t] = now
        rewrite = _refetch(
            db, suspects, paid, start, today, reference,
            "stored closes disagree with the quote path's daily bars",
        )
        _replace(db, rewrite, today)
        db.commit()
        _forget(rewrite.tickers)
        return rewrite.tickers
    finally:
        if own_session:
            db.close()


def verify_recent(
    start: str, tickers: list[str] | None = None, session: Session | None = None
) -> dict[str, list[str]]:
    """Once a day: cross-check the last RECENT_VERIFY_DAYS of every stored
    ticker (or `tickers`) against a fresh daily fetch. Returns
    {ticker: [ISO sessions filled]}.

    Yahoo serves some sessions late — the European one of 2026-09-07 came
    more than a week after the fact. By then the store had moved past it:
    the delta fetch only looks after the last stored bar, the quote path's
    bars only five sessions back, and the hole stayed (value history, TWR
    and risk carry the previous close across it). A session the vendor has
    and the store lacks, inside the stored range, is filled in place when
    the sessions around it agree — same basis, nothing to rewrite. Shared
    sessions that disagree are a stale basis: the validated rewrite of
    verify_against_quotes, keeping the depth the store already has.
    One batched download a day; a failed one is retried on the delta clock."""
    global _last_recent_verify
    now = time.monotonic()
    if now - _last_recent_verify < RECENT_VERIFY_SECONDS:
        return {}
    today = date.today()

    own_session = session is None
    db = session or SessionLocal()
    try:
        if tickers is None:
            tickers = list(db.scalars(select(PriceBar.ticker).distinct()).all())
        tickers = sorted({t.upper() for t in tickers if t})
        if not tickers:
            return {}
        since = today - timedelta(days=RECENT_VERIFY_DAYS)
        fetched, lows, highs = market_data.fetch_daily_bars(tickers, since.isoformat())
        fetched = _before_today(fetched, today)
        if fetched is None or fetched.empty:
            _last_recent_verify = now - RECENT_VERIFY_SECONDS + DELTA_RETRY_SECONDS
            return {}
        _last_recent_verify = now

        coverage = _coverage(db, tickers)
        stored = _load(db, tickers, fetched.index.min().date())
        ex_dates = _ex_dates(db, tickers, fetched.index.min().date())
        holes: dict[str, pd.DatetimeIndex] = {}
        suspects: list[str] = []
        paid: list[str] = []
        for t in tickers:
            if t not in coverage or t not in fetched.columns:
                continue
            first, last = coverage[t]
            ref = fetched[t].dropna()
            ref = ref[[first <= ts.date() <= last for ts in ref.index]]
            old = stored[t].dropna() if t in stored.columns else pd.Series(dtype=float)
            shared = ref.index.intersection(old.index)
            if len(shared) and not _agrees(old, ref.loc[shared]):
                if now - _last_rewrite_attempt.get(t, float("-inf")) >= DELTA_RETRY_SECONDS:
                    suspects.append(t)
                continue
            if _verdict(t, old, ref, ex_dates) == "dividend" and _dividend_due(t, now):
                paid.append(t)  # the rewrite brings a missing session too
                continue
            missing = ref.index.difference(old.index)
            if len(missing) and len(shared) >= MIN_SHARED_FOR_FILL:
                holes[t] = missing

        for t in suspects:
            _last_rewrite_attempt[t] = now
        # _refetch reaches back to the first stored bar, never less.
        rewrite = _refetch(
            db, suspects, paid, start, today, fetched,
            f"stored closes disagree with a fresh fetch of the last {RECENT_VERIFY_DAYS} days",
        )

        filled: dict[str, list[str]] = {}
        if holes:
            patch = pd.DataFrame(index=fetched.index, columns=sorted(holes), dtype=float)
            for t, days in holes.items():
                patch.loc[days, t] = fetched.loc[days, t]
                filled[t] = [ts.date().isoformat() for ts in days]
            _upsert(db, patch, lows, highs)
            for t, days in sorted(filled.items()):
                recent_fills.append((t, today.isoformat(), days))
                market_data.forget_close_series(t)
            del recent_fills[:-RECENT_FILLS_KEEP]
            log.warning("price store: filled sessions Yahoo served late: %s", filled)
        _replace(db, rewrite, today)
        db.commit()
        _forget(rewrite.tickers)
        return filled
    finally:
        if own_session:
            db.close()


def _reference_frame(
    quotes: dict[str, dict], tickers: list[str], today: date
) -> pd.DataFrame:
    """The quotes' daily maps as one closes frame (columns per ticker),
    completed sessions only."""
    columns: dict[str, pd.Series] = {}
    for t in tickers:
        daily = (quotes.get(t) or quotes.get(t.lower()) or {}).get("daily") or {}
        points = {
            pd.Timestamp(d): float(v)
            for d, v in daily.items()
            if v is not None and date.fromisoformat(d) < today
        }
        if points:
            columns[t] = pd.Series(points).sort_index()
    if not columns:
        return pd.DataFrame()
    return pd.DataFrame(columns).sort_index()


def _agrees(stored: pd.Series, reference: pd.Series) -> bool:
    """True when every reference bar has a stored bar within tolerance —
    a missing date inside the reference range counts as disagreement."""
    reference = reference.dropna()
    if reference.empty:
        return True
    stored = stored.dropna()
    if len(reference.index.difference(stored.index)):
        return False
    both = pd.concat({"old": stored, "new": reference}, axis=1, join="inner").dropna()
    if both.empty:
        return False
    return bool(((both["new"] / both["old"] - 1).abs() <= RECONCILE_TOLERANCE).all())


def _pays_dividends(ticker: str) -> bool:
    return not ticker.endswith("=X") and not market_data.is_crypto_pair(ticker)


def _ex_dates(db: Session, tickers: list[str], since: date) -> dict[str, list[date]]:
    """The stored ex-dates of `tickers` after `since` (known for the names
    in the book; a benchmark or a watched name has none)."""
    out: dict[str, list[date]] = {}
    for ticker, ex in db.execute(
        select(DividendEvent.ticker, DividendEvent.ex_date)
        .where(DividendEvent.ticker.in_(tickers), DividendEvent.ex_date > since)
    ):
        out.setdefault(ticker, []).append(ex)
    return out


def _verdict(
    ticker: str, stored: pd.Series, fresh: pd.Series, ex_dates: dict[str, list[date]]
) -> str:
    """What the sessions both series have say about the stored history:
    "same", "moved" (off by more than RECONCILE_TOLERANCE somewhere: another
    basis) or "dividend": within it, but the oldest shared sessions are all
    off by one ratio. That is what a dividend does to every close before its
    ex-date, up to the ex-date if it is among them, and everything older in
    the store is off too. With an ex-date known to be among them the ratios
    may differ (two dividends). A single close Yahoo corrected later in the
    run is neither: the upsert takes it."""
    both = pd.concat({"old": stored, "new": fresh}, axis=1, join="inner").dropna().sort_index()
    if both.empty:
        return "same"
    off = both["new"] / both["old"] - 1
    if (off.abs() > RECONCILE_TOLERANCE).any():
        return "moved"
    if not _pays_dividends(ticker) or abs(off.iloc[0]) <= BASIS_NOISE:
        return "same"
    agree = (off.abs() <= BASIS_NOISE).to_numpy()
    lead = off.iloc[: int(agree.argmax())] if agree.any() else off
    if lead.max() - lead.min() <= 2 * BASIS_NOISE:
        return "dividend"
    first, last = both.index[0].date(), both.index[-1].date()
    return "dividend" if any(first < ex <= last for ex in ex_dates.get(ticker, ())) else "same"


def _dividend_due(ticker: str, now: float) -> bool:
    return now >= _dividend_clock.get(ticker, (float("-inf"), 0))[0]


def _dividend_tried(ticker: str, now: float, landed: bool) -> None:
    if landed:
        _dividend_clock[ticker] = (now + DIVIDEND_REWRITE_SECONDS, 0)
        return
    tries = _dividend_clock.get(ticker, (0.0, 0))[1] + 1
    wait = min(DELTA_RETRY_SECONDS * 2 ** (tries - 1), DIVIDEND_RETRY_MAX_SECONDS)
    _dividend_clock[ticker] = (now + wait, tries)


@dataclass
class _Refetched:
    """Full histories fetched and checked, ready to replace the stored rows."""
    tickers: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    closes: pd.DataFrame | None = None
    lows: pd.DataFrame | None = None
    highs: pd.DataFrame | None = None


def _refetch(
    db: Session,
    moved: list[str],
    paid: list[str],
    start: str,
    today: date,
    reference: pd.DataFrame | None,
    reason: str,
) -> _Refetched:
    """Download the full history of the tickers on another basis (`moved`)
    and of those off by a dividend (`paid`), and keep the ones whose
    refetched history agrees with `reference` (the bars that prompted the
    rewrite, fetched moments ago): same basis on the shared dates and no
    session of the reference missing. Anything else keeps the stored rows.
    fetch_daily_bars yields an empty frame on any Yahoo error, so this also
    means an outage can never wipe a ticker's local history. Writes nothing:
    `_replace` does, once every download is over.

    Never shallower than what is stored: the rows are replaced, so the
    refetch starts at the earliest stored bar of `tickers` when that is
    before `start`. A caller that only needs a short window would otherwise
    cut a ticker's history down to it (and with it the close the
    year-to-date move starts from)."""
    paid = paid[:DIVIDEND_REWRITES_AT_ONCE]
    tickers = [*moved, *paid]
    if not tickers:
        return _Refetched()
    stored_first = [first for first, _ in _coverage(db, tickers).values()]
    depth = min([date.fromisoformat(start[:10]), *stored_first])
    refetched, relows, rehighs = market_data.fetch_daily_bars(tickers, depth.isoformat())
    refetched = _before_today(refetched, today)
    ex_dates = _ex_dates(db, paid, depth)
    good: list[str] = []
    for t in tickers:
        series = (
            refetched[t].dropna()
            if refetched is not None and t in refetched.columns
            else pd.Series(dtype=float)
        )
        if series.empty:
            log.warning(
                "price store: refetch for %s returned nothing (%s); keeping rows",
                t, reason,
            )
            continue
        ref = (
            reference[t].dropna()
            if reference is not None and t in reference.columns
            else pd.Series(dtype=float)
        )
        # A dividend's rewrite must be on the very basis that asked for it, or
        # the next check would ask for the same one again.
        if not _agrees(series, ref) or (
            t in paid and _verdict(t, series, ref, ex_dates) != "same"
        ):
            log.warning(
                "price store: refetch for %s rejected — it disagrees with the "
                "bars that prompted it or misses sessions (%s); keeping rows",
                t, reason,
            )
            continue
        good.append(t)
    now = time.monotonic()
    for t in paid:
        _dividend_tried(t, now, t in good)
    return _Refetched(
        good, {t: "a dividend changed the earlier closes" if t in paid else reason for t in good},
        refetched, relows, rehighs,
    )


def _replace(db: Session, fetched: _Refetched, today: date) -> None:
    """Swap the stored rows of the refetched tickers. Does not commit."""
    if not fetched.tickers:
        return
    _purge(db, fetched.tickers)
    # lows/highs go in whole: _upsert only reads columns that appear in
    # its closes frame, so the slice on closes restricts all three.
    _upsert(db, fetched.closes[fetched.tickers], fetched.lows, fetched.highs)
    for t in fetched.tickers:
        recent_rewrites.append((t, today.isoformat(), fetched.reasons[t]))
    del recent_rewrites[:-RECENT_REWRITES_KEEP]
    log.warning("price store: rewrote history for %s", fetched.reasons)


def _forget(tickers: list[str]) -> None:
    """The committed rewrite is what every reader gets from now on, not the
    frame market_data cached before it."""
    for t in tickers:
        market_data.forget_close_series(t)


# ---------- healing the dividends lost before 2026-12-22 ----------
#
# Until then a dividend under RECONCILE_TOLERANCE never triggered a rewrite,
# so every store built up over months holds a history short of each of them.
# Each ticker's history is refetched once, a few per refresh, and the list of
# the ones left is kept in a settings row, so a restart goes on where it
# stopped and a finished database is never asked again.

HEAL_KEY = "price_store_dividend_heal"  # JSON {ticker: failed tries}, {} = done
HEAL_PER_REFRESH = 5
HEAL_TRIES = 5            # then the ticker keeps the rows it has
HEAL_RETRY_SECONDS = 24 * 60 * 60  # so a day without Yahoo does not use them up
HEAL_LATE_SECONDS = 60 * 60    # the wait for a session Yahoo has not served yet
HEAL_LATE_DAYS = 5             # ... and how old it may be: later it is not late
HEAL_RECENT_BARS = 10     # must agree: these the delta fetches kept current
HEAL_MAX_MISSING = 0.02   # share of the stored sessions the answer may lack
_heal_tried: dict[str, float] = {}


def _heal_list(row: Setting | None) -> dict[str, int] | None:
    """The tickers left, or None when the healing has not started."""
    if row is None:
        return None
    try:
        return {str(t): int(n) for t, n in json.loads(row.value).items()}
    except (ValueError, TypeError, AttributeError):
        log.warning("unreadable %s setting, starting over", HEAL_KEY)
        return None


def heal_dividend_basis(start: str, session: Session | None = None) -> list[str]:
    """One step of the one-time healing (see above), from the 15-minute
    refresh. Returns the tickers whose history changed. An answer that is
    empty, lacks sessions the store has or disagrees with its latest bars
    changes nothing and is tried again a day later, HEAL_TRIES times. One
    that only lacks the newest session (Yahoo can take until the next open to
    serve it again) is no failed try: it is asked again within the hour."""
    today = date.today()
    now = time.monotonic()
    own_session = session is None
    db = session or SessionLocal()
    try:
        row = db.get(Setting, HEAL_KEY)
        left = _heal_list(row)
        if left is None:
            stored_tickers = db.scalars(select(PriceBar.ticker).distinct()).all()
            left = {t: 0 for t in stored_tickers if _pays_dividends(t)}
        elif not left:
            return []
        batch = [
            t for t in sorted(left)
            if now - _heal_tried.get(t, float("-inf")) >= HEAL_RETRY_SECONDS
        ][:HEAL_PER_REFRESH]
        if left and not batch:
            return []

        fetched = _Refetched()
        stored = _load(db, batch, date.min)
        for t in [t for t in batch if t not in stored.columns]:
            del left[t]  # pruned since the list was made
            batch.remove(t)
        if batch:
            depth = min(date.fromisoformat(start[:10]), stored.index.min().date())
            closes, lows, highs = market_data.fetch_daily_bars(batch, depth.isoformat())
            closes = _before_today(closes, today)
            fetched = _Refetched([], {}, closes, lows, highs)
            for t in batch:
                old = stored[t].dropna()
                new = (
                    closes[t].dropna()
                    if closes is not None and t in closes.columns
                    else pd.Series(dtype=float)
                )
                missing = old.index.difference(new.index)
                lacks = len(missing)
                if (
                    lacks and not new.empty and missing[0] > new.index[-1]
                    and (today - missing[0].date()).days <= HEAL_LATE_DAYS
                ):
                    _heal_tried[t] = now - HEAL_RETRY_SECONDS + HEAL_LATE_SECONDS
                    continue
                if (
                    new.empty
                    or lacks > HEAL_MAX_MISSING * len(old)
                    or not _agrees(new, old.tail(HEAL_RECENT_BARS))
                ):
                    _heal_tried[t] = now
                    left[t] += 1
                    if left[t] >= HEAL_TRIES:
                        log.warning("price store: %s could not be healed, keeping its rows", t)
                        del left[t]
                    continue
                del left[t]
                shared = old.index.intersection(new.index)
                if ((new.loc[shared] / old.loc[shared] - 1).abs() > BASIS_NOISE).any():
                    fetched.tickers.append(t)
                    fetched.reasons[t] = "small dividends missing from the earlier closes"
            _replace(db, fetched, today)
        value = json.dumps(left, sort_keys=True)
        if row is None:
            db.add(Setting(key=HEAL_KEY, value=value))
        else:
            row.value = value
        db.commit()
        _forget(fetched.tickers)
        return fetched.tickers
    finally:
        if own_session:
            db.close()


def row_count(session: Session | None = None) -> int:
    own = session is None
    db = session or SessionLocal()
    try:
        return db.query(PriceBar).count()
    finally:
        if own:
            db.close()


def _coverage(db: Session, tickers: list[str]) -> dict[str, tuple[date, date]]:
    rows = db.execute(
        select(PriceBar.ticker, PriceBar.date).where(PriceBar.ticker.in_(tickers))
    ).all()
    out: dict[str, tuple[date, date]] = {}
    for ticker, d in rows:
        first, last = out.get(ticker, (d, d))
        out[ticker] = (min(first, d), max(last, d))
    return out


def _load(db: Session, tickers: list[str], start_date: date) -> pd.DataFrame:
    rows = db.execute(
        select(PriceBar.ticker, PriceBar.date, PriceBar.close)
        .where(PriceBar.ticker.in_(tickers), PriceBar.date >= start_date)
    ).all()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=["ticker", "date", "close"])
    pivot = df.pivot_table(index="date", columns="ticker", values="close", aggfunc="last")
    pivot.index = pd.to_datetime(pivot.index)
    pivot.columns.name = None
    return pivot.sort_index()


def _upsert(
    db: Session,
    closes: pd.DataFrame,
    lows: pd.DataFrame | None = None,
    highs: pd.DataFrame | None = None,
) -> None:
    if closes is None or closes.empty:
        return

    def _aux(frame: pd.DataFrame | None, ticker: str, ts) -> float | None:
        if frame is None or frame.empty or ticker not in frame.columns:
            return None
        try:
            value = frame.at[ts, ticker]
        except KeyError:
            return None
        return None if pd.isna(value) else float(value)

    records = []
    for ticker in closes.columns:
        series = closes[ticker].dropna()
        for ts, value in series.items():
            records.append(
                {
                    "ticker": str(ticker),
                    "date": ts.date(),
                    "close": float(value),
                    "low": _aux(lows, ticker, ts),
                    "high": _aux(highs, ticker, ts),
                }
            )
    # In chunks: one multi-row INSERT binds 5 values per row, and a SQLite
    # build with the default limit (32,766 bound values) refuses a statement
    # past ~6,500 rows — a first load of ten tickers over three years.
    for i in range(0, len(records), UPSERT_CHUNK_ROWS):
        stmt = sqlite_insert(PriceBar).values(records[i:i + UPSERT_CHUNK_ROWS])
        stmt = stmt.on_conflict_do_update(
            index_elements=["ticker", "date"],
            set_={
                "close": stmt.excluded.close,
                # COALESCE: a fetch that came back without ranges must not
                # blank a stored low/high.
                "low": func.coalesce(stmt.excluded.low, PriceBar.low),
                "high": func.coalesce(stmt.excluded.high, PriceBar.high),
            },
        )
        db.execute(stmt)


def _reconcile(db: Session, fetched: pd.DataFrame, tickers: list[str]) -> dict[str, str]:
    """{ticker: "moved" | "dividend"} for the tickers whose stored closes
    disagree with the freshly fetched overlap (_verdict)."""
    if fetched is None or fetched.empty:
        return {}
    earliest = fetched.index.min().date()
    stored = _load(db, tickers, earliest)
    if stored.empty:
        return {}
    ex_dates = _ex_dates(db, tickers, earliest)
    out: dict[str, str] = {}
    for t in tickers:
        if t not in fetched.columns or t not in stored.columns:
            continue
        verdict = _verdict(t, stored[t], fetched[t], ex_dates)
        if verdict != "same":
            out[t] = verdict
    return out


def _purge(db: Session, tickers: list[str]) -> None:
    db.execute(delete(PriceBar).where(PriceBar.ticker.in_(tickers)))


def purge_ticker(db: Session, ticker: str) -> int:
    """Drop a ticker's stored history so the next read refetches it in full
    (a stock split: Yahoo serves the adjusted basis, the store still holds
    the old one). Does not commit — the caller's transaction does. The
    depth memo goes too, or a shallow first refetch would be remembered as
    "already asked for the full history" and block the deeper one; and so
    do market_data's cached close frames, or every reader would be served
    the old basis from memory for HISTORY_TTL with nothing refilling the
    store (readers reach get_closes only through that cache)."""
    result = db.execute(delete(PriceBar).where(PriceBar.ticker == ticker))
    _earliest_requested.pop(ticker, None)
    market_data.forget_close_series(ticker)
    return result.rowcount


# ---------- retention ----------
#
# The store is a cache in front of Yahoo, so a row nobody asks for again is
# dead weight — a name the investor stopped tracking, an FX pair from an
# earlier base currency, an ex-benchmark — while pruning a row some reader
# still wants is never data loss, just a refetch. A NIGHTLY refetch though,
# because the next prune drops it again, which is why the keep-set is built
# from what the readers actually request rather than from a shorter notion
# of "tracked":
#   - the 15-min warmer (maintenance.tracked_symbols): open positions,
#     watchlist, alerts, the benchmark and their FX pairs;
#   - the value/performance/risk history (portfolio._market_frame): EVERY
#     ticker in the transaction log — closed positions are replayed too —
#     plus an FX pair for each of their currencies and for the cash flows'
#     (goal, XIRR);
#   - the Tax page (tax.TaxRates): the pair of the tax currency, which the
#     other currencies are crossed to through the base;
#   - the scorecard (advice.scorecard): every standing call, judged on read
#     from the stored closes for as long as its row exists — not only the
#     calls still inside their 90-day window;
#   - the transaction form's last-stored-close prefill: the buy tickers,
#     a subset of the transaction log;
#   - open orders are quoted live, not read from the store, but a resting
#     order is a name in play and is kept.
# Currencies come from display_currency with an empty info dict: the stored
# quote currency (fx's ticker_meta), else the exchange-suffix guess — no
# network in a nightly job. A ticker with neither, whose Yahoo currency
# differs from its suffix's, would at worst cost one FX pair a refetch.


def keep_set(db: Session) -> dict[str, set[str]]:
    """Every symbol some reader of the store still asks for, by source
    ("positions", "transactions", "watchlist", "alerts", "orders", "calls",
    "benchmark", "fx"). Sources overlap; ``keep_symbols`` is the union."""
    from app.models import Alert, AdviceCall, CashFlow, OpenOrder, Transaction, WatchlistItem
    from app.routers.settings import get_setting
    from app.services import portfolio as engine
    from app.services.advice import ACTIONS
    from app.services.quotes import display_currency

    txs = list(db.scalars(select(Transaction)).all())
    positions = set(engine.open_positions(engine.replay(txs)))
    transactions = {t.ticker for t in txs}
    watchlist = set(db.scalars(select(WatchlistItem.ticker)).all())
    alerts = set(db.scalars(select(Alert.ticker)).all())
    orders = set(
        db.scalars(select(OpenOrder.ticker).where(OpenOrder.status == "open")).all()
    )
    calls = set(
        db.scalars(select(AdviceCall.ticker).where(AdviceCall.action.in_(ACTIONS))).all()
    )
    benchmark = get_setting(db, "benchmark").strip().upper() or "SPY"

    symbols = {
        s.upper()
        for s in positions | transactions | watchlist | alerts | orders | calls | {benchmark}
        if s
    }
    base = (get_setting(db, "base_currency") or "USD").strip().upper()
    currencies = {display_currency(s, info={}) for s in symbols}
    currencies |= {
        c.strip().upper() for c in db.scalars(select(CashFlow.currency).distinct()).all() if c
    }
    currencies.add((get_setting(db, "tax_currency") or "").strip().upper())
    fx = {f"{c}{base}=X" for c in currencies if c and c != base}
    return {
        "positions": {s.upper() for s in positions},
        "transactions": {s.upper() for s in transactions},
        "watchlist": {s.upper() for s in watchlist},
        "alerts": {s.upper() for s in alerts},
        "orders": {s.upper() for s in orders},
        "calls": {s.upper() for s in calls},
        "benchmark": {benchmark},
        "fx": fx,
    }


def keep_symbols(db: Session) -> set[str]:
    return set().union(*keep_set(db).values())


def untracked(db: Session) -> dict[str, int]:
    """Stored tickers no reader asks for any more, with their row counts —
    the dry-run view of ``prune_untracked``. Empty when nothing at all is
    tracked yet: a store without a single position, watchlist name, alert,
    order or call is left alone rather than emptied (the only way to get
    there is a fresh or half-seeded database, and its rows are harmless)."""
    kept = keep_set(db)
    if not any(kept[k] for k in ("positions", "transactions", "watchlist", "alerts", "orders", "calls")):
        return {}
    keep = set().union(*kept.values())
    rows = db.execute(
        select(PriceBar.ticker, func.count()).group_by(PriceBar.ticker)
    ).all()
    return {t: n for t, n in rows if t.upper() not in keep}


def prune_untracked(db: Session) -> dict:
    """Delete the histories of every untracked ticker (nightly, from
    maintenance.daily_tasks). Commits. Returns ``{"date", "tickers", "rows",
    "removed": {ticker: rows}}`` — surfaced by /api/status — and logs what
    went at WARNING so the journal shows it."""
    removed = untracked(db)
    if removed:
        _purge(db, list(removed))
        db.commit()
        for t in removed:
            # A pruned name read again later must get its full history,
            # not the depth/retry memos of the rows that just went.
            _earliest_requested.pop(t, None)
            _last_delta_attempt.pop(t, None)
            _last_rewrite_attempt.pop(t, None)
            _dividend_clock.pop(t, None)
            market_data.forget_close_series(t)
    rows = sum(removed.values())
    if removed:
        log.warning(
            "price store: pruned %d rows of %d untracked ticker(s): %s",
            rows, len(removed), dict(sorted(removed.items())),
        )
    return {
        "date": date.today().isoformat(),
        "tickers": len(removed),
        "rows": rows,
        "removed": dict(sorted(removed.items())),
    }
