"""Calendar-driven transcript fetch: due list, storage-as-article, retries."""
import json
from datetime import date, timedelta

import pytest

from app.models import NewsArticle, Setting, Transaction, TxType
from app.services import transcripts


@pytest.fixture
def av_stub(monkeypatch):
    from app.services import alphavantage

    state = {"calls": [], "body": None}

    def fake_get(db, params, *, purpose, use_reserve=False, timeout=60):
        state["calls"].append(params)
        return state["body"]

    monkeypatch.setattr(alphavantage, "get", fake_get)
    monkeypatch.setattr(alphavantage, "api_key", lambda db: "k")
    return state


def seed(db, report_offset_days=-1, fiscal="2026-06-30", with_fiscal=True):
    day = (date.today() + timedelta(days=report_offset_days)).isoformat()
    cache = {
        "fetched_at": "2000-01-01T00:00:00",
        "events": {"CAT": [day]},
        "fiscal_ends": {"CAT": {day: fiscal}} if with_fiscal else {},
    }
    db.add(Setting(key="earnings_calendar", value=json.dumps(cache)))
    db.add(Transaction(ticker="CAT", type=TxType.BUY, date=date(2025, 1, 2),
                       quantity=1, price=100))
    db.commit()
    return day


def test_quarter_derivation():
    assert transcripts.quarter_of("2026-06-30") == "2026Q2"
    assert transcripts.quarter_of("2026-12-31") == "2026Q4"
    assert transcripts.quarter_of("2027-01-31") == "2027Q1"
    assert transcripts.quarter_of("junk") is None


def test_fetch_stores_the_transcript_as_an_article(db_session, av_stub):
    day = seed(db_session)
    av_stub["body"] = json.dumps({
        "symbol": "CAT",
        "quarter": "2026Q2",
        "transcript": [
            {"speaker": "Operator", "title": "", "content": "Good morning."},
            {"speaker": "A. CEO", "title": "CEO", "content": "Great quarter."},
        ],
    })
    transcripts.fetch_due(db_session)

    art = db_session.query(NewsArticle).one()
    assert art.ticker == "CAT"
    assert art.url == "av-transcript://CAT/2026Q2"
    assert "A. CEO (CEO): Great quarter." in art.content
    assert art.published_at.date().isoformat() == day
    assert "transcript" in art.title

    # Second daily pass: stamped today -> no second fetch.
    transcripts.fetch_due(db_session)
    assert len(av_stub["calls"]) == 1


def test_unavailable_transcript_retries_tomorrow(db_session, av_stub):
    seed(db_session)
    av_stub["body"] = json.dumps({"symbol": "CAT", "transcript": []})
    transcripts.fetch_due(db_session)
    assert db_session.query(NewsArticle).count() == 0  # nothing stored
    # Clear the daily stamp (simulate tomorrow) -> due again, retried.
    db_session.query(Setting).filter_by(key=transcripts.STAMP_KEY).delete()
    db_session.commit()
    transcripts.fetch_due(db_session)
    assert len(av_stub["calls"]) == 2


def test_out_of_window_or_unknown_fiscal_is_skipped(db_session, av_stub):
    seed(db_session, report_offset_days=-30)  # long past the window
    transcripts.fetch_due(db_session)
    assert av_stub["calls"] == []

    db_session.query(Setting).delete()
    db_session.commit()
    seed(db_session, with_fiscal=False)  # no fiscal quarter known yet
    transcripts.fetch_due(db_session)
    assert av_stub["calls"] == []


def test_budget_refusal_stores_nothing(db_session, av_stub):
    seed(db_session)
    av_stub["body"] = None  # the gate said no
    transcripts.fetch_due(db_session)
    assert db_session.query(NewsArticle).count() == 0


# --- summarize_due: the one-time LLM brief behind the Calendar card ---


def stored_transcript(db, ticker="CAT", quarter="2026Q2", summary=None):
    art = NewsArticle(
        ticker=ticker,
        url=f"{transcripts.URL_PREFIX}{ticker}/{quarter}",
        title=f"{ticker} earnings call transcript — {quarter}",
        content="CEO: Great quarter.",
        summary=summary,
    )
    db.add(art)
    db.commit()
    return art


@pytest.fixture
def llm_stub(monkeypatch):
    from app.services import llm_providers, news

    state = {"calls": 0, "answer": "- Solid quarter, guidance raised."}

    def fake_chat(db, model, *, system, user, max_tokens, think):
        state["calls"] += 1
        state["user"] = user
        return state["answer"]

    monkeypatch.setattr(llm_providers, "require_llm", lambda db: "k")
    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    monkeypatch.setattr(news, "llm_config", lambda db: ("test-model", False))
    return state


def test_summarize_writes_once_and_only_once(db_session, llm_stub):
    art = stored_transcript(db_session)
    transcripts.summarize_due(db_session)
    assert art.summary == "- Solid quarter, guidance raised."
    assert "Great quarter" in llm_stub["user"]
    # Already summarized -> the next tick is a no-op, no LLM spend.
    transcripts.summarize_due(db_session)
    assert llm_stub["calls"] == 1


def test_summarize_skips_when_gate_busy(db_session, llm_stub):
    from app.services import llm_gate

    art = stored_transcript(db_session)
    llm_gate.acquire("a test pipeline")
    try:
        transcripts.summarize_due(db_session)
    finally:
        llm_gate.release("a test pipeline")
    assert art.summary is None and llm_stub["calls"] == 0
    # Gate freed -> the next tick picks it up.
    transcripts.summarize_due(db_session)
    assert art.summary is not None


def test_summarize_empty_answer_stays_due(db_session, llm_stub):
    art = stored_transcript(db_session)
    llm_stub["answer"] = "<think>hmm</think>   "
    transcripts.summarize_due(db_session)
    assert art.summary is None  # stripped to nothing -> not stamped
    llm_stub["answer"] = "- Real summary."
    transcripts.summarize_due(db_session)
    assert art.summary == "- Real summary."


def test_summarize_without_llm_key_is_silent(db_session, monkeypatch):
    from app.services import llm_providers

    stored_transcript(db_session)

    def refuse(db):
        raise llm_providers.ProviderError("no key")

    monkeypatch.setattr(llm_providers, "require_llm", refuse)
    transcripts.summarize_due(db_session)  # must not raise
    assert db_session.query(NewsArticle).one().summary is None


def test_summarize_ignores_ordinary_articles(db_session, llm_stub):
    db_session.add(NewsArticle(ticker="CAT", url="https://example.com/a",
                               title="news", content="body"))
    db_session.commit()
    transcripts.summarize_due(db_session)
    assert llm_stub["calls"] == 0


def test_two_report_dates_for_one_quarter_fetch_once(db_session, av_stub):
    """A corrected report date leaves two dates in the window that map to the
    same fiscal quarter; a second insert would violate (ticker, url)
    uniqueness and crash the daily tick."""
    d1 = (date.today() - timedelta(days=2)).isoformat()
    d2 = (date.today() - timedelta(days=1)).isoformat()
    cache = {
        "fetched_at": "2000-01-01T00:00:00",
        "events": {"CAT": [d1, d2]},
        "fiscal_ends": {"CAT": {d1: "2026-06-30", d2: "2026-06-30"}},
    }
    db_session.add(Setting(key="earnings_calendar", value=json.dumps(cache)))
    db_session.add(Transaction(ticker="CAT", type=TxType.BUY, date=date(2025, 1, 2),
                               quantity=1, price=100))
    db_session.commit()
    av_stub["body"] = json.dumps({"transcript": [{"speaker": "CEO", "content": "Fine."}]})
    transcripts.fetch_due(db_session)
    assert len(av_stub["calls"]) == 1
    assert db_session.query(NewsArticle).count() == 1


def test_daily_stamp_survives_a_local_day_ahead_of_utc(db_session, av_stub, monkeypatch):
    import os
    import time

    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    try:
        seed(db_session)
        av_stub["body"] = json.dumps({"transcript": []})  # nothing to store yet
        transcripts.fetch_due(db_session)
        transcripts.fetch_due(db_session)
        assert len(av_stub["calls"]) == 1  # stamped once for the local day
    finally:
        os.environ.pop("TZ", None)
        time.tzset()
