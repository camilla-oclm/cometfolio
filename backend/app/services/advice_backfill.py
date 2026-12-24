"""Background runner for the scorecard's one-time extraction backfill.

The backlog is dozens of stored reports × one small LLM call each — a
multi-minute job. Run synchronously it died with the client connection (a
phone backgrounding mid-request killed the fetch while uvicorn kept the
batch running with the LLM gate held): the user came back to a 409 from an
invisible owner and counts that moved "by themselves" as orphaned batches
finished. So the backfill now runs like the sweep and the One Button: a
daemon thread holds the gate for the whole run, progress lives in memory
for the UI to poll, and a stop flag is checked between reports. Extraction
stays per-report committed and idempotent — a stop, an error or a restart
keeps everything done so far, and a re-run continues where it left off.

In-memory like the sweep status: single local user, one uvicorn worker; a
backend restart clears the status but never the extracted calls.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import select

from app.database import SessionLocal
from app.models import AdvisorReport
from app.services import advice, llm_gate, llm_providers

log = logging.getLogger(__name__)

GATE_OWNER = "the scorecard backfill"


@dataclass
class BackfillState:
    """Whole-run progress, serialized as-is to the status endpoint."""

    running: bool = False
    state: str = "idle"  # idle | running | done | stopped | error
    total: int = 0  # reports planned for this run
    done: int = 0  # reports extracted so far this run
    new_calls: int = 0
    remaining_unextracted: int = 0  # global backlog, live-updated as the run goes
    message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


_lock = threading.Lock()
_stop = threading.Event()
_state = BackfillState()


# ---------- public surface ----------


def snapshot() -> dict:
    """A copy of the current progress, safe to serialize after unlock.

    ``stop_requested`` comes from the stop Event rather than the state so a
    reloaded page still sees that a stop is pending mid-report.
    """
    with _lock:
        data = asdict(_state)
        data["stop_requested"] = _stop.is_set()
        return data


def is_running() -> bool:
    with _lock:
        return _state.running


def request_stop() -> bool:
    """Ask a running backfill to stop after the in-flight report. False if idle."""
    with _lock:
        if not _state.running:
            return False
    _stop.set()
    return True


def start(limit: int | None = None) -> dict:
    """Validate and launch the backfill in a daemon thread, returning the
    status snapshot immediately (the UI polls from there).

    ``limit`` caps how many reports this run may process — the API's knob
    for a bounded paid-quota run; None means the whole backlog. With
    nothing awaiting extraction the call is a no-op that never touches the
    LLM gate.

    Raises GateBusy if a backfill — or any other LLM task — is already in
    flight, ProviderError if the LLM integration isn't ready.
    """
    with _lock:
        if _state.running:
            raise llm_gate.GateBusy(
                "The scorecard backfill is already running — its progress "
                "updates as reports finish."
            )
        _state.running = True  # reserve atomically with the check (no TOCTOU)
    got_gate = False
    try:
        with SessionLocal() as db:
            remaining = advice.remaining_unextracted(db)
            if remaining:
                llm_providers.require_llm(db)  # fail fast, not per report
        if not remaining:
            with _lock:
                _state.running = False
                _state.remaining_unextracted = 0
            return snapshot()
        llm_gate.acquire(GATE_OWNER)
        got_gate = True
        # Launch inside the guard: a Thread.start() failure (the OS refusing
        # a new thread under resource pressure) must roll back the gate and
        # the running reservation too, or every LLM route wedges on 409
        # until the backend restarts.
        _stop.clear()
        _init_state(
            total=min(limit, remaining) if limit else remaining,
            remaining=remaining,
        )
        threading.Thread(
            target=_run_thread, name="advice-backfill", daemon=True
        ).start()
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
        log.exception("scorecard backfill crashed")
        _finalize("error", "The backfill crashed unexpectedly — check the server logs.")
    finally:
        llm_gate.release(GATE_OWNER)


def _process(session_factory: Callable[[], object] = SessionLocal) -> None:
    """Extract oldest-first, one report per fresh session, until the planned
    count is done or the backlog empties. Assumes ``_init_state`` ran."""
    while True:
        with _lock:
            done, total = _state.done, _state.total
        if done >= total:
            break
        if _stop.is_set():
            _sync_alerts(session_factory)
            _finalize(
                "stopped",
                f"Stopped — progress kept ({done} of {total} extracted this run).",
            )
            return
        try:
            with session_factory() as db:  # type: ignore[union-attr]
                report = db.scalars(
                    select(AdvisorReport)
                    .where(AdvisorReport.calls_extracted_at.is_(None))
                    .order_by(AdvisorReport.id)
                    .limit(1)
                ).first()
                if report is None:
                    break  # backlog emptied early (auto-extraction elsewhere)
                calls = advice.extract_for_report(db, report)
        except llm_providers.ProviderError as exc:
            _sync_alerts(session_factory)
            _finalize(
                "error",
                f"Stopped on an error after {done} of {total} — progress was "
                f"kept, run it again to continue. ({exc})",
            )
            return
        with _lock:
            _state.done += 1
            _state.new_calls += calls
            _state.remaining_unextracted = max(0, _state.remaining_unextracted - 1)
    with _lock:
        done, new_calls = _state.done, _state.new_calls
    _sync_alerts(session_factory)
    _finalize(
        "done",
        f"Extracted {done} report{'s' if done != 1 else ''} — "
        f"{new_calls} new call{'s' if new_calls != 1 else ''}.",
    )


def _sync_alerts(session_factory: Callable[[], object]) -> None:
    """Bring the anchor-level alerts in line with the record the run just
    changed — once per run, never per report (the scorecard read behind it
    refreshes closes). Best-effort: a failure is logged, the run's own
    outcome stands."""
    try:
        with session_factory() as db:  # type: ignore[union-attr]
            advice.sync_level_alerts(db)
    except Exception:
        log.exception("anchor-level alert sync failed after the backfill")


# ---------- state mutation ----------


def _init_state(total: int, remaining: int) -> None:
    global _state
    with _lock:
        _state = BackfillState(
            running=True,
            state="running",
            started_at=_now_iso(),
            total=total,
            remaining_unextracted=remaining,
        )


def _finalize(state: str, message: str) -> None:
    with _lock:
        _state.running = False
        _state.state = state
        _state.finished_at = _now_iso()
        _state.message = message


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
