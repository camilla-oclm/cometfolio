import logging
"""Tests for the cross-ticker news sweep orchestrator (services/news_sweep).

The per-ticker stage functions (news.aggregate / analyze / deep_dive) are
already covered in test_news.py, so here they are stubbed and the focus is the
orchestration: enumeration, stage ordering, the analyze-until-drained loop, the
deep-dive skip rule, per-ticker error isolation, and the 429 backoff /
pause / resume / stop behavior. _process is driven synchronously (no real
thread) against an in-memory database.
"""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    NewsArticle,
    NewsBrief,
    Setting,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.news import start_sweep, stop_sweep, sweep_status
from app.services import claude_cli, llm_gate, llm_providers, news, news_sweep

NOW = datetime.now(timezone.utc)


@pytest.fixture
def factory():
    """A sessionmaker over one shared in-memory DB (StaticPool keeps the same
    connection across the sweep's per-ticker sessions)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _reset_sweep():
    """Fresh module state per test (the orchestrator keeps progress in globals)."""

    def clear():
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
def pipeline(monkeypatch):
    """Stub the three stage functions with controllable, DB-mutating fakes and
    a recorded call log. Tests tweak `state` or override a function outright."""
    state = {
        "calls": [],  # (stage, ticker) in order
        "added": 1,  # articles fake_aggregate stores per call
        "analyze": [{"analyzed": 1, "failed": 0, "remaining": 0}],  # queue
    }

    def fake_aggregate(db, ticker):
        state["calls"].append(("aggregate", ticker))
        for i in range(state["added"]):
            db.add(
                NewsArticle(
                    ticker=ticker,
                    url=f"https://ex/{ticker}/{len(state['calls'])}/{i}",
                    fetched_at=NOW,
                    content="body",
                )
            )
        db.commit()
        return {"found": state["added"], "added": state["added"], "failed": 0}

    def fake_analyze(db, ticker):
        state["calls"].append(("analyze", ticker))
        seq = state["analyze"]
        res = seq.pop(0) if len(seq) > 1 else seq[0]
        return dict(res)

    def fake_deep_dive(db, ticker):
        state["calls"].append(("deep_dive", ticker))
        brief = NewsBrief(
            ticker=ticker, created_at=NOW, model="m", article_count=1, content="brief"
        )
        db.add(brief)
        db.commit()
        return brief

    monkeypatch.setattr(news, "aggregate", fake_aggregate)
    monkeypatch.setattr(news, "analyze", fake_analyze)
    monkeypatch.setattr(news, "deep_dive", fake_deep_dive)
    return state


# ---------- enumeration & gating ----------


def test_sweep_tickers_are_holdings_then_unheld_watchlist(factory):
    with factory() as db:
        db.add(
            Transaction(
                ticker="AAPL",
                type=TxType.BUY,
                date=date(2026, 1, 1),
                quantity=10,
                price=100,
                fees=0,
            )
        )
        db.add(WatchlistItem(ticker="MSFT"))
        db.add(WatchlistItem(ticker="AAPL"))  # also held -> deduped out
        db.commit()
        # The MARKET pseudo-ticker always sweeps last (macro news).
        assert news_sweep._sweep_tickers(db) == ["AAPL", "MSFT", news.MARKET_TICKER]


def test_require_integrations_reports_the_missing_piece(factory, monkeypatch):
    with factory() as db:
        with pytest.raises(llm_providers.ProviderError, match="web search is disabled"):
            news_sweep._require_integrations(db)

        db.add(Setting(key="news_web_enabled", value="1"))
        db.commit()
        with pytest.raises(llm_providers.ProviderError, match="AI analysis is disabled"):
            news_sweep._require_integrations(db)

        db.add(Setting(key="llm_enabled", value="1"))
        db.commit()
        news_sweep._require_integrations(db)  # all set -> no raise

        monkeypatch.setattr(claude_cli, "binary", lambda: None)
        with pytest.raises(llm_providers.ProviderError, match="isn't installed"):
            news_sweep._require_integrations(db)


# ---------- the happy path ----------


def test_full_pipeline_runs_each_stage_per_ticker_in_order(factory, pipeline):
    news_sweep._init_state(["AAPL", "MSFT"], "minimax-m3", "high")
    news_sweep._process(factory)

    assert pipeline["calls"] == [
        ("aggregate", "AAPL"),
        ("analyze", "AAPL"),
        ("deep_dive", "AAPL"),
        ("aggregate", "MSFT"),
        ("analyze", "MSFT"),
        ("deep_dive", "MSFT"),
    ]
    snap = news_sweep.snapshot()
    assert snap["state"] == "done" and snap["running"] is False
    assert snap["completed"] == snap["total"] == 2
    assert snap["model"] == "minimax-m3" and snap["think"] == "high"
    assert all(t["stage"] == "done" and t["brief_written"] for t in snap["tickers"])
    # A brief was persisted for each ticker.
    with factory() as db:
        assert news.list_briefs(db, "AAPL")
        assert news.list_briefs(db, "MSFT")


def test_analyze_loops_until_nothing_remains(factory, pipeline):
    pipeline["analyze"] = [
        {"analyzed": 10, "failed": 0, "remaining": 5},  # capped first pass
        {"analyzed": 5, "failed": 0, "remaining": 0},  # drains the rest
    ]
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    assert [c for c in pipeline["calls"] if c[0] == "analyze"] == [
        ("analyze", "AAPL"),
        ("analyze", "AAPL"),
    ]
    assert news_sweep.snapshot()["tickers"][0]["analyzed"] == 15


def test_analyze_loop_stops_when_no_progress(factory, pipeline):
    # All pending articles fail to parse: remaining stays > 0 but analyzed is 0,
    # so the loop must not spin forever.
    pipeline["analyze"] = [{"analyzed": 0, "failed": 3, "remaining": 3}]
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    assert [c for c in pipeline["calls"] if c[0] == "analyze"] == [("analyze", "AAPL")]
    assert news_sweep.snapshot()["state"] == "done"


# ---------- deep-dive skip rule ----------


def test_deep_dive_skipped_when_no_new_articles_since_last_brief(factory, pipeline):
    # First sweep writes a brief.
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)
    assert ("deep_dive", "AAPL") in pipeline["calls"]

    # Second sweep finds nothing new (added == 0) and a brief already exists.
    pipeline["calls"].clear()
    pipeline["added"] = 0
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    assert ("deep_dive", "AAPL") not in pipeline["calls"]
    tr = news_sweep.snapshot()["tickers"][0]
    assert tr["deep_dive_skipped"] is True
    assert tr["brief_written"] is False
    assert tr["stage"] == "done"


def test_deep_dive_runs_for_articles_newer_than_last_brief(factory, pipeline):
    # First sweep writes a brief.
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    # A new article appears AFTER that brief, but a re-fetch finds nothing new
    # (added == 0, e.g. an earlier run was interrupted before its deep dive).
    # The deep dive must still run so the new article gets briefed.
    with factory() as db:
        db.add(
            NewsArticle(
                ticker="AAPL",
                url="https://ex/AAPL/fresh",
                fetched_at=NOW + timedelta(hours=1),
                content="fresh",
            )
        )
        db.commit()
    pipeline["calls"].clear()
    pipeline["added"] = 0
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    assert ("deep_dive", "AAPL") in pipeline["calls"]
    assert news_sweep.snapshot()["tickers"][0]["brief_written"] is True


def test_deep_dive_skipped_when_ticker_has_no_news_at_all(factory, pipeline):
    pipeline["added"] = 0  # nothing found, nothing stored
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    assert ("deep_dive", "AAPL") not in pipeline["calls"]
    tr = news_sweep.snapshot()["tickers"][0]
    assert tr["stage"] == "done"
    assert tr["brief_written"] is False
    assert tr["deep_dive_skipped"] is False  # not a skip — there was nothing to do


def test_market_gets_a_deep_dive_same_as_any_ticker(factory, pipeline):
    # Reversed 2026-07-21: MARKET used to always skip its deep dive; it now
    # follows the identical idempotent rule as every other ticker.
    news_sweep._init_state([news.MARKET_TICKER], "m", "high")
    news_sweep._process(factory)

    assert ("deep_dive", news.MARKET_TICKER) in pipeline["calls"]
    tr = news_sweep.snapshot()["tickers"][0]
    assert tr["brief_written"] is True
    assert tr["deep_dive_skipped"] is False


# ---------- error isolation ----------


def test_per_ticker_error_is_recorded_and_the_sweep_continues(factory, pipeline, monkeypatch):
    def boom_for_aapl(db, ticker):
        pipeline["calls"].append(("deep_dive", ticker))
        if ticker == "AAPL":
            raise llm_providers.ProviderError("model exploded")
        brief = NewsBrief(
            ticker=ticker, created_at=NOW, model="m", article_count=1, content="b"
        )
        db.add(brief)
        db.commit()
        return brief

    monkeypatch.setattr(news, "deep_dive", boom_for_aapl)
    news_sweep._init_state(["AAPL", "MSFT"], "m", "high")
    news_sweep._process(factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "done"  # a per-ticker failure doesn't abort the run
    assert snap["completed"] == 2
    by_ticker = {t["ticker"]: t for t in snap["tickers"]}
    assert by_ticker["AAPL"]["stage"] == "error"
    assert by_ticker["AAPL"]["error"] == "model exploded"
    assert by_ticker["MSFT"]["stage"] == "done"
    assert "1 had errors" in snap["message"]


# ---------- rate-limit backoff / pause / resume ----------


def test_rate_limit_pauses_after_giving_up(factory, pipeline, monkeypatch):
    monkeypatch.setattr(news_sweep, "THROTTLE_GIVE_UP_SECONDS", 0.0)  # give up at once

    def always_429(db, ticker):
        raise llm_providers.RateLimitError("429")

    monkeypatch.setattr(news, "deep_dive", always_429)
    news_sweep._init_state(["AAPL", "MSFT"], "m", "high")
    news_sweep._process(factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "paused_rate_limited"
    assert snap["running"] is False
    assert "rate-limited" in snap["message"]
    # Paused on the first ticker — the second was never touched.
    assert snap["completed"] == 0
    assert ("aggregate", "MSFT") not in pipeline["calls"]


def test_rate_limit_auto_resumes_after_backoff(factory, pipeline, monkeypatch):
    monkeypatch.setattr(news_sweep, "_interruptible_sleep", lambda s: True)  # no real wait
    attempts = {"n": 0}

    def flaky(db, ticker):
        pipeline["calls"].append(("deep_dive", ticker))
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise llm_providers.RateLimitError("429", retry_after=1)
        brief = NewsBrief(
            ticker=ticker, created_at=NOW, model="m", article_count=1, content="b"
        )
        db.add(brief)
        db.commit()
        return brief

    monkeypatch.setattr(news, "deep_dive", flaky)
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._process(factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "done"
    assert attempts["n"] == 2  # one 429, then success
    assert snap["tickers"][0]["brief_written"] is True
    assert snap["throttled_until"] is None  # cleared once the call succeeded
    # The stale "Rate-limited … backing off" status line is cleared too, not
    # left lingering under an advancing progress bar for the rest of the run.
    assert "Rate-limited" not in (snap["message"] or "")


# ---------- stop ----------


def test_stop_before_processing_halts_immediately(factory, pipeline):
    news_sweep._init_state(["AAPL", "MSFT"], "m", "high")
    news_sweep._stop.set()
    news_sweep._process(factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "stopped"
    assert snap["completed"] == 0
    assert pipeline["calls"] == []


def test_request_stop_only_signals_when_running():
    assert news_sweep.request_stop() is False  # idle
    with news_sweep._lock:
        news_sweep._state.running = True
    assert news_sweep.request_stop() is True
    assert news_sweep._stop.is_set()


def test_finalize_restages_in_flight_tickers_to_stopped():
    """A ticker abandoned mid-stage must not keep its live badge: the
    stopped run's snapshot otherwise shows "analyzing" forever — a sweep
    that looks running with no Stop button to press (2026-08-11)."""
    news_sweep._init_state(["AAPL", "MSFT", "XOM"], "m", "high")
    with news_sweep._lock:
        news_sweep._state.tickers[0].stage = "done"
        news_sweep._state.tickers[1].stage = "analyze"  # in flight at the stop
        # tickers[2] stays "pending" — never reached, keeps its neutral dot

    news_sweep._finalize("stopped", "Stopped during MSFT.")

    stages = {t["ticker"]: t["stage"] for t in news_sweep.snapshot()["tickers"]}
    assert stages == {"AAPL": "done", "MSFT": "stopped", "XOM": "pending"}


def test_finalize_restage_label_matches_the_run_ending():
    """A quota pause is not a stop, and a crash is neither: the abandoned
    ticker's chip must tell the same story as the banner above it — not
    "■ stopped" under "Paused — quota" (2026-08-11 panel finding)."""
    for state, stage in [("paused_rate_limited", "paused"), ("error", "error")]:
        news_sweep._init_state(["AAPL", "MSFT"], "m", "high")
        with news_sweep._lock:
            news_sweep._state.tickers[0].stage = "done"
            news_sweep._state.tickers[1].stage = "analyze"  # in flight

        news_sweep._finalize(state, "…")

        stages = {t["ticker"]: t["stage"] for t in news_sweep.snapshot()["tickers"]}
        assert stages == {"AAPL": "done", "MSFT": stage}, state


# ---------- router wiring ----------


def test_router_maps_start_errors(monkeypatch):
    for exc, code in [
        (llm_gate.GateBusy("already running"), 409),  # only gate contention is 409
        (ValueError("nothing to sweep"), 422),
        (llm_providers.ProviderError("integration off"), 503),
    ]:
        monkeypatch.setattr(news_sweep, "start", lambda e=exc, **kw: (_ for _ in ()).throw(e))
        with pytest.raises(HTTPException) as caught:
            start_sweep()
        assert caught.value.status_code == code


def test_router_status_and_stop_return_snapshot(monkeypatch, db_session):
    news_sweep._init_state(["AAPL"], "m", "high")
    snap = sweep_status(db_session)
    assert snap["total"] == 1
    assert snap["articles_fresh_at"] is None  # nothing stored yet
    # stop on an idle (already finalized) sweep is a no-op that still returns state
    out = stop_sweep()
    assert out["tickers"][0]["ticker"] == "AAPL"


# ---------- 3x: worker pool + shared throttle ----------


@pytest.fixture
def file_factory(tmp_path):
    """A file-backed DB for pool tests — each worker session gets its own
    connection (default pool) with the app's WAL/busy_timeout pragmas,
    mirroring prod isolation instead of StaticPool's one shared connection."""
    from sqlalchemy import event

    from app import database as app_database

    engine = create_engine(
        f"sqlite:///{tmp_path / 'pool.db'}",
        connect_args={"check_same_thread": False},
    )
    event.listens_for(engine, "connect")(app_database._set_sqlite_pragmas)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_workers_pool_processes_every_ticker_exactly_once(file_factory, pipeline):
    from collections import Counter

    from app import schemas

    tickers = ["T0", "T1", "T2", "T3", "T4", "T5"]
    news_sweep._init_state(tickers, "m", "high", workers=3)
    news_sweep._process(file_factory)

    per_ticker = Counter(t for stage, t in pipeline["calls"] if stage == "aggregate")
    assert per_ticker == {t: 1 for t in tickers}
    snap = news_sweep.snapshot()
    assert snap["state"] == "done"
    assert snap["completed"] == snap["total"] == 6
    assert snap["workers"] == 3
    assert all(t["stage"] == "done" for t in snap["tickers"])
    schemas.NewsSweepStatus(**snap)  # wire shape still validates


def test_shared_throttle_extends_doubles_and_accumulates():
    import time

    tr = news_sweep.TickerRun(ticker="AAPL")
    err = llm_providers.RateLimitError("429")

    news_sweep._note_rate_limit(tr, err)  # 30s window
    assert news_sweep._throttle.delay == 60.0
    assert news_sweep._throttle.total == pytest.approx(30.0, abs=0.5)
    first_until = news_sweep._throttle.until
    assert "backing off 30s" in news_sweep.snapshot()["message"]

    news_sweep._note_rate_limit(tr, err)  # extends by the 60s ladder step
    assert news_sweep._throttle.delay == 120.0
    assert news_sweep._throttle.until > first_until
    # total grew only by the wall-clock ADVANCE of the window (~30s), not +60
    assert news_sweep._throttle.total == pytest.approx(60.0, abs=1.0)

    news_sweep._note_rate_limit(tr, llm_providers.RateLimitError("429", retry_after=500))
    # Retry-After honored but clamped to the max sleep
    assert news_sweep._throttle.until - time.monotonic() <= 120.5

    news_sweep._clear_throttle()  # any success resets the whole window
    assert news_sweep._throttle.until == 0.0
    assert news_sweep._throttle.delay == news_sweep.THROTTLE_BASE_SECONDS
    assert news_sweep._throttle.total == 0.0
    assert news_sweep.snapshot()["throttled_until"] is None


def test_429_on_one_worker_gates_all(file_factory, pipeline, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(
        news_sweep, "_interruptible_sleep", lambda s: (sleeps.append(s) or True)
    )
    flaky = {"fired": False}

    def deep_dive_429_once(db, ticker):
        pipeline["calls"].append(("deep_dive", ticker))
        if not flaky["fired"]:
            flaky["fired"] = True
            raise llm_providers.RateLimitError("429", retry_after=2)
        brief = NewsBrief(
            ticker=ticker, created_at=NOW, model="m", article_count=1, content="b"
        )
        db.add(brief)
        db.commit()
        return brief

    monkeypatch.setattr(news, "deep_dive", deep_dive_429_once)
    news_sweep._init_state(["T0", "T1", "T2"], "m", "high", workers=3)
    news_sweep._process(file_factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "done"
    assert snap["completed"] == 3
    assert any(s >= 1.5 for s in sleeps)  # the shared window was served
    assert snap["throttled_until"] is None  # cleared by the first success after


def test_give_up_pauses_whole_pool_exactly_once(file_factory, pipeline, monkeypatch):
    monkeypatch.setattr(news_sweep, "THROTTLE_GIVE_UP_SECONDS", 0.0)

    def always_429(db, ticker):
        raise llm_providers.RateLimitError("429")

    monkeypatch.setattr(news, "deep_dive", always_429)
    news_sweep._init_state(["T0", "T1", "T2", "T3", "T4", "T5"], "m", "high", workers=3)
    news_sweep._process(file_factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "paused_rate_limited"
    assert "rate-limited" in snap["message"]
    assert news_sweep._pause.is_set()
    assert snap["completed"] == 0  # no ticker got past its deep dive
    popped = {t for stage, t in pipeline["calls"] if stage == "aggregate"}
    assert len(popped) <= 3  # only the first wave was ever started


def test_pause_is_latched(pipeline):
    news_sweep._init_state(["AAPL"], "m", "high")
    news_sweep._pause.set()
    with pytest.raises(news_sweep._PauseSweep):
        news_sweep._with_retry(
            lambda: pytest.fail("must not be called while paused"),
            news_sweep._state.tickers[0],
        )


def test_stop_mid_pool_drains(file_factory, pipeline, monkeypatch):
    def stopping_aggregate(db, ticker):
        pipeline["calls"].append(("aggregate", ticker))
        if ticker == "T0":
            news_sweep.request_stop()
        else:
            news_sweep._stop.wait(5)  # deterministic: peers idle until the stop
        return {"found": 0, "added": 0, "failed": 0}

    monkeypatch.setattr(news, "aggregate", stopping_aggregate)
    news_sweep._init_state(["T0", "T1", "T2", "T3", "T4", "T5"], "m", "high", workers=3)
    news_sweep._process(file_factory)

    snap = news_sweep.snapshot()
    assert snap["state"] == "stopped"
    popped = [t for stage, t in pipeline["calls"] if stage == "aggregate"]
    assert len(popped) == len(set(popped)) <= 3  # each popped at most once
    assert snap["completed"] == 0


def test_start_clamps_workers(factory, monkeypatch):
    with factory() as db:
        for key, value in [
            ("news_web_enabled", "1"),
            ("llm_enabled", "1"),
        ]:
            db.add(Setting(key=key, value=value))
        db.add(WatchlistItem(ticker="AAPL"))
        db.commit()
    monkeypatch.setattr(news_sweep, "SessionLocal", factory)
    monkeypatch.setattr(news_sweep, "_run_thread", lambda: None)

    news_sweep.start(workers=0)
    assert news_sweep.snapshot()["workers"] == 1
    news_sweep._finalize("done", "x")  # release running + gate for the next start
    news_sweep.start(workers=99)
    assert news_sweep.snapshot()["workers"] == news_sweep.WORKERS_MAX == 8
    news_sweep._finalize("done", "x")


# ---------- gate safety + live backoff-nap responsiveness (review T1, T2) ----


def test_failed_start_without_gate_leaves_orchestrator_gate(factory, monkeypatch):
    """The One Button holds the gate and launches the sweep step with
    hold_gate=False; if that start() fails (integrations off) it must NOT
    release the gate it doesn't own, and must roll back its running reservation."""
    monkeypatch.setattr(news_sweep, "SessionLocal", factory)  # empty in-memory DB
    llm_gate.acquire("the One Button run")
    with pytest.raises(llm_providers.ProviderError):
        news_sweep.start(hold_gate=False)  # no integrations -> _require_integrations raises
    assert llm_gate.current() == "the One Button run"  # gate untouched
    assert news_sweep.is_running() is False            # reservation rolled back


def test_backoff_nap_wakes_immediately_on_stop():
    """A live (unstubbed) backoff nap abandons a long window promptly on stop,
    and stop takes priority over the throttle-clear wake."""
    import time

    news_sweep._throttle.until = time.monotonic() + 30.0  # a live 30s window
    news_sweep._stop.set()
    t0 = time.monotonic()
    assert news_sweep._interruptible_sleep(30.0) is False  # stop -> False
    assert time.monotonic() - t0 < 1.0                     # promptly, not 30s


def test_backoff_nap_wakes_when_peer_clears_the_throttle():
    """I1: a peer's success clears the shared window; a napping worker wakes
    early instead of idling the full captured backoff."""
    import threading
    import time

    news_sweep._throttle.until = time.monotonic() + 30.0
    result = {}

    def nap():
        result["woke"] = news_sweep._interruptible_sleep(30.0)

    t = threading.Thread(target=nap)
    t.start()
    time.sleep(0.6)               # let the nap enter its loop
    news_sweep._clear_throttle()  # peer success clears the window
    t.join(timeout=3)
    assert not t.is_alive()
    assert result["woke"] is True  # woke early, didn't sleep the full 30s


def _run_with_fetch_counts(fetched: int, fetch_failed: int) -> str:
    """Drive _done_message() with a single ticker's fetch tallies."""
    news_sweep._init_state(["AAPL"], "m", "high")
    tr = news_sweep._state.tickers[0]
    news_sweep._record(tr, fetched=fetched, fetch_failed=fetch_failed)
    return news_sweep._done_message()


def test_done_message_flags_a_wholesale_fetch_outage(caplog):
    # A total web_fetch outage is invisible in `added` — every article silently
    # degrades to its search snippet. The sweep summary must say so out loud.
    with caplog.at_level(logging.ERROR, logger="app.services.news_sweep"):
        msg = _run_with_fetch_counts(fetched=20, fetch_failed=20)
    assert "100% of page fetches failed" in msg
    assert "snippet-only" in msg
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_done_message_stays_quiet_on_a_normal_failure_rate(caplog):
    # ~10% is the measured baseline (paywalled/bot-hostile domains). Alarming
    # here would train the signal to be ignored.
    with caplog.at_level(logging.ERROR, logger="app.services.news_sweep"):
        msg = _run_with_fetch_counts(fetched=20, fetch_failed=2)
    assert "page fetches failed" not in msg
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_done_message_ignores_a_tiny_sample(caplog):
    # 2-of-2 failing is 100% but statistically meaningless — below the
    # minimum-attempts floor it must not fire.
    with caplog.at_level(logging.ERROR, logger="app.services.news_sweep"):
        msg = _run_with_fetch_counts(fetched=2, fetch_failed=2)
    assert "page fetches failed" not in msg
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
