"""Tests for the One Button chain (services/orchestrator) and the global LLM
gate (services/llm_gate).

The stage entry points (news_sweep.start / daily_brief.generate /
discovery.run / advisor.generate) are covered by their own test files, so
here they are stubbed and the focus is the chaining: step order, the
run-when-changed skips, continue-on-failure, stop semantics, the start
reservation + gate, and the one-LLM-task-at-a-time guards across every
trigger route. _process is driven synchronously (no real thread) against an
in-memory database.
"""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import schemas
from app.database import Base
from app.models import Setting, WatchlistItem
from app.routers.advisor import generate_report
from app.routers.discovery import run_discovery
from app.routers.news import analyze_news, deep_dive_news, refresh_news, start_sweep
from app.routers.orchestrator import run_status, start_run, stop_run
from app.services import (
    advisor,
    daily_brief,
    discovery,
    llm_gate,
    llm_providers,
    news_sweep,
    notify,
    orchestrator,
)

ALL_STEPS = ["sweep", "brief", "discovery", "review", "moves", "journal"]


@pytest.fixture
def factory():
    """A sessionmaker over one shared in-memory DB (StaticPool keeps the same
    connection across the chain's per-step sessions)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _reset():
    """Fresh module state per test — the chain, the sweep it delegates to,
    and the global gate all keep progress in module globals."""

    def clear():
        orchestrator._stop.clear()
        orchestrator._state = orchestrator.RunState()
        news_sweep._stop.clear()
        news_sweep._pause.clear()
        news_sweep._state = news_sweep.SweepState()
        news_sweep._throttle = news_sweep._Throttle()
        news_sweep._gate_held = False
        llm_gate._owner = None

    clear()
    yield
    clear()


@pytest.fixture
def stages(monkeypatch):
    """Stub the three stage entry points with a recorded call log. The sweep
    fake plants a terminal news_sweep state so the watch loop exits at once;
    tests steer the ending via `sweep_final` / `sweep_message`."""
    state = {
        "calls": [],
        "sweep_final": "done",
        "sweep_message": "Done — swept 3 tickers, wrote 2 briefs.",
    }

    def fake_sweep_start(hold_gate=True, workers=1):
        assert hold_gate is False  # the chain holds the global gate itself
        state["calls"].append("sweep")
        news_sweep._state = news_sweep.SweepState(
            running=False,
            state=state["sweep_final"],
            total=3,
            completed=3 if state["sweep_final"] == "done" else 1,
            current_ticker=None,
            message=state["sweep_message"],
        )
        return news_sweep.snapshot()

    def fake_discovery_run(db):
        state["calls"].append("discovery")
        return {
            "queries": 4,
            "proposed": 6,
            "skipped_known": 1,
            "shortlisted": 3,
            "researched": 3,
            "dropped_invalid": 2,
            "added": 3,
        }

    def fake_brief_generate(db):
        state["calls"].append("brief")
        return SimpleNamespace(date=date(2026, 7, 28), model="minimax-m3")

    def fake_generate(db, kind):
        state["calls"].append(kind)
        return SimpleNamespace(id=7, model="glm-5.2")

    monkeypatch.setattr(news_sweep, "start", fake_sweep_start)
    monkeypatch.setattr(discovery, "run", fake_discovery_run)
    monkeypatch.setattr(daily_brief, "by_date", lambda db, day: None)
    monkeypatch.setattr(daily_brief, "generate", fake_brief_generate)
    monkeypatch.setattr(advisor, "generate", fake_generate)
    # The chain tests exercise chaining, not the skip signal — every lens
    # reports fresh material unless a test overrides this.
    monkeypatch.setattr(advisor, "material_change", lambda db, kind: "fresh material")
    monkeypatch.setattr(orchestrator, "POLL_SECONDS", 0)
    return state


# ---------- the gate itself ----------


def test_gate_single_flight_and_stale_release():
    llm_gate.acquire("a news sweep")
    with pytest.raises(RuntimeError, match="a news sweep"):
        llm_gate.acquire("a discovery scan")
    llm_gate.release("someone else")  # stale releaser -> no-op
    assert llm_gate.current() == "a news sweep"
    llm_gate.release("a news sweep")
    assert llm_gate.current() is None


def test_gate_busy_releases_on_exception():
    with pytest.raises(ValueError):
        with llm_gate.busy("an advisor report"):
            assert llm_gate.current() == "an advisor report"
            raise ValueError("boom")
    assert llm_gate.current() is None


# ---------- the happy path ----------


def test_chain_runs_every_step_in_dependency_order(factory, stages):
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ALL_STEPS  # sweep -> brief -> discovery -> lenses
    snap = orchestrator.snapshot()
    assert snap["state"] == "done" and snap["running"] is False
    assert snap["message"] == "Done — all 6 steps completed."
    assert [s["key"] for s in snap["steps"]] == ALL_STEPS
    assert all(s["status"] == "done" for s in snap["steps"])
    assert snap["sweep_completed"] == snap["sweep_total"] == 3
    by_key = {s["key"]: s for s in snap["steps"]}
    assert "swept 3 tickers" in by_key["sweep"]["detail"]
    assert by_key["brief"]["detail"] == "Brief for 2026-07-28 · minimax-m3"
    assert "Researched 3 of 3 added candidate(s)" in by_key["discovery"]["detail"]
    assert by_key["journal"]["detail"] == "Report #7 · glm-5.2"
    # Validates the wire schema end to end.
    schemas.OrchestratorStatus(**snap)


# ---------- continue-on-failure ----------


def test_failed_step_is_recorded_and_the_chain_continues(factory, stages, monkeypatch):
    def boom(db):
        stages["calls"].append("discovery")
        raise llm_providers.ProviderError("model exploded")

    monkeypatch.setattr(discovery, "run", boom)
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ALL_STEPS  # every lens still ran
    snap = orchestrator.snapshot()
    assert snap["state"] == "done_with_warnings"
    assert snap["message"] == "Done — 1 of 6 steps failed."
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["discovery"]["status"] == "error"
    assert by_key["discovery"]["error"] == "model exploded"
    assert by_key["moves"]["status"] == "done"


def test_paused_rate_limited_sweep_is_a_warning_not_a_stop(factory, stages):
    stages["sweep_final"] = "paused_rate_limited"
    stages["sweep_message"] = "Paused — rate-limited for too long (Claude plan or news sources)."
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ALL_STEPS  # the chain continued on stored news
    snap = orchestrator.snapshot()
    assert snap["state"] == "done_with_warnings"
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["sweep"]["status"] == "error"
    assert "rate-limited" in by_key["sweep"]["error"]


def test_sweep_failing_to_start_is_a_warning_not_a_stop(factory, stages, monkeypatch):
    # A start failure production can actually produce: the integrations were
    # switched off in Settings between chain start and the sweep step.
    def integrations_off(hold_gate=True):
        stages["calls"].append("sweep")
        raise llm_providers.ProviderError(
            "News sentiment is disabled — enable it on the Settings page first."
        )

    monkeypatch.setattr(news_sweep, "start", integrations_off)
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ALL_STEPS
    snap = orchestrator.snapshot()
    assert snap["state"] == "done_with_warnings"
    assert "disabled" in snap["steps"][0]["error"]


# ---------- stop ----------


def test_stop_mid_chain_skips_the_remaining_steps(factory, stages, monkeypatch):
    fake = stages["calls"]
    real_generate = advisor.generate

    def stop_during_review(db, kind):
        result = real_generate(db, kind)
        if kind == "review":
            orchestrator.request_stop()
        return result

    monkeypatch.setattr(advisor, "generate", stop_during_review)
    orchestrator._init_state()
    orchestrator._process(factory)

    assert fake == ["sweep", "brief", "discovery", "review"]
    snap = orchestrator.snapshot()
    assert snap["state"] == "stopped"
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["review"]["status"] == "done"  # the in-flight step still landed
    for key in ("moves", "journal"):
        assert by_key[key]["status"] == "skipped"
        assert by_key[key]["detail"] is None  # stop-path skips carry no note


def test_stopped_sweep_stops_the_whole_chain(factory, stages):
    stages["sweep_final"] = "stopped"
    stages["sweep_message"] = "Stopped during AAPL."
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ["sweep"]  # nothing after the sweep ran
    snap = orchestrator.snapshot()
    assert snap["state"] == "stopped"
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["sweep"]["status"] == "error"
    assert by_key["sweep"]["error"] == "Stopped during AAPL."
    for key in ALL_STEPS[1:]:
        assert by_key[key]["status"] == "skipped"


# ---------- run-when-changed: the skip-aware steps ----------


def test_lens_skipped_when_nothing_material(factory, stages, monkeypatch):
    """A lens with nothing material since its last report is skipped with a
    visible note and ZERO generate calls — and a skip is a saving, not a
    warning: the run still finishes ``done``."""
    monkeypatch.setattr(
        advisor,
        "material_change",
        lambda db, kind: None if kind == "review" else "fresh material",
    )
    monkeypatch.setattr(
        advisor,
        "last_report",
        lambda db, kind: SimpleNamespace(created_at=datetime(2026, 7, 17, 19, 54)),
    )
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ["sweep", "brief", "discovery", "moves", "journal"]
    snap = orchestrator.snapshot()
    assert snap["state"] == "done"
    assert snap["message"] == "Done — 5 of 6 steps ran, 1 skipped (nothing material)."
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["review"]["status"] == "skipped"
    assert by_key["review"]["detail"] == "Nothing material since 2026-07-17"
    assert by_key["review"]["error"] is None
    schemas.OrchestratorStatus(**snap)  # the skip note rides the wire shape


def test_lens_skip_detail_is_the_gates_own_wording(factory, stages, monkeypatch):
    """The skip detail is whatever advisor.skip_note words for the lens —
    the journal's next due day, the spent flip re-run — not a fixed string."""
    notes = {
        "journal": "Quarterly letter - next due 2026-10-01",
        "moves": "Sentiment flips already re-ran this lens today",
    }
    monkeypatch.setattr(
        advisor, "material_change", lambda db, kind: None if kind in notes else "go"
    )
    monkeypatch.setattr(advisor, "skip_note", lambda db, kind: notes[kind])
    orchestrator._init_state()
    orchestrator._process(factory)

    assert stages["calls"] == ["sweep", "brief", "discovery", "review"]
    by_key = {s["key"]: s for s in orchestrator.snapshot()["steps"]}
    assert by_key["journal"]["detail"] == notes["journal"]
    assert by_key["moves"]["detail"] == notes["moves"]


def test_brief_skipped_only_while_fresh(factory, stages, monkeypatch):
    """Today's brief under BRIEF_REFRESH_HOURS old -> skip; older -> the One
    Button rewrites it in place (the 4h refresh window)."""
    fresh = SimpleNamespace(
        date=date.today(),
        created_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    monkeypatch.setattr(daily_brief, "by_date", lambda db, day: fresh)
    orchestrator._init_state()
    orchestrator._process(factory)

    assert "brief" not in stages["calls"]  # zero spend
    snap = orchestrator.snapshot()
    assert snap["state"] == "done"
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["brief"]["status"] == "skipped"
    assert "rewritten after 4h" in by_key["brief"]["detail"]
    assert by_key["brief"]["detail"].startswith("Today's brief is 1.0h old")


def test_brief_rewritten_once_stale(factory, stages, monkeypatch):
    stale = SimpleNamespace(
        date=date.today(),
        created_at=datetime.now(timezone.utc)
        - timedelta(hours=orchestrator.BRIEF_REFRESH_HOURS, minutes=1),
    )
    monkeypatch.setattr(daily_brief, "by_date", lambda db, day: stale)
    orchestrator._init_state()
    orchestrator._process(factory)

    assert "brief" in stages["calls"]  # regenerated despite existing
    by_key = {s["key"]: s for s in orchestrator.snapshot()["steps"]}
    assert by_key["brief"]["status"] == "done"


def test_discovery_sits_out_its_cooldown(factory, stages, monkeypatch):
    """A successful scan within DISCOVERY_COOLDOWN_HOURS parks the step —
    same narrative, same names twice a day is pure spend (2026-08-11); a
    WEEK since decision D4 (2026-09-06 review, E8)."""
    monkeypatch.setattr(
        discovery, "last_scan_at",
        lambda db: datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(hours=2),
    )
    orchestrator._init_state()
    orchestrator._process(factory)

    assert "discovery" not in stages["calls"]  # zero spend
    by_key = {s["key"]: s for s in orchestrator.snapshot()["steps"]}
    assert by_key["discovery"]["status"] == "skipped"
    assert "one scan per week in the chain" in by_key["discovery"]["detail"]
    assert by_key["discovery"]["detail"].startswith("Last scan was 2.0h ago")


def test_discovery_runs_past_the_cooldown(factory, stages, monkeypatch):
    monkeypatch.setattr(
        discovery, "last_scan_at",
        lambda db: datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(hours=orchestrator.DISCOVERY_COOLDOWN_HOURS, minutes=1),
    )
    orchestrator._init_state()
    orchestrator._process(factory)

    assert "discovery" in stages["calls"]
    by_key = {s["key"]: s for s in orchestrator.snapshot()["steps"]}
    assert by_key["discovery"]["status"] == "done"


def test_request_stop_forwards_to_a_running_sweep():
    assert orchestrator.request_stop() is False  # idle
    with orchestrator._lock:
        orchestrator._state.running = True
        orchestrator._state.current_step = "sweep"
    with news_sweep._lock:
        news_sweep._state.running = True
    assert orchestrator.request_stop() is True
    assert orchestrator._stop.is_set()
    assert news_sweep._stop.is_set()  # forwarded


# ---------- start: reservation, gate, readiness ----------


def test_start_refuses_a_second_run():
    with orchestrator._lock:
        orchestrator._state.running = True
    with pytest.raises(RuntimeError, match="already in progress"):
        orchestrator.start()


def test_start_refuses_while_another_llm_task_holds_the_gate():
    llm_gate.acquire("an advisor report")
    with pytest.raises(RuntimeError, match="an advisor report"):
        orchestrator.start()
    assert orchestrator.is_running() is False  # reservation released
    assert llm_gate.current() == "an advisor report"  # holder untouched


def test_start_releases_everything_when_integrations_are_missing(factory, monkeypatch):
    monkeypatch.setattr(orchestrator, "SessionLocal", factory)
    with pytest.raises(llm_providers.ProviderError, match="web search is disabled"):
        orchestrator.start()  # empty DB -> the switches are off
    assert orchestrator.is_running() is False
    assert llm_gate.current() is None


def test_run_thread_releases_the_gate(factory, stages, monkeypatch):
    monkeypatch.setattr(orchestrator, "SessionLocal", factory)
    llm_gate.acquire(orchestrator.GATE_OWNER)
    orchestrator._init_state()
    orchestrator._run_thread()  # runs _process synchronously

    assert orchestrator.snapshot()["state"] == "done"
    assert llm_gate.current() is None


def test_run_thread_finalizes_error_and_releases_gate_on_crash(monkeypatch):
    monkeypatch.setattr(
        orchestrator, "_process", lambda *_: (_ for _ in ()).throw(OSError("disk"))
    )
    llm_gate.acquire(orchestrator.GATE_OWNER)
    orchestrator._init_state()
    orchestrator._run_thread()

    snap = orchestrator.snapshot()
    assert snap["state"] == "error" and snap["running"] is False
    assert llm_gate.current() is None


# ---------- one LLM task at a time, across every trigger route ----------


def test_every_trigger_route_409s_while_the_chain_runs(factory):
    llm_gate.acquire(orchestrator.GATE_OWNER)
    with factory() as db:
        for call in (
            lambda: start_sweep(),
            lambda: run_discovery(db),
            lambda: generate_report("review", db),
            lambda: refresh_news("AAPL", db),
            lambda: analyze_news("AAPL", db),
            lambda: deep_dive_news("AAPL", db),
        ):
            with pytest.raises(HTTPException) as caught:
                call()
            assert caught.value.status_code == 409
            assert "One Button" in caught.value.detail


def test_standalone_sweep_holds_and_releases_the_gate(factory, monkeypatch):
    """The reverse guard: while a standalone sweep runs, the gate names it —
    and a finished sweep hands the gate back."""
    monkeypatch.setattr(news_sweep, "SessionLocal", factory)
    with factory() as db:
        for key, value in [
            ("news_web_enabled", "1"),
            ("llm_enabled", "1"),
        ]:
            db.add(Setting(key=key, value=value))
        db.add(WatchlistItem(ticker="AAPL"))
        db.commit()
    monkeypatch.setattr(news_sweep, "_run_thread", lambda: None)  # don't actually sweep

    news_sweep.start()
    assert llm_gate.current() == "a news sweep"
    with pytest.raises(RuntimeError, match="a news sweep"):
        orchestrator.start()

    news_sweep._finalize("done", "Done.")
    assert llm_gate.current() is None


# ---------- router wiring ----------


def test_router_maps_start_errors(monkeypatch):
    for exc, code in [
        (llm_gate.GateBusy("busy"), 409),  # only gate contention is 409
        (ValueError("nothing to run"), 422),
        (llm_providers.ProviderError("integration off"), 503),
    ]:
        monkeypatch.setattr(
            orchestrator, "start", lambda e=exc, **kw: (_ for _ in ()).throw(e)
        )
        with pytest.raises(HTTPException) as caught:
            start_run()
        assert caught.value.status_code == code


def test_router_status_and_stop_return_snapshot():
    orchestrator._init_state()
    status = run_status()
    assert [s["key"] for s in status["steps"]] == ALL_STEPS
    # Stop on a run that is mid-flight signals it; the route returns state.
    out = stop_run()
    assert out["running"] is True  # cooperative — the thread lands it later
    assert orchestrator._stop.is_set()


# ---------- 3x: internal width ----------


def test_three_x_runs_lenses_pooled(factory, stages):
    orchestrator._init_state(workers=3)
    orchestrator._process(factory)

    calls = stages["calls"]
    assert calls[:3] == ["sweep", "brief", "discovery"]  # stage order stays strict
    # The review completes before the pool starts, at ANY width — the moves
    # digest embeds the review's latest verdict and must answer its disputes
    # (2026-08-06; pooling all three made moves answer the PREVIOUS review).
    assert calls[3] == "review"
    assert set(calls[4:]) == {"moves", "journal"}
    assert len(calls) == 6
    snap = orchestrator.snapshot()
    assert snap["state"] == "done"
    assert snap["workers"] == 3
    assert all(s["status"] == "done" for s in snap["steps"])
    schemas.OrchestratorStatus(**snap)  # wire shape still validates


def test_pooled_stop_during_the_sequential_review(factory, stages, monkeypatch):
    """At width >1 the review runs alone ahead of the pool; a stop landing
    during it lets the review finish done (in-flight steps always complete)
    and skips the never-started pool (moves + journal)."""

    def generate_stop(db, kind):
        stages["calls"].append(kind)
        if kind == "review":
            orchestrator.request_stop()
        return SimpleNamespace(id=7, model="m")

    monkeypatch.setattr(advisor, "generate", generate_stop)
    orchestrator._init_state(workers=2)
    orchestrator._process(factory)

    snap = orchestrator.snapshot()
    assert snap["state"] == "stopped"
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["review"]["status"] == "done"
    assert by_key["moves"]["status"] == "skipped"
    assert by_key["journal"]["status"] == "skipped"


def test_pooled_stop_mid_pool_lets_the_wave_finish(factory, stages, monkeypatch):
    """Width 2 over the post-review pool (moves + journal): both are in
    flight when the stop lands, so both finish done and nothing is left
    pending — that run completed, same as width 1."""
    import threading

    barrier = threading.Barrier(2)  # both pooled lenses in flight

    def generate_stop(db, kind):
        stages["calls"].append(kind)
        if kind == "review":
            return SimpleNamespace(id=7, model="m")
        barrier.wait(timeout=5)  # don't stop before both workers have popped
        if kind == "moves":
            orchestrator.request_stop()
        else:
            orchestrator._stop.wait(5)  # the peer idles until the stop lands
        return SimpleNamespace(id=7, model="m")

    monkeypatch.setattr(advisor, "generate", generate_stop)
    orchestrator._init_state(workers=2)
    orchestrator._process(factory)

    snap = orchestrator.snapshot()
    assert snap["state"] == "done"
    by_key = {s["key"]: s for s in snap["steps"]}
    assert by_key["review"]["status"] == "done"
    assert by_key["moves"]["status"] == "done"
    assert by_key["journal"]["status"] == "done"


def test_run_sweep_passes_workers_only_when_widened(monkeypatch):
    seen: dict = {}

    def capture_start(hold_gate=True, **kw):
        seen.update(kw, hold_gate=hold_gate)
        news_sweep._state = news_sweep.SweepState(
            running=False, state="done", total=1, completed=1, message="ok"
        )
        return news_sweep.snapshot()

    monkeypatch.setattr(news_sweep, "start", capture_start)
    monkeypatch.setattr(orchestrator, "POLL_SECONDS", 0)
    orchestrator._init_state(workers=3)
    orchestrator._run_sweep(orchestrator._state.steps[0])

    assert seen == {"hold_gate": False, "workers": 3}
    # The 1x path never passes the kwarg: the stages fixture's fake, whose
    # original signature was (hold_gate=True) only, pins that contract.


def test_active_tickers_derivation():
    snap = {
        "tickers": [
            {"ticker": "A", "stage": "done"},
            {"ticker": "B", "stage": "fetch"},
            {"ticker": "C", "stage": "pending"},
            {"ticker": "D", "stage": "deep_dive"},
        ]
    }
    assert orchestrator._active_tickers(snap) == "B, D"
    assert orchestrator._active_tickers({"tickers": []}) is None
    assert (
        orchestrator._active_tickers({"tickers": [{"ticker": "A", "stage": "analyze"}]})
        == "A"
    )


def test_run_request_validates_workers():
    from pydantic import ValidationError

    assert schemas.LlmRunRequest().workers == 8  # full width by default
    assert schemas.LlmRunRequest(workers=3).workers == 3
    for bad in (0, 9):
        with pytest.raises(ValidationError):
            schemas.LlmRunRequest(workers=bad)


def test_start_clamps_and_snapshots_workers(factory, stages, monkeypatch):
    monkeypatch.setattr(orchestrator, "SessionLocal", factory)
    with factory() as db:
        for key, value in [
            ("news_web_enabled", "1"),
            ("llm_enabled", "1"),
        ]:
            db.add(Setting(key=key, value=value))
        db.commit()
    monkeypatch.setattr(orchestrator, "_run_thread", lambda: None)

    orchestrator.start(workers=99)
    assert orchestrator.snapshot()["workers"] == 8


# ---------- the persisted last run ----------


def test_finalize_persists_the_last_run(factory, stages):
    """Every finalize path writes the durable summary — the panel answers
    "when did it last run, did everything work?" across backend restarts."""
    orchestrator._init_state()
    orchestrator._process(factory)

    with factory() as db:
        record = orchestrator.stored_last_run(db)
    assert record is not None and record["state"] == "done"
    assert [s["key"] for s in record["steps"]] == ALL_STEPS
    assert all(s["status"] == "done" for s in record["steps"])
    assert record["finished_at"] and record["started_at"]


def test_stored_last_run_tolerates_junk(factory):
    with factory() as db:
        db.add(Setting(key=orchestrator.LAST_RUN_KEY, value="not json"))
        db.commit()
        assert orchestrator.stored_last_run(db) is None


def test_status_route_attaches_last_run_only_when_idle(factory, stages):
    orchestrator._init_state()
    orchestrator._process(factory)

    with factory() as db:
        snap = run_status(db)
    assert snap["running"] is False
    assert snap["last_run"] is not None and snap["last_run"]["state"] == "done"

    orchestrator._state.running = True  # a live poll keeps the payload lean
    with factory() as db:
        snap = run_status(db)
    assert "last_run" not in snap


# ---------- the Discord notice when a run ends ----------

WEBHOOK = "https://discord.com/api/webhooks/123/secret-token"


@pytest.fixture
def notices(factory, stages, monkeypatch):
    """Drive a whole run through _run_thread with Discord on; the messages sent."""
    out = []

    def send(url, content):
        assert llm_gate.current() is None  # a slow webhook must not hold the gate
        assert orchestrator.is_running() is False
        out.append((url, content))

    monkeypatch.setattr(notify, "send", send)
    monkeypatch.setattr(orchestrator, "SessionLocal", factory)
    monkeypatch.setattr(orchestrator, "_took", lambda run: "8 min")
    with factory() as db:
        db.add(Setting(key="discord_alerts_enabled", value="1"))
        db.add(Setting(key="discord_webhook_url", value=WEBHOOK))
        db.commit()
    return out


def run_to_the_end(workers=1):
    llm_gate.acquire(orchestrator.GATE_OWNER)
    orchestrator._init_state(workers)
    orchestrator._run_thread()


def test_notice_when_every_step_worked(notices):
    run_to_the_end()
    assert notices == [
        (WEBHOOK, "\u2705 One Button finished in 8 min\nAll 6 steps completed.")
    ]


def test_notice_names_the_skips(notices, monkeypatch):
    monkeypatch.setattr(advisor, "material_change", lambda db, kind: None)
    monkeypatch.setattr(advisor, "skip_note", lambda db, kind: "Nothing material since Friday")
    run_to_the_end()
    assert [c for _, c in notices] == [
        "\u2705 One Button finished in 8 min\n3 of 6 steps ran, 3 skipped (nothing material)."
    ]


def test_notice_names_failed_steps_but_never_their_errors(notices, monkeypatch):
    def boom(db, kind):
        raise ValueError("INSERT failed [parameters: ('AAPL', 12345.67)]")

    monkeypatch.setattr(advisor, "generate", boom)
    run_to_the_end(workers=8)
    [(_, content)] = notices
    assert content == (
        "\u26a0\ufe0f One Button finished in 8 min, but not every step worked\n"
        "Failed: Review, Moves, Journal. The One Button panel says why."
    )


def test_notice_says_failed_when_no_step_worked(notices, stages, monkeypatch):
    def boom(*_):
        raise llm_providers.ProviderError("Claude Code is not signed in")

    stages["sweep_final"] = "error"
    for module in (advisor, daily_brief):
        monkeypatch.setattr(module, "generate", boom)
    monkeypatch.setattr(discovery, "run", boom)
    run_to_the_end()
    [(_, content)] = notices
    assert content.startswith("\u274c One Button failed after 8 min\nFailed: News sweep, Daily brief,")


def test_notice_after_a_crash(notices, monkeypatch):
    monkeypatch.setattr(
        orchestrator, "_process", lambda *_: (_ for _ in ()).throw(OSError("disk"))
    )
    run_to_the_end()
    [(_, content)] = notices
    assert content.startswith("\u274c One Button failed after 8 min\n")
    assert "disk" not in content


def test_no_notice_for_a_stopped_run_or_with_discord_off(notices, stages, factory):
    stages["sweep_final"] = "stopped"
    run_to_the_end()
    assert orchestrator.snapshot()["state"] == "stopped"

    stages["sweep_final"] = "done"
    with factory() as db:
        db.get(Setting, "discord_alerts_enabled").value = ""
        db.commit()
    run_to_the_end()
    assert orchestrator.snapshot()["state"] == "done"
    assert notices == []


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(45, "45 s"), (59.7, "1 min"), (510, "8 min"), (3600, "1 h 0 min"), (3900, "1 h 5 min")],
)
def test_took(seconds, text):
    start = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
    run = {
        "started_at": start.isoformat(),
        "finished_at": (start + timedelta(seconds=seconds)).isoformat(),
    }
    assert orchestrator._took(run) == text
