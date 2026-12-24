"""The "One Button": run every LLM integration in dependency order as one
long-running background job — news sweep (incl. MARKET) -> daily brief ->
discovery scan -> the three advisor lenses (review, moves, journal).

Ordering is the whole point: the model interprets stored data, so gathering
runs before interpreting. The sweep populates the news/sentiment everything
downstream reads; the brief writes the morning digest from the fresh
material; discovery traces the fresh MARKET narrative into deeply
researched candidate names for the investor's own promote-or-dismiss
decision in the app (the pool never reaches a lens digest — a candidate
enters the moves universe only once promoted onto the watchlist); the
lenses then read digests built from the stored data.

RUN-WHEN-CHANGED: the brief, discovery and lens steps are skip-aware. The
brief skips only while today's is under ``BRIEF_REFRESH_HOURS`` old (an
older one is rewritten — same-day replacement, the brief is unique per
date); discovery sits out ``DISCOVERY_COOLDOWN_HOURS`` after any successful
scan — a WEEK since the 2026-09-06 review (decision D4: the daily scan
produced three names a day of which nine in ten were dismissed "not now";
the funnel now runs weekly out of the daily chain, and the Advisor page's
Scan button runs it any time; a failed scan burns no cooldown, so the next
press retries); each lens consults ``advisor.material_change`` and skips —
visibly, with the reason in its ``detail``, at zero LLM spend — on a
same-day re-press with nothing material and on a weekend after Friday's
report (decision D1: once per MARKET day plus triggers; a trade, a dispute,
a note, a flip, a big move still wake a lens on any day), since a new
market day is material by itself (the journal waits out its quarter). The
manual per-lens, brief and discovery endpoints never skip: an explicit
press always generates (the Advisor page asks first when nothing changed).

STAGE ORDER IS STRICT and the run holds the global ``llm_gate`` exclusively
for its whole duration — one pipeline at a time, app-wide, always. Within
that one run, ``workers`` (1..8; the routes default to 8) sets the internal
width: at 1× everything is strictly one model call at a time; wider, the
sweep fans out over tickers and the lenses use a small pool — with one carve-out: the review
always completes BEFORE moves starts, at any width, because the moves digest
embeds the review's latest verdict and must answer its disputes (pooling
them made moves answer the previous run's review). The Claude plan has no
cap on parallel calls, only usage meters, so width only changes how fast
the same allowance is spent. The discovery scan deliberately stays 1× — its per-stage loop reads settings through the shared
DB session on every provider call, so fanning it out needs per-worker
sessions for a modest win (future work if ever worth it).

A failed step is recorded and skipped over rather than aborting the run —
every later step still works on stored (staler) data, which beats losing a
multi-minute chain to one flaky stage. Only an explicit stop ends the run
early: between steps always, and a stopped sweep (ours or the News page's
Stop button — same sweep) stops the whole chain. There is no 429 backoff
outside the sweep (the sweep has its own): with quota exhausted, retrying
the heaviest calls would stall the run for nothing, so the step just fails
and the run finishes ``done_with_warnings``.

When a run ends by itself, one Discord message says how (``_notice``), with
the alerts' webhook and switch. It is sent after the gate is released, so a
slow webhook holds nothing up. A run the investor stopped sends none.

Progress lives in memory exactly like the news sweep (single local user, one
uvicorn worker); a restart loses live status but finished work is already
persisted as articles, briefs, candidates and reports.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Callable

from app.database import SessionLocal
from app.models import Setting
from app.services import advisor, daily_brief, discovery, llm_gate, news_sweep, notify

log = logging.getLogger(__name__)

GATE_OWNER = "the One Button run"
POLL_SECONDS = 1.0  # cadence for watching the sweep's own status
BRIEF_REFRESH_HOURS = 4  # today's brief older than this is rewritten, not kept
DISCOVERY_COOLDOWN_HOURS = 24 * 7  # one scan per WEEK in the chain (D4); manual any time

STEP_ORDER = ["sweep", "brief", "discovery", "review", "moves", "journal"]
STEP_LABELS = {
    "sweep": "News sweep",
    "brief": "Daily brief",
    "discovery": "Discovery scan",
    "review": "Review",
    "moves": "Moves",
    "journal": "Journal",
}


class StepSkipped(Exception):
    """A skip-aware step found nothing to do — recorded as skipped with its
    reason in ``detail``, zero LLM spend. Distinct from the stop path, whose
    skipped steps carry no detail."""


@dataclass
class StepRun:
    """Per-step progress within a run."""

    key: str
    label: str
    status: str = "pending"  # pending | running | done | error | skipped
    # Human summary on success — or, on a skip-aware step, the skip reason
    # ("Nothing material since …", "Quarterly letter - next due …"); the
    # stop path leaves it None.
    detail: str | None = None
    error: str | None = None


@dataclass
class RunState:
    """Whole-run progress, serialized as-is to the status endpoint."""

    running: bool = False
    # idle | running | done | done_with_warnings | stopped | error
    state: str = "idle"
    started_at: str | None = None
    finished_at: str | None = None
    current_step: str | None = None
    message: str | None = None
    workers: int = 1  # internal width: 1 = strict single-call, up to 3
    steps: list[StepRun] = field(default_factory=list)
    # Sweep sub-progress, proxied from news_sweep while that step runs.
    sweep_completed: int = 0
    sweep_total: int = 0
    sweep_ticker: str | None = None  # joined in-flight tickers ("A, B, C")


_lock = threading.Lock()
_stop = threading.Event()
_state = RunState()
# The session factory the current run was started with — persistence writes
# through it so tests driving _process() with an in-memory DB never touch
# the real one.
_run_factory: Callable[[], object] | None = None


# ---------- public surface ----------


def snapshot() -> dict:
    """A deep copy of the current progress, safe to serialize after unlock.

    ``stop_requested`` comes from the module's stop Event rather than
    RunState: a stop can take minutes to land (the in-flight step must
    finish), and sourcing it here lets a reloaded page see that a stop is
    already pending instead of showing a plain running state.
    """
    with _lock:
        data = asdict(_state)
        data["stop_requested"] = _stop.is_set()
        return data


def is_running() -> bool:
    with _lock:
        return _state.running


def request_stop() -> bool:
    """Ask a running chain to stop after the current step. False if idle."""
    with _lock:
        if not _state.running:
            return False
        in_sweep = _state.current_step == "sweep"
    _stop.set()
    if in_sweep:
        news_sweep.request_stop()
    return True


def start(workers: int = 1) -> dict:
    """Validate and launch the chain in a daemon thread.

    ``workers`` (clamped 1..WORKERS_MAX) is the internal width — see the
    module docstring; 1, the default, is strict one-call-at-a-time.

    Raises RuntimeError if a run — or any other LLM task — is already in
    flight, ProviderError if news search or the AI features aren't ready.
    """
    workers = max(1, min(news_sweep.WORKERS_MAX, int(workers)))
    with _lock:
        if _state.running:
            raise llm_gate.GateBusy("A One Button run is already in progress.")
        _state.running = True  # reserve atomically with the check (no TOCTOU)
    got_gate = False
    try:
        llm_gate.acquire(GATE_OWNER)
        got_gate = True
        with SessionLocal() as db:
            # The sweep's gate is the strictest in the app (key + web search
            # + LLM enabled); discovery needs the same pair, the brief and
            # the lenses a subset, so this one check covers every step.
            # Deliberate reuse of the private helper — the sweep tests
            # already treat it as a stable seam.
            news_sweep._require_integrations(db)
        # Launch inside the guard: if the OS refuses a new thread under resource
        # pressure, Thread.start() raises and we must roll back the gate and the
        # running reservation too — otherwise every LLM route wedges on 409 until
        # the backend restarts.
        _stop.clear()
        _init_state(workers)
        threading.Thread(target=_run_thread, name="one-button", daemon=True).start()
    except Exception:
        if got_gate:
            llm_gate.release(GATE_OWNER)
        with _lock:  # release the reservation — the thread never launched
            _state.running = False
        raise
    return snapshot()


# ---------- the run loop ----------


def _run_thread() -> None:
    try:
        _process(SessionLocal)
    except Exception:  # never leave the running flag stuck on an unexpected crash
        log.exception("one button run crashed")
        _finalize("error", "The run crashed unexpectedly — check the server logs.")
    finally:
        ended = snapshot()  # before the release: a new run would replace it
        llm_gate.release(GATE_OWNER)
    _announce(ended)


def _process(session_factory: Callable[[], object] = SessionLocal) -> None:
    """Walk the stages in strict order: sweep, then brief, then discovery,
    then the lenses — review always first and to completion (moves depends
    on its verdict), the rest sequentially at width 1 or through a small
    pool otherwise. Assumes ``_state`` was initialized by ``start()``."""
    global _run_factory
    _run_factory = session_factory  # first thing: the crash path persists too
    # sweep, brief, discovery — always strictly ordered
    for step in _state.steps[:3]:
        if _stop.is_set():
            _skip_remaining("Stopped — remaining steps skipped.")
            return
        if step.key == "sweep":
            if _run_sweep(step):  # True = the sweep was stopped
                _skip_remaining(
                    "Stopped during the news sweep — remaining steps skipped."
                )
                return
        elif step.key == "brief":
            _run_db_step(step, _brief_step, session_factory)
        else:
            _run_db_step(step, _discovery_step, session_factory)
    lenses = _state.steps[3:]
    with _lock:
        width = min(_state.workers, len(lenses))
    if width <= 1:
        for step in lenses:
            if _stop.is_set():
                _skip_remaining("Stopped — remaining steps skipped.")
                return
            _run_db_step(
                step, lambda db, kind=step.key: _lens_step(db, kind), session_factory
            )
        _finalize_done()
        return
    # Width >1 still honors the one ORDER dependency among the lenses: the
    # moves digest embeds the review's latest verdict and its mandate must
    # answer every dispute, so the review COMPLETES before moves starts.
    # Pooling all three (pre-2026-08-06) made moves answer the PREVIOUS
    # run's review — an off-by-one on the dispute contract. The review runs
    # alone, then the independent rest (moves, journal) share the pool.
    review, rest = lenses[0], lenses[1:]
    if _stop.is_set():
        _skip_remaining("Stopped — remaining steps skipped.")
        return
    _run_db_step(review, lambda db: _lens_step(db, review.key), session_factory)
    if _stop.is_set():
        _skip_remaining("Stopped — remaining steps skipped.")
        return
    _run_lens_pool(rest, session_factory, min(width, len(rest)))


def _run_lens_pool(
    lenses: list[StepRun],
    session_factory: Callable[[], object],
    width: int,
) -> None:
    """The lenses through ``width`` workers. Workers check the stop flag
    before popping, so in-flight lenses land "done" (same rule as 1×) and the
    rest get skipped by the joiner. ``current_step`` becomes last-write-wins
    while several lenses run — the per-step chips are the truth."""
    counter = {"i": 0}

    def worker() -> None:
        while True:
            if _stop.is_set():
                return  # drain; the joiner marks the remaining steps skipped
            with _lock:
                i = counter["i"]
                if i >= len(lenses):
                    return
                counter["i"] = i + 1
                step = lenses[i]
            _run_db_step(
                step, lambda db, kind=step.key: _lens_step(db, kind), session_factory
            )

    threads = [
        threading.Thread(target=worker, name=f"one-button-w{k}", daemon=True)
        for k in range(width)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Only report "stopped" if steps were actually skipped. A stop requested
    # while the last lenses were in flight lets them finish "done", leaving
    # nothing pending — that run completed, same as width 1.
    with _lock:
        pending = any(s.status == "pending" for s in _state.steps)
    if _stop.is_set() and pending:
        _skip_remaining("Stopped — remaining steps skipped.")
    else:
        _finalize_done()


def _run_sweep(step: StepRun) -> bool:
    """Run the sweep step by delegating to the existing background sweep and
    watching its status. Returns True when the whole chain should stop — the
    sweep ended ``stopped`` (our stop forwarded, or the News page's Stop
    button; it is the same sweep either way)."""
    _begin(step)
    kwargs: dict = {"hold_gate": False}  # the run already holds the gate
    with _lock:
        if _state.workers > 1:  # 1×: call surface identical to v1 (test fakes
            kwargs["workers"] = _state.workers  # pin the old signature)
    try:
        news_sweep.start(**kwargs)
    except Exception as exc:
        log.exception("one button: news sweep failed to start")
        _fail(step, str(exc) or exc.__class__.__name__)
        return False
    while True:
        snap = news_sweep.snapshot()  # read first — never while holding our lock
        active = _active_tickers(snap)
        with _lock:
            _state.sweep_completed = snap["completed"]
            _state.sweep_total = snap["total"]
            _state.sweep_ticker = active
        if not snap["running"]:
            break
        if _stop.is_set():
            # Belt and braces: request_stop() only forwards when it observes
            # current_step == "sweep", which can race the step boundary.
            news_sweep.request_stop()
        # A plain sleep, deliberately not stop-interruptible: once asked to
        # stop we still wait for the sweep to wind down its current step.
        time.sleep(POLL_SECONDS)
    with _lock:
        _state.sweep_ticker = None
    message = snap["message"] or snap["state"]
    if snap["state"] == "done":
        _finish(step, message)
        return False
    # error / paused_rate_limited land here too: recorded as a warning, and
    # the chain continues on the news already stored.
    _fail(step, message)
    return snap["state"] == "stopped"


def _run_db_step(
    step: StepRun,
    fn: Callable,
    session_factory: Callable[[], object],
) -> None:
    """One synchronous step on a fresh DB session (mirroring the sweep's
    fresh-session-per-ticker). A StepSkipped is the step declining to run
    (nothing material — zero spend), recorded with its reason. Any failure —
    ProviderError, RateLimitError, ValueError alike — is recorded on the
    step and the chain moves on; the closing session discards whatever the
    failed step left uncommitted."""
    _begin(step)
    try:
        with session_factory() as db:  # type: ignore[union-attr]
            detail = fn(db)
    except StepSkipped as exc:
        log.info("one button: step %s skipped — %s", step.key, exc)
        _skip(step, str(exc))
        return
    except Exception as exc:
        log.exception("one button: step %s failed", step.key)
        _fail(step, str(exc) or exc.__class__.__name__)
        return
    _finish(step, detail)


_ACTIVE_STAGES = {"fetch", "analyze", "deep_dive"}


def _active_tickers(snap: dict) -> str | None:
    """Joined in-flight tickers derived from the per-ticker stages — a plain
    str|None so the wire shape is unchanged ("AAPL, MSFT, NVDA")."""
    active = [t["ticker"] for t in snap["tickers"] if t["stage"] in _ACTIVE_STAGES]
    return ", ".join(active) or None


def _hours_since(stamp: datetime) -> float:
    """Age in hours of a stored timestamp (naive = UTC by convention)."""
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(timezone.utc).replace(tzinfo=None)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - stamp).total_seconds() / 3600


def _discovery_step(db) -> str:
    last = discovery.last_scan_at(db)
    if last is not None and _hours_since(last) < DISCOVERY_COOLDOWN_HOURS:
        age = _hours_since(last)
        ago = f"{age:.1f}h" if age < 48 else f"{age / 24:.1f} days"
        raise StepSkipped(
            f"Last scan was {ago} ago — one scan per week in the chain "
            "(Scan on the Advisor page runs it any time)"
        )
    counts = discovery.run(db)
    queries = counts["queries"]
    return (
        f"Researched {counts['researched']} of {counts['added']} added "
        f"candidate(s) — {counts['proposed']} proposed from {queries} "
        f"quer{'ies' if queries != 1 else 'y'}."
    )


def _brief_step(db) -> str:
    today_brief = daily_brief.by_date(db, date.today())
    if today_brief is not None:
        age = _hours_since(today_brief.created_at)
        if age < BRIEF_REFRESH_HOURS:
            raise StepSkipped(
                f"Today's brief is {age:.1f}h old — rewritten after "
                f"{BRIEF_REFRESH_HOURS}h"
            )
    brief = daily_brief.generate(db)
    return f"Brief for {brief.date.isoformat()} · {brief.model}"


def _lens_step(db, kind: str) -> str:
    reason = advisor.material_change(db, kind)
    if reason is None:
        # The wording is the gate's own (journal cadence, spent flip re-run,
        # or the plain anchor) so the card explains the skip, not just states it.
        raise StepSkipped(advisor.skip_note(db, kind))
    log.info("one button: %s runs — %s", kind, reason)
    report = advisor.generate(db, kind)
    return f"Report #{report.id} · {report.model}"


# ---------- state mutation (all under the lock) ----------


def _init_state(workers: int = 1) -> None:
    global _state
    with _lock:
        _state = RunState(
            running=True,
            state="running",
            started_at=_now_iso(),
            workers=workers,
            steps=[StepRun(key=k, label=STEP_LABELS[k]) for k in STEP_ORDER],
        )


def _begin(step: StepRun) -> None:
    with _lock:
        step.status = "running"
        _state.current_step = step.key


def _finish(step: StepRun, detail: str | None) -> None:
    with _lock:
        step.status = "done"
        step.detail = detail


def _fail(step: StepRun, error: str) -> None:
    with _lock:
        step.status = "error"
        step.error = error


def _skip(step: StepRun, note: str) -> None:
    """A skip-aware step declining to run, with its visible why. (The stop
    path's _skip_remaining leaves detail None — the two stay telling apart.)"""
    with _lock:
        step.status = "skipped"
        step.detail = note


def _skip_remaining(message: str) -> None:
    with _lock:
        for step in _state.steps:
            if step.status == "pending":
                step.status = "skipped"
    _finalize("stopped", message)


# The skip reasons as the run summary words them (2026-09-06 review E11):
# each skipped step's own detail, folded to a short tag, distinct tags
# joined — "2 skipped (nothing material, discovery not due)" instead of
# calling a journal cadence skip "nothing material".
_SKIP_TAGS = (
    ("Nothing material", "nothing material"),
    ("Weekend", "weekend, nothing material"),
    ("Sentiment flips already", "flip re-run spent"),
    ("Quarterly letter", "journal not due"),
    ("Today's brief", "brief still fresh"),
    ("Last scan", "discovery not due"),
)


def _skip_tag(detail: str | None) -> str:
    for head, tag in _SKIP_TAGS:
        if detail and detail.startswith(head):
            return tag
    return "skipped"


def _finalize_done() -> None:
    with _lock:
        failed = sum(1 for s in _state.steps if s.status == "error")
        skipped_steps = [s for s in _state.steps if s.status == "skipped"]
        total = len(_state.steps)
    skipped = len(skipped_steps)
    ran = total - skipped
    tags: list[str] = []
    for step in skipped_steps:
        tag = _skip_tag(step.detail)
        if tag not in tags:
            tags.append(tag)
    skip_note = f", {skipped} skipped ({', '.join(tags)})" if skipped else ""
    if failed:
        _finalize(
            "done_with_warnings",
            f"Done — {failed} of {total} steps failed{skip_note}.",
        )
    elif skipped:
        # Skips are savings, not warnings — the run completed.
        _finalize("done", f"Done — {ran} of {total} steps ran{skip_note}.")
    else:
        _finalize("done", f"Done — all {total} steps completed.")


def _finalize(state: str, message: str) -> None:
    with _lock:
        _state.running = False
        _state.state = state
        _state.finished_at = _now_iso()
        _state.current_step = None
        _state.sweep_ticker = None
        _state.message = message
    _persist_last_run()


# ---------- the Discord notice ----------


def _took(run: dict) -> str:
    """How long the run took: "45 s", "8 min", "1 h 5 min"."""
    start, end = (datetime.fromisoformat(run[k]) for k in ("started_at", "finished_at"))
    seconds = round((end - start).total_seconds())
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(round(seconds / 60), 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _notice(run: dict) -> str | None:
    """The Discord message for a finished run, or None for one the investor
    stopped (they know). It names the failed steps but never quotes their
    errors: an error can carry database values or raw command output, which
    must not leave this machine. The One Button panel shows them."""
    if run["state"] == "stopped":
        return None
    took = _took(run)
    if run["state"] == "error":
        return f"\u274c One Button failed after {took}\n{run['message']}"
    failed = [s["label"] for s in run["steps"] if s["status"] == "error"]
    if not failed:
        summary = run["message"].removeprefix("Done — ")
        return f"\u2705 One Button finished in {took}\n{summary[:1].upper()}{summary[1:]}"
    if any(s["status"] == "done" for s in run["steps"]):
        head = f"\u26a0\ufe0f One Button finished in {took}, but not every step worked"
    else:
        head = f"\u274c One Button failed after {took}"
    return f"{head}\nFailed: {', '.join(failed)}. The One Button panel says why."


def _announce(run: dict) -> None:
    """Send the run's notice when Discord alerts are on with a webhook. Best
    effort: the run is over and saved, so nothing here may raise."""
    try:
        content = _notice(run)
        if content is None:
            return
        with SessionLocal() as db:
            url = notify._webhook(db)
        if url:
            notify.send_notice(url, content)
    except Exception:
        log.exception("one button: the Discord notice failed")


LAST_RUN_KEY = "one_button_last_run"


def _persist_last_run() -> None:
    """Durable "what happened last": the in-memory state dies with the
    process (and this box restarts on every deploy), but the panel should
    still answer "when did it last run, and did everything work?" hours
    later. Every finalize path (done / warnings / stopped / error / crash)
    funnels through here; a storage failure must never break finalizing."""
    with _lock:
        record = {
            "state": _state.state,
            "message": _state.message,
            "started_at": _state.started_at,
            "finished_at": _state.finished_at,
            "workers": _state.workers,
            "steps": [
                {
                    "key": s.key,
                    "label": s.label,
                    "status": s.status,
                    "detail": s.detail[:300] if s.detail else None,
                    "error": s.error[:300] if s.error else None,
                }
                for s in _state.steps
            ],
        }
    factory = _run_factory or SessionLocal
    try:
        with factory() as db:  # type: ignore[union-attr]
            row = db.get(Setting, LAST_RUN_KEY)
            if row is None:
                db.add(Setting(key=LAST_RUN_KEY, value=json.dumps(record)))
            else:
                row.value = json.dumps(record)
            db.commit()
    except Exception:
        log.exception("failed to persist the One Button last-run summary")


def stored_last_run(db) -> dict | None:
    """The persisted outcome of the most recent completed run, or None
    (never ran, or an unreadable record — treated as absent, not an error)."""
    row = db.get(Setting, LAST_RUN_KEY)
    if row is None:
        return None
    try:
        record = json.loads(row.value)
        return record if isinstance(record, dict) and "state" in record else None
    except (ValueError, TypeError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
