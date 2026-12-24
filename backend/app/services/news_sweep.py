"""On-demand "news sweep": run the full per-ticker news pipeline
(fetch -> analyze -> deep-dive) across every holding and watchlist ticker
as one long-running background job. Tickers flow through a worker pool —
up to ``WORKERS_MAX`` (8) tickers in flight; the routes default to that, and
width 1 is strict one-call-at-a-time — while each ticker's own pipeline stays
strictly sequential. The Claude plan has no cap on parallel calls (only its
usage meters), so width only changes how fast the same allowance is spent.

This is the only news operation that runs as a background job instead of a
single synchronous request, because a full sweep is many LLM calls and can
take a long time. It deliberately reuses the existing on-demand service
functions (``news.aggregate`` / ``analyze`` / ``deep_dive``) unchanged, so each
ticker gets exactly the same treatment as the manual buttons — using whatever
model and reasoning level are configured on the News page.

Before each ticker's model stages the sweep asks
``llm_providers.check_budget``, which raises a RateLimitError once the Claude
plan's 5-hour or weekly meter reaches the Settings threshold (the meters are
read at most a minute old). Its retry_after runs to the meter's reset —
hours, past the give-up cap — so the run pauses at once with that message
instead of backing off for nothing; a Claude limit error pauses the same way.
At full width up to 8 tickers already in flight still finish their calls.

A shorter rate limit (``llm_providers.RateLimitError`` from a call or a news
search) backs off in ONE SHARED WINDOW across all workers — any worker's
limit extends it (it means the whole account is out, not one thread), every
worker waits it out, and any success clears it. The sweep only gives up (state ``paused_rate_limited``, progress
saved, every worker pauses) when the account stays rate-limited past a cap
with no success anywhere in between, so it never sleeps silently for hours.
A re-run resumes cleanly because every stage is idempotent. (Per-article web
*fetch* 429s are handled inside ``news.aggregate``, which degrades to the
search snippet rather than pausing.)

Only one sweep runs at a time. Progress lives in memory (single local user);
a backend restart loses the live status, but the work itself is already
persisted as articles/briefs, so a re-run just continues.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, TypeVar

from sqlalchemy import func, select

from app.database import SessionLocal
from app.models import NewsArticle, NewsBrief, Transaction, WatchlistItem
from app.services import llm_gate, llm_providers, news
from app.services import portfolio as engine

log = logging.getLogger(__name__)

# Backoff on a short rate limit: doubling, capped per nap, and give up after a
# total throttled window — the job must never sleep silently for hours.
THROTTLE_BASE_SECONDS = 30.0
THROTTLE_MAX_SLEEP_SECONDS = 120.0
THROTTLE_GIVE_UP_SECONDS = 900.0
_SLEEP_STEP_SECONDS = 0.5  # granularity for interruptible backoff sleeps

# Tickers in flight at full width (= claude_cli.MAX_PARALLEL): ~8 min for a
# 47-ticker sweep vs 20 at 3, while the usage guard still gets a fresh meter
# reading every minute or so (2026-11-13).
WORKERS_MAX = 8
# Tickers that may fail in a way nobody planned for before the sweep stops as
# crashed: one is that ticker's problem, several are a fault in the app, and
# walking on would spend the plan on work that is lost each time.
MAX_UNEXPECTED_ERRORS = 3

T = TypeVar("T")


@dataclass
class TickerRun:
    """Per-ticker progress within a sweep."""

    ticker: str
    stage: str = "pending"  # pending | fetch | analyze | deep_dive | done | error | stopped | paused
    found: int = 0
    added: int = 0
    fetched: int = 0        # page-fetch attempts
    fetch_failed: int = 0   # of those, how many the provider refused
    analyzed: int = 0
    brief_written: bool = False
    deep_dive_skipped: bool = False  # nothing new since the last brief
    error: str | None = None


@dataclass
class SweepState:
    """Whole-sweep progress, serialized as-is to the status endpoint."""

    running: bool = False
    # idle | running | done | stopped | paused_rate_limited | error
    state: str = "idle"
    started_at: str | None = None
    finished_at: str | None = None
    model: str = ""
    think: str = ""
    total: int = 0
    completed: int = 0
    workers: int = 1  # internal width: how many tickers may be in flight
    current_ticker: str | None = None
    current_stage: str | None = None
    throttled_until: str | None = None
    message: str | None = None
    tickers: list[TickerRun] = field(default_factory=list)


class _StopSweep(Exception):
    """Internal: the user asked to stop."""


class _PauseSweep(Exception):
    """Internal: throttled past the give-up cap — pause and let a re-run resume."""


@dataclass
class _Throttle:
    """Shared 429 backoff, guarded by ``_lock``. One window for the whole run:
    any worker's 429 extends it, any success clears it."""

    until: float = 0.0  # time.monotonic() deadline every worker waits out
    delay: float = THROTTLE_BASE_SECONDS  # next doubling nap (capped)
    total: float = 0.0  # seconds spent limited with no success anywhere


GATE_OWNER = "a news sweep"

_lock = threading.Lock()
_stop = threading.Event()
_state = SweepState()
_throttle = _Throttle()
_pause = threading.Event()  # latched once the run gives up on quota
# Why the run paused, when the cause said so (the usage guard, a plan limit or
# a long Retry-After); None falls back to a generic rate-limit wording.
_pause_reason: str | None = None
_gate_held = False  # written only by start() (pre-thread) and _finalize()


# ---------- public surface ----------


def snapshot() -> dict:
    """A deep copy of the current progress, safe to serialize after unlock."""
    with _lock:
        return asdict(_state)


def is_running() -> bool:
    with _lock:
        return _state.running


def request_stop() -> bool:
    """Ask a running sweep to stop after the current step. False if idle."""
    with _lock:
        if not _state.running:
            return False
    _stop.set()
    return True


def start(hold_gate: bool = True, workers: int = 1) -> dict:
    """Validate, enumerate, and launch a sweep in a daemon thread.

    A standalone sweep holds the global LLM gate for its whole run — one LLM
    pipeline at a time, app-wide. The One Button orchestrator passes
    ``hold_gate=False`` because it already holds the gate for its full chain.
    ``workers`` (clamped 1..WORKERS_MAX) is the internal width: how many
    tickers may be in flight at once; 1, the default, preserves strict
    one-call-at-a-time behavior.

    Raises RuntimeError if one is already running (or another LLM task holds
    the gate), ProviderError if news search or the AI features aren't ready.
    """
    global _gate_held
    workers = max(1, min(WORKERS_MAX, int(workers)))
    with _lock:
        if _state.running:
            raise llm_gate.GateBusy("A news sweep is already running.")
        _state.running = True  # reserve atomically with the check (no TOCTOU)
    got_gate = False
    try:
        if hold_gate:
            llm_gate.acquire(GATE_OWNER)
            got_gate = True
        with SessionLocal() as db:
            # Fail fast with a precise message rather than erroring every ticker.
            _require_integrations(db)
            tickers = _sweep_tickers(db)
            model, think = news.llm_config(db)
        # Launch inside the guard: a Thread.start() failure (OS refusing a new
        # thread under resource pressure) must roll back the gate and the running
        # reservation too, or every LLM route wedges on 409 until restart.
        _stop.clear()
        _init_state(tickers, model, "off" if think is False else str(think), workers)
        with _lock:  # publish gate ownership atomically with the running state
            _gate_held = got_gate
        threading.Thread(target=_run_thread, name="news-sweep", daemon=True).start()
    except Exception:
        if got_gate:
            llm_gate.release(GATE_OWNER)
        with _lock:  # release the reservation — the thread never launched
            _state.running = False
        raise
    return snapshot()


# ---------- enumeration / gating ----------


def _sweep_tickers(db) -> list[str]:
    """Holdings (open positions), then watchlist tickers not already held,
    then the MARKET pseudo-ticker — the same set the News page offers, in a
    stable order. Never empty: MARKET is always present, so even an empty
    portfolio sweeps the macro narrative."""
    state = engine.replay(list(db.scalars(select(Transaction)).all()))
    holdings = sorted(engine.open_positions(state))
    watchlist = sorted(w.ticker for w in db.scalars(select(WatchlistItem)).all())
    held = set(holdings)
    return holdings + [t for t in watchlist if t not in held] + [news.MARKET_TICKER]


def _require_integrations(db) -> None:
    """News web search and the AI features must both be usable, else the
    fetch or the analyze/deep-dive stage would fail for every ticker."""
    if not llm_providers.web_enabled(db):
        raise llm_providers.ProviderError(
            "News web search is disabled — enable it on the Settings page first."
        )
    llm_providers.require_llm(db)


def _has_articles(db, ticker: str) -> bool:
    return bool(
        db.scalar(select(NewsArticle.id).where(NewsArticle.ticker == ticker).limit(1))
    )


def _new_articles_since_last_brief(db, ticker: str) -> bool:
    """True if the ticker has no brief yet, or an article was fetched after its
    most recent brief — so an earlier run interrupted before its deep dive can't
    strand new articles unbriefed (a skip keyed only on 'added this run' would)."""
    last_brief = db.scalar(
        select(func.max(NewsBrief.created_at)).where(NewsBrief.ticker == ticker)
    )
    if last_brief is None:
        return True
    latest_article = db.scalar(
        select(func.max(NewsArticle.fetched_at)).where(NewsArticle.ticker == ticker)
    )
    return latest_article is not None and latest_article > last_brief


# ---------- the run loop ----------


def _run_thread() -> None:
    try:
        _process(SessionLocal)
    except Exception:  # never leave the running flag stuck on an unexpected crash
        log.exception("news sweep thread crashed")
        _finalize("error", "The sweep crashed unexpectedly — check the server logs.")


def _process(session_factory: Callable[[], object] = SessionLocal) -> None:
    """Run the pending tickers through a small worker pool (width from
    ``_state.workers``), a fresh DB session per ticker. FIFO pop order, so at
    width 1 this is exactly the old sequential walk — same order, same
    short-circuits, same messages. Spawns AND joins its workers, so callers
    (and tests) still drive it synchronously. Assumes ``_state`` was
    initialized by ``start()``."""
    with _lock:
        width = max(1, min(_state.workers, len(_state.tickers)))
    counter = {"i": 0}
    outcome: dict[str, str | None] = {}  # first terminal outcome wins
    crashes: list[BaseException] = []
    halt = threading.Event()  # crash drain; stop/pause drain via _stop/_pause

    def worker() -> None:
        while True:
            if _stop.is_set() or _pause.is_set() or halt.is_set():
                return
            with _lock:
                i = counter["i"]
                if i >= len(_state.tickers):
                    return
                counter["i"] = i + 1
                tr = _state.tickers[i]
            try:
                with session_factory() as db:  # type: ignore[union-attr]
                    _run_ticker(db, tr)
            except _StopSweep:
                with _lock:
                    outcome.setdefault("stopped", f"Stopped during {tr.ticker}.")
                return
            except _PauseSweep:
                with _lock:
                    outcome.setdefault("paused", None)
                return
            except Exception as exc:
                log.exception("news sweep: unexpected error on %s", tr.ticker)
                _record(tr, error=f"Unexpected error ({type(exc).__name__}) — see the server logs.")
                _stage(tr, "error")
                with _lock:
                    crashes.append(exc)
                    if len(crashes) >= MAX_UNEXPECTED_ERRORS:
                        halt.set()  # _process re-raises, _run_thread finalizes
                if halt.is_set():
                    return
            except BaseException as exc:  # preserve the crash contract
                crashes.append(exc)
                halt.set()
                return
            _bump_completed()

    threads = [
        threading.Thread(target=worker, name=f"news-sweep-w{k}", daemon=True)
        for k in range(width)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if halt.is_set():
        raise crashes[0]
    if _stop.is_set() or "stopped" in outcome:
        _finalize("stopped", outcome.get("stopped") or "Stopped before finishing.")
    elif _pause.is_set() or "paused" in outcome:
        _finalize(
            "paused_rate_limited",
            (f"Paused — {_pause_reason}" if _pause_reason else
             "Paused — rate-limited for too long (Claude plan or news sources). "
             "Re-run later to resume where it left off."),
        )
    else:
        _finalize("done", _done_message())


def _run_ticker(db, tr: TickerRun) -> None:
    """fetch -> analyze (until drained) -> deep-dive, with quota backoff. A
    per-ticker provider failure is recorded and the sweep moves on; only a stop
    or a quota pause aborts the whole run (and, in the worker, unexpected
    errors on MAX_UNEXPECTED_ERRORS tickers)."""
    try:
        _stage(tr, "fetch")
        counts = _with_retry(lambda: news.aggregate(db, tr.ticker), tr)
        _record(
            tr,
            found=counts["found"],
            added=counts["added"],
            fetched=counts.get("fetched", 0),
            fetch_failed=counts.get("fetch_failed", 0),
        )

        _stage(tr, "analyze")
        # Stand down before the owner's plan runs out. Checked per ticker; the
        # meter reading is at most a minute old (claude_cli.GUARD_TTL_SECONDS).
        _with_retry(lambda: llm_providers.check_budget(db), tr)
        while True:  # analyze caps at 10/run; loop until nothing's left to rate
            if _stop.is_set():
                raise _StopSweep
            res = _with_retry(lambda: news.analyze(db, tr.ticker), tr)
            _record(tr, analyzed=tr.analyzed + res["analyzed"])
            if res["remaining"] == 0 or res["analyzed"] == 0:
                break

        if not _has_articles(db, tr.ticker):
            _stage(tr, "done")  # no news found at all — nothing to dive
            return
        if not _new_articles_since_last_brief(db, tr.ticker):
            # Nothing new since the last brief — skip the heaviest call.
            _record(tr, deep_dive_skipped=True)
            _stage(tr, "done")
            return

        _stage(tr, "deep_dive")
        _with_retry(lambda: llm_providers.check_budget(db), tr)
        _with_retry(lambda: news.deep_dive(db, tr.ticker), tr)
        _record(tr, brief_written=True)
        _stage(tr, "done")
    except (_StopSweep, _PauseSweep):
        raise
    except llm_providers.ProviderError as exc:
        db.rollback()
        _record(tr, error=str(exc))
        _stage(tr, "error")
    except ValueError as exc:  # e.g. a deep-dive with nothing stored
        db.rollback()
        _record(tr, error=str(exc))
        _stage(tr, "error")


def _with_retry(call: Callable[[], T], tr: TickerRun) -> T:
    """Run ``call`` behind the shared throttle; on a 429 extend the shared
    window and retry. Raises _StopSweep if asked to stop, _PauseSweep once the
    run's cumulative throttle budget is exhausted (latched — every worker
    pauses, not just the one that hit the cap)."""
    while True:
        if _stop.is_set():
            raise _StopSweep
        if _pause.is_set():
            raise _PauseSweep
        _wait_for_throttle()
        try:
            result = call()
            _clear_throttle()
            return result
        except llm_providers.RateLimitError as exc:
            _note_rate_limit(tr, exc)


def _note_rate_limit(tr: TickerRun, exc: llm_providers.RateLimitError) -> None:
    """Extend the shared backoff window (doubling, honoring Retry-After), or
    latch the pause once the run has stayed limited past the give-up cap with
    no success anywhere in between."""
    global _pause_reason
    with _lock:
        if exc.retry_after is not None and exc.retry_after > THROTTLE_GIVE_UP_SECONDS:
            # A wait longer than the whole give-up budget (a plan meter that
            # resets in hours): backing off would only burn the budget.
            _pause_reason = _pause_reason or str(exc)
            _pause.set()
            raise _PauseSweep from exc
        if _throttle.total >= THROTTLE_GIVE_UP_SECONDS:
            _pause.set()  # latched: the first give-up pauses every worker
            raise _PauseSweep from exc
        nap = exc.retry_after if exc.retry_after else _throttle.delay
        nap = max(1.0, min(nap, THROTTLE_MAX_SLEEP_SECONDS))
        now = time.monotonic()
        new_until = max(_throttle.until, now + nap)
        # Count only the wall-clock ADVANCE of the window: concurrent 429s
        # landing inside the same window barely move the give-up budget.
        _throttle.total += max(0.0, new_until - max(_throttle.until, now))
        _throttle.until = new_until
        _throttle.delay = min(_throttle.delay * 2, THROTTLE_MAX_SLEEP_SECONDS)
        _state.throttled_until = (
            datetime.now(timezone.utc) + timedelta(seconds=new_until - now)
        ).isoformat()
        _state.message = f"Rate-limited on {tr.ticker} — backing off {int(nap)}s."


def _wait_for_throttle() -> None:
    """Serve the shared backoff window before calling. Single-shot for
    EXTENSIONS: sleep at most the window observed now; if a peer extends it
    mid-sleep we eat one extra 429 and re-enter the backoff. A peer's success
    clearing the window, however, wakes the nap early (see _interruptible_sleep)
    — quota is evidently flowing again, so there is nothing left to wait out."""
    if _pause.is_set():
        raise _PauseSweep
    with _lock:
        remaining = _throttle.until - time.monotonic()
    if remaining <= 0:
        return
    if not _interruptible_sleep(remaining):
        raise _StopSweep


def _interruptible_sleep(seconds: float) -> bool:
    """Backoff nap: sleep up to ``seconds``, waking early — returning False if
    asked to stop, True once the time has passed OR as soon as the shared
    throttle window no longer reaches into the future (a peer's success called
    _clear_throttle, or shortened it below now), re-checked under the lock at
    each step so sleepers don't idle out a backoff that no longer exists."""
    deadline = time.monotonic() + seconds
    while True:
        now = time.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            return True
        if _stop.is_set():
            return False
        with _lock:
            if _throttle.until <= now:  # cleared/shortened mid-nap: wake early
                return True
        time.sleep(min(_SLEEP_STEP_SECONDS, remaining))


# ---------- state mutation (all under the lock) ----------


def _init_state(
    tickers: list[str], model: str, think: str, workers: int = 1
) -> None:
    global _state, _throttle, _pause_reason
    with _lock:
        _pause_reason = None
        _state = SweepState(
            running=True,
            state="running",
            started_at=_now_iso(),
            model=model,
            think=think,
            total=len(tickers),
            workers=workers,
            tickers=[TickerRun(ticker=t) for t in tickers],
        )
        _throttle = _Throttle()  # fresh shared backoff per run
    _pause.clear()


def _stage(tr: TickerRun, stage: str) -> None:
    """Per-ticker stage is the truth (the UI chips render from tickers[]);
    the singular current_ticker/current_stage are last-write-wins cosmetics
    once more than one worker is in flight."""
    with _lock:
        tr.stage = stage
        _state.current_ticker = tr.ticker
        _state.current_stage = stage


def _record(tr: TickerRun, **fields) -> None:
    """Update a ticker's progress fields under the lock — snapshot() reads them
    under the same lock via asdict, so writes must take it too."""
    with _lock:
        for key, value in fields.items():
            setattr(tr, key, value)


def _bump_completed() -> None:
    with _lock:
        _state.completed += 1


def _clear_throttle() -> None:
    """Any success clears the whole shared window — quota is evidently flowing
    again, so the delay ladder and the give-up budget reset too."""
    global _throttle
    with _lock:
        _throttle = _Throttle()
        _state.throttled_until = None
        # Drop the stale "Rate-limited on X — backing off Ns." line; otherwise
        # it lingers under an advancing progress bar for the rest of the sweep.
        _state.message = None


def _finalize(state: str, message: str) -> None:
    global _gate_held
    with _lock:
        _state.running = False
        _state.state = state
        _state.finished_at = _now_iso()
        _state.current_ticker = None
        _state.current_stage = None
        _state.throttled_until = None
        _state.message = message
        # A ticker abandoned mid-stage must not keep wearing its live badge:
        # a stopped run's snapshot otherwise shows "analyzing" forever, which
        # reads as a sweep still running with no Stop button to press. The
        # badge must tell THIS run's ending — "■ stopped" under a "Paused —
        # quota" banner (or after a crash) is two stories about one run.
        abandoned = {"stopped": "stopped", "paused_rate_limited": "paused"}.get(
            state, "error"
        )
        for tr in _state.tickers:
            if tr.stage in ("fetch", "analyze", "deep_dive"):
                tr.stage = abandoned
        # Capture-and-clear the handoff flag inside the lock so a back-to-back
        # start() can't race the release (dropping the gate, or a spurious 409).
        release_gate = _gate_held
        _gate_held = False
    if release_gate:  # standalone sweeps hold the global LLM gate
        llm_gate.release(GATE_OWNER)


# A page fetch that fails still yields an article from the search snippet, so a
# total web_fetch outage never shows up as an error — the sweep just silently
# starts producing thin, snippet-only articles. These bounds turn that into a
# loud one. Baseline on 2026-07-24 was ~10% failures over ~170 attempts/day, so
# half of a double-digit sample failing is unambiguous, not a bad-news-day.
FETCH_ALARM_MIN_ATTEMPTS = 10
FETCH_ALARM_RATIO = 0.5


def _done_message() -> str:
    with _lock:
        briefs = sum(1 for t in _state.tickers if t.brief_written)
        errors = sum(1 for t in _state.tickers if t.stage == "error")
        total = _state.total
        fetched = sum(t.fetched for t in _state.tickers)
        fetch_failed = sum(t.fetch_failed for t in _state.tickers)
    msg = (
        f"Done — swept {total} ticker{'s' if total != 1 else ''}, "
        f"wrote {briefs} brief{'s' if briefs != 1 else ''}."
    )
    if errors:
        msg += f" {errors} had errors."
    if fetched >= FETCH_ALARM_MIN_ATTEMPTS and fetch_failed / fetched >= FETCH_ALARM_RATIO:
        pct = round(100 * fetch_failed / fetched)
        # ERROR, not warning: the articles that got written are snippet-only, so
        # every downstream lens (sentiment, deep-dive, mood) is reasoning on
        # thin content without anything else signalling it.
        log.error(
            "news sweep: %d/%d page fetches failed (%d%%) — well above the ~10%% "
            "baseline. Articles this sweep are snippet-only, so analysis quality "
            "is degraded. Check the provider's web_fetch endpoint.",
            fetch_failed, fetched, pct,
        )
        msg += f" ⚠️ {pct}% of page fetches failed — articles are snippet-only."
    return msg


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
