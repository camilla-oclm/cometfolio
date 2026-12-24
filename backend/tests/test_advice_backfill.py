"""Tests for the scorecard backfill background job (services/advice_backfill).

Extraction itself is covered in test_advice.py, so here the LLM call is
stubbed and the focus is the runner: draining oldest-first, the limit cap,
stopping between reports, errors that keep progress, gate hygiene on every
start() exit path, and the router mapping. Like the sweep tests, _process is
driven synchronously (no real thread) against an in-memory database — except
one bounded end-to-end start() to cover the thread's release-on-exit."""
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import AdvisorReport, Setting, WatchlistItem
from app.schemas import ExtractCallsRequest
from app.services import advice_backfill, llm_gate, llm_providers, market_data


@pytest.fixture
def factory():
    """A sessionmaker over one shared in-memory DB (StaticPool keeps the same
    connection across the runner's per-report sessions)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _reset():
    """Fresh module state per test (the runner keeps progress in globals)."""

    def clear():
        advice_backfill._stop.clear()
        advice_backfill._state = advice_backfill.BackfillState()
        llm_gate._owner = None

    clear()
    yield
    clear()


@pytest.fixture
def stub_extract(monkeypatch):
    """Queue-driven llm_providers.chat stub. Entries are the answer string,
    an exception to raise, or a callable returning the answer (used to flip
    the stop flag mid-run)."""
    state = {"answers": [], "seen": []}

    def fake_chat(db, model, system, user, schema=None, **kwargs):
        state["seen"].append(user)
        answer = state["answers"].pop(0)
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def fake_chat_full(db, model, system, user, schema=None, **kwargs):
        return llm_providers.ChatResult(
            content=fake_chat(db, model, system, user, schema=schema, **kwargs),
            done_reason="stop",
        )

    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    monkeypatch.setattr(llm_providers, "chat_full", fake_chat_full)
    monkeypatch.setattr(
        market_data, "get_close_series", lambda tickers, start: pd.DataFrame()
    )
    # Storing a call may look its company name up — keep that offline too.
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})
    return state


def seed_reports(factory, n: int) -> None:
    with factory() as db:
        # ONE_CALL buys AAA — buys survive extraction only for held or
        # watchlisted names since the unlisted-buy guard.
        db.add(WatchlistItem(ticker="AAA"))
        for i in range(1, n + 1):
            db.add(
                AdvisorReport(
                    # A sizing kind — review is NON_COMMITTING since the
                    # one-voice split and would drain without extracting.
                    kind="moves",
                    created_at=datetime.now(timezone.utc) - timedelta(days=n - i),
                    model="m",
                    digest="d",
                    # The extractor reads only the bottom-line text ("r{i}").
                    content=f"## Bottom line\nr{i}",
                )
            )
        db.commit()


def enable_llm(factory) -> None:
    with factory() as db:
        db.add(Setting(key="llm_enabled", value="1"))
        db.commit()


def stamped_contents(factory) -> set[str]:
    """The stamped reports, identified by their bottom-line text."""
    with factory() as db:
        return {
            r.content.rsplit("\n", 1)[-1]
            for r in db.query(AdvisorReport)
            .filter(AdvisorReport.calls_extracted_at.isnot(None))
            .all()
        }


NO_CALLS = '{"calls": []}'
ONE_CALL = '{"calls": [{"ticker": "AAA", "action": "buy", "size": "", "rationale": "x"}]}'


# ---------- the run loop ----------


def test_process_drains_backlog_oldest_first(factory, stub_extract):
    seed_reports(factory, 3)
    # r3 re-affirms r1's still-open AAA buy, so it FOLDS — 1 new call, not 2.
    stub_extract["answers"] = [ONE_CALL, NO_CALLS, ONE_CALL]
    advice_backfill._init_state(total=3, remaining=3)

    advice_backfill._process(factory)

    # oldest first; the extractor input carries a "Report dated …" prefix
    assert [u.rsplit("\n", 1)[-1] for u in stub_extract["seen"]] == ["r1", "r2", "r3"]
    snap = advice_backfill.snapshot()
    assert snap["running"] is False and snap["state"] == "done"
    assert snap["done"] == 3 and snap["new_calls"] == 1
    assert snap["remaining_unextracted"] == 0
    assert snap["message"] == "Extracted 3 reports — 1 new call."
    assert stamped_contents(factory) == {"r1", "r2", "r3"}


def test_limit_caps_the_run(factory, stub_extract):
    seed_reports(factory, 3)
    stub_extract["answers"] = [NO_CALLS, NO_CALLS]
    advice_backfill._init_state(total=2, remaining=3)  # start(limit=2) shape

    advice_backfill._process(factory)

    snap = advice_backfill.snapshot()
    assert snap["state"] == "done" and snap["done"] == 2
    assert snap["remaining_unextracted"] == 1
    assert stamped_contents(factory) == {"r1", "r2"}


def test_backlog_emptying_early_still_finishes_done(factory, stub_extract):
    """Auto-extraction elsewhere can drain reports mid-run — the loop ends
    "done" with the real counts instead of spinning on a missing report."""
    seed_reports(factory, 2)
    stub_extract["answers"] = [NO_CALLS, NO_CALLS]
    advice_backfill._init_state(total=5, remaining=5)

    advice_backfill._process(factory)

    snap = advice_backfill.snapshot()
    assert snap["state"] == "done" and snap["done"] == 2


def test_stop_between_reports_keeps_progress(factory, stub_extract):
    seed_reports(factory, 2)

    def stop_then_answer():
        advice_backfill._stop.set()
        return NO_CALLS

    stub_extract["answers"] = [stop_then_answer]
    advice_backfill._init_state(total=2, remaining=2)

    advice_backfill._process(factory)

    snap = advice_backfill.snapshot()
    assert snap["state"] == "stopped" and snap["done"] == 1
    assert "1 of 2" in snap["message"]
    assert stamped_contents(factory) == {"r1"}  # the second was never started


def test_provider_error_keeps_progress(factory, stub_extract):
    """A mid-run failure (RateLimitError included — it subclasses
    ProviderError) lands "error" with everything before it committed."""
    seed_reports(factory, 2)
    stub_extract["answers"] = [
        NO_CALLS,
        llm_providers.RateLimitError("quota exhausted"),
    ]
    advice_backfill._init_state(total=2, remaining=2)

    advice_backfill._process(factory)

    snap = advice_backfill.snapshot()
    assert snap["state"] == "error" and snap["done"] == 1
    assert snap["remaining_unextracted"] == 1
    assert "1 of 2" in snap["message"] and "quota exhausted" in snap["message"]
    assert stamped_contents(factory) == {"r1"}


# ---------- start(): gate hygiene on every exit path ----------


def test_start_with_no_backlog_is_a_noop(factory, monkeypatch):
    monkeypatch.setattr(advice_backfill, "SessionLocal", factory)

    snap = advice_backfill.start()

    assert snap["running"] is False and snap["state"] == "idle"
    assert snap["remaining_unextracted"] == 0
    assert llm_gate.current() is None  # the gate was never touched


def test_start_rejects_a_double_start():
    advice_backfill._state.running = True
    with pytest.raises(llm_gate.GateBusy, match="already running"):
        advice_backfill.start()


def test_start_rolls_back_when_another_task_holds_the_gate(factory, monkeypatch):
    monkeypatch.setattr(advice_backfill, "SessionLocal", factory)
    seed_reports(factory, 1)
    enable_llm(factory)
    llm_gate.acquire("a news sweep")

    with pytest.raises(llm_gate.GateBusy, match="a news sweep"):
        advice_backfill.start()

    assert advice_backfill.is_running() is False  # reservation rolled back
    assert llm_gate.current() == "a news sweep"  # the holder kept its gate


def test_start_requires_the_llm_key(factory, monkeypatch):
    monkeypatch.setattr(advice_backfill, "SessionLocal", factory)
    seed_reports(factory, 1)  # backlog exists, integration doesn't

    with pytest.raises(llm_providers.ProviderError):
        advice_backfill.start()

    assert advice_backfill.is_running() is False
    assert llm_gate.current() is None


def test_start_runs_to_completion_and_releases_the_gate(
    factory, stub_extract, monkeypatch
):
    """The one real-thread test: start() takes the gate, the worker drains the
    backlog, and the finally-release frees the gate whatever happened."""
    monkeypatch.setattr(advice_backfill, "SessionLocal", factory)
    seed_reports(factory, 2)
    enable_llm(factory)
    stub_extract["answers"] = [ONE_CALL, NO_CALLS]

    snap = advice_backfill.start()
    assert snap["running"] is True and snap["total"] == 2
    assert llm_gate.current() == advice_backfill.GATE_OWNER

    deadline = time.monotonic() + 5
    while advice_backfill.is_running() and time.monotonic() < deadline:
        time.sleep(0.01)

    snap = advice_backfill.snapshot()
    assert snap["running"] is False and snap["state"] == "done"
    assert snap["done"] == 2 and snap["new_calls"] == 1
    assert llm_gate.current() is None
    assert stamped_contents(factory) == {"r1", "r2"}


def test_start_respects_the_limit_cap(factory, stub_extract, monkeypatch):
    monkeypatch.setattr(advice_backfill, "SessionLocal", factory)
    seed_reports(factory, 3)
    enable_llm(factory)
    stub_extract["answers"] = [NO_CALLS]

    snap = advice_backfill.start(limit=1)
    assert snap["total"] == 1 and snap["remaining_unextracted"] == 3

    deadline = time.monotonic() + 5
    while advice_backfill.is_running() and time.monotonic() < deadline:
        time.sleep(0.01)

    snap = advice_backfill.snapshot()
    assert snap["state"] == "done" and snap["done"] == 1
    assert snap["remaining_unextracted"] == 2
    assert llm_gate.current() is None


# ---------- router mapping ----------


def test_router_maps_start_errors(monkeypatch):
    from app.routers.advisor import extract_calls

    def busy(limit=None):
        raise llm_gate.GateBusy("Another LLM task is running (a news sweep)")

    monkeypatch.setattr(advice_backfill, "start", busy)
    with pytest.raises(HTTPException) as exc:
        extract_calls(None)
    assert exc.value.status_code == 409

    def not_ready(limit=None):
        raise llm_providers.ProviderError("AI analysis is disabled")

    monkeypatch.setattr(advice_backfill, "start", not_ready)
    with pytest.raises(HTTPException) as exc:
        extract_calls(None)
    assert exc.value.status_code == 503


def test_router_passes_the_limit_through(monkeypatch):
    from app.routers.advisor import extract_calls

    seen = {}

    def fake_start(limit=None):
        seen["limit"] = limit
        return advice_backfill.snapshot()

    monkeypatch.setattr(advice_backfill, "start", fake_start)
    extract_calls(ExtractCallsRequest(limit=7))
    assert seen["limit"] == 7
    extract_calls(None)  # no body -> the whole backlog
    assert seen["limit"] is None


def test_router_status_and_stop_return_snapshot():
    from app.routers.advisor import extract_status, stop_extract

    advice_backfill._state = advice_backfill.BackfillState(
        running=True, state="running", total=5, done=2
    )
    snap = extract_status()
    assert snap["running"] is True and snap["done"] == 2
    assert snap["stop_requested"] is False

    snap = stop_extract()
    assert snap["stop_requested"] is True  # request_stop landed on the Event
