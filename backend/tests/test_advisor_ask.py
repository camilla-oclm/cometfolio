from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.models import (
    AdviceCall,
    AdvisorQuestion,
    AdvisorReport,
    NewsArticle,
    NewsBrief,
    Setting,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.advisor import ask, ask_history, delete_question
from app.schemas import AskRequest
from app.services import advisor, advisor_ask, llm_gate, llm_providers
from app.services.clock import local_date_of_utc


@pytest.fixture
def stub_chat(monkeypatch):
    """Patch only llm_providers.chat; gating stays real."""
    state = {"answers": [], "calls": [], "kwargs": []}

    def fake_chat(db, model, system, user, schema=None, **kwargs):
        llm_providers.require_llm(db)
        state["calls"].append((model, system, user))
        state["kwargs"].append(kwargs)
        answer = state["answers"].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    return state


def enable_llm(db):
    db.add(Setting(key="llm_enabled", value="1"))
    db.commit()


def seed_portfolio(db, stub_market):
    db.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 10),
                        quantity=10, price=100, fees=1),
            Transaction(ticker="MSFT", type=TxType.BUY, date=date(2025, 3, 5),
                        quantity=4, price=300, fees=1),
            WatchlistItem(ticker="NVDA", target_price=100, notes="wait for a dip"),
        ]
    )
    db.commit()
    stub_market["quotes"] = {
        "AAPL": {"price": 180.0, "prev_close": 178.0},
        "MSFT": {"price": 350.0, "prev_close": 351.0},
        "NVDA": {"price": 120.0, "prev_close": 119.0},
    }
    stub_market["info"] = {
        "AAPL": {"shortName": "Apple Inc.", "sector": "Technology", "currency": "USD"},
        "MSFT": {"shortName": "Microsoft", "sector": "Technology", "currency": "USD"},
    }


# ---------- prompt composition ----------


def test_shared_rules_reassemble_and_ask_swaps_only_the_contract():
    """The three-way split exists solely for ask: the lens prompts' shared
    middle must reassemble from the parts (a drift here silently forks the
    guards), and the ask system must carry the guard head/tail verbatim
    while swapping the report-format contract for the conversational one."""
    assert advisor._SHARED_RULES == (
        advisor._RULES_HEAD + advisor._REPORT_CONTRACT + advisor._RULES_TAIL
    )
    # The seams are sentence boundaries — no doubled or missing spaces.
    assert "'## Bottom line'. Write markdown prose" in advisor._SHARED_RULES
    assert "one action word per line. The digest's cash figure" in advisor._SHARED_RULES
    assert "  " not in advisor._SHARED_RULES
    # The first-mention company-name rule (the look-alike ticker guard) is
    # report-format wording — it belongs to the contract, not head or tail.
    assert "company name in parentheses" in advisor._REPORT_CONTRACT
    assert "company name in parentheses" not in advisor_ask.ASK_SYSTEM
    # The standing-calls acknowledgment rule is a shared guard — tail, so it
    # reaches every lens AND the conversational voice.
    assert "never silently contradict a standing call" in advisor._RULES_TAIL
    assert "never silently contradict a standing call" in advisor_ask.ASK_SYSTEM
    # Event dates and windows must land on trading days (2026-09-05: the
    # lenses wrote "to 2026-09-12", a Saturday) — a shared guard, tail.
    assert "must be a trading day, Monday to Friday" in advisor._RULES_TAIL
    assert "must be a trading day, Monday to Friday" in advisor_ask.ASK_SYSTEM

    # The review variant (one sizing voice, audit #1): same head and tail —
    # every guard still reaches review — around its own contract: verdicts
    # on the standing record, never sized orders.
    assert advisor._REVIEW_RULES == (
        advisor._RULES_HEAD + advisor._REVIEW_CONTRACT + advisor._RULES_TAIL
    )
    assert "'## Bottom line'. Write markdown prose" in advisor._REVIEW_RULES
    assert "  " not in advisor._REVIEW_RULES
    assert "risk desk, not the order desk" in advisor._REVIEW_CONTRACT
    assert advisor._REVIEW_CONTRACT not in advisor_ask.ASK_SYSTEM

    assert advisor._RULES_HEAD in advisor_ask.ASK_SYSTEM
    assert advisor._RULES_TAIL in advisor_ask.ASK_SYSTEM
    assert advisor._REPORT_CONTRACT not in advisor_ask.ASK_SYSTEM
    # The load-bearing guards reach the conversational voice too.
    assert "never recompute" in advisor_ask.ASK_SYSTEM
    assert "superlative" in advisor_ask.ASK_SYSTEM
    assert "CORE HOLD" in advisor_ask.ASK_SYSTEM
    assert "fresh cash" in advisor_ask.ASK_SYSTEM
    # …and the conversational contract replaces the report scaffolding.
    assert "not a report" in advisor_ask.ASK_SYSTEM
    assert "end with a section titled" not in advisor_ask.ASK_SYSTEM


def test_ask_routes_registered_before_parameterized():
    """"ask" must never parse as a report id (GET) or a kind (POST) — the
    literal routes have to be registered first, like /scorecard."""
    from app.routers.advisor import router

    def route_index(method: str, path: str) -> int:
        for i, r in enumerate(router.routes):
            if r.path == path and method in r.methods:
                return i
        raise AssertionError(f"{method} {path} not registered")

    assert route_index("GET", "/api/advisor/ask") < route_index(
        "GET", "/api/advisor/{report_id}"
    )
    assert route_index("POST", "/api/advisor/ask") < route_index(
        "POST", "/api/advisor/{kind}"
    )


# ---------- answering ----------


def test_ask_stores_exchange_and_builds_full_context(
    db_session, stub_market, stub_chat
):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["Hold AAPL — nothing in the digest argues for a change."]

    out = ask(AskRequest(question="  Should I sell AAPL?  "), db_session)

    assert out.id is not None
    assert out.model == "claude-opus-5-6"  # the Ask default
    assert out.question == "Should I sell AAPL?"  # stored stripped
    assert out.answer.startswith("Hold AAPL")
    stored = db_session.query(AdvisorQuestion).all()
    assert len(stored) == 1 and stored[0].answer == out.answer

    # Exactly one LLM call: a conversational answer is never
    # scorecard-extracted (standing calls come from reports alone).
    assert len(stub_chat["calls"]) == 1
    assert db_session.query(AdviceCall).count() == 0

    model, system, user = stub_chat["calls"][0]
    assert system == advisor_ask.ASK_SYSTEM
    # The context: full review digest (which carries the standing-calls
    # record exactly once — no separate track-record section, no second
    # scoring pass) + the lens memories + the question.
    assert "PORTFOLIO DIGEST" in user
    assert "PREVIOUS REVIEW REPORT (memory)" in user
    assert "OTHER LENS MEMORY" in user
    assert user.count("STANDING CALLS (the adviser's own open record)") == 1
    assert "YOUR TRACK RECORD" not in user
    assert "RECENT Q&A" in user
    assert "None yet — this is the first question." in user
    assert f"QUESTION ({date.today().isoformat()})" in user
    assert user.rstrip().endswith("Should I sell AAPL?")
    kwargs = stub_chat["kwargs"][0]
    assert kwargs["think"] == "high"
    assert kwargs["max_tokens"] == advisor_ask.ASK_MAX_TOKENS


def test_ask_embeds_lens_memory_and_scorecard(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    report = AdvisorReport(
        kind="moves", created_at=now, model="m", digest="d",
        content="Body.\n\n## Bottom line\nTrim AAPL by a third — bank the run.",
    )
    db_session.add(report)
    db_session.commit()
    db_session.add(
        AdviceCall(
            report_id=report.id, kind="moves", created_at=now,
            ticker="AAPL", action="trim", size_hint="by a third",
            rationale="stretched", price_at_call=175.0, currency="USD",
            horizon_date=date.today() + timedelta(days=30),
        )
    )
    db_session.commit()
    stub_chat["answers"] = ["Answer."]

    ask(AskRequest(question="What are you currently telling me to do?"), db_session)

    _, _, user = stub_chat["calls"][0]
    assert "Latest moves (" in user
    assert "Trim AAPL by a third — bank the run." in user
    assert "No moves or journal reports stored yet." not in user
    # The standing record rides the embedded review digest's STANDING CALLS
    # block (the ask surface no longer builds a second scorecard rendering).
    assert "- AAPL — TRIM by a third, made " in user
    assert "by moves" in user
    assert "affirmed ×1" in user
    follow_end = (local_date_of_utc(now) + timedelta(days=14)).isoformat()
    assert f"follow window to {follow_end}" in user
    assert "Record: no calls scored yet" in user  # no closes stubbed here
    assert "1 open, 0 followed, 0 ignored" in user


def test_ask_context_targets_news_to_the_question(db_session, stub_market):
    """The ask digest is question-targeted (audit #7): holdings the question
    names keep their full NEWS CONTEXT entry (headlines + brief), the rest
    collapse to their one-line rollup; a question naming nothing falls back
    to the top holdings by weight; a stored company name matches too."""
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    db_session.add_all(
        [
            NewsArticle(ticker="AAPL", url="u1", title="Apple beats", source="s",
                        content="c", sentiment="bullish", sentiment_score=0.8,
                        analyzed_at=now),
            NewsArticle(ticker="MSFT", url="u2", title="Windows wins", source="s",
                        content="c", sentiment="bullish", sentiment_score=0.5,
                        analyzed_at=now),
            NewsBrief(ticker="AAPL", model="m", article_count=1,
                      content="apple brief body"),
            NewsBrief(ticker="MSFT", model="m", article_count=1,
                      content="msft brief body"),
        ]
    )
    db_session.commit()

    ctx = advisor_ask.build_context(db_session, "Should I sell AAPL?")
    assert "full detail only for the names this question concerns" in ctx
    assert "* Apple beats [bullish]" in ctx
    assert "apple brief body" in ctx
    assert "- MSFT: 1 stored articles" in ctx  # the rollup line survives…
    assert "Windows wins" not in ctx           # …the detail collapses
    assert "msft brief body" not in ctx

    # Nothing named -> top-by-weight fallback keeps real context.
    ctx = advisor_ask.build_context(db_session, "What is my biggest risk?")
    assert "Apple beats" in ctx and "Windows wins" in ctx

    # A stored company name reaches the same focus as its symbol.
    db_session.add(AdviceCall(report_id=1, kind="moves", created_at=now,
                              ticker="MSFT", action="buy", name="Microsoft"))
    db_session.commit()
    ctx = advisor_ask.build_context(db_session, "Thoughts on microsoft?")
    assert "Windows wins" in ctx
    assert "Apple beats" not in ctx


def test_ask_embeds_recent_qa_trail_for_followups(db_session, stub_market, stub_chat):
    """The last HISTORY_TURNS exchanges ride along, oldest first, answers
    trimmed — so "and what about MSFT?" lands in context."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    base = datetime.now(timezone.utc)
    for i in range(1, 8):  # 7 stored: one more than the window
        db_session.add(
            AdvisorQuestion(
                created_at=base + timedelta(minutes=i), model="m",
                question=f"Q{i}-text?", answer=("A" * 2000) if i == 2 else f"A{i}.",
            )
        )
    db_session.commit()
    stub_chat["answers"] = ["Answer."]

    ask(AskRequest(question="and what about MSFT?"), db_session)

    _, _, user = stub_chat["calls"][0]
    assert "Q1-text?" not in user          # beyond the 6-turn window
    for i in range(2, 8):
        assert f"Q{i}-text?" in user
    assert user.index("Q2-text?") < user.index("Q7-text?")  # oldest first
    assert "…[trimmed]" in user            # the 2000-char answer was cut
    assert "None yet" not in user


def test_ask_follow_up_embeds_the_anchored_exchange_in_full(
    db_session, stub_market, stub_chat
):
    """↩ follow-up: the tapped exchange rides along explicitly — even after
    it has scrolled out of the 6-turn trail window — at its own larger cap,
    and the trail does not embed it a second time."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    base = datetime.now(timezone.utc)
    rows = []
    for i in range(1, 9):  # 8 stored: the oldest ones are beyond the window
        qa = AdvisorQuestion(
            created_at=base + timedelta(minutes=i), model="m",
            question=f"Q{i}-text?",
            answer=("A" * 2000) if i == 1 else f"A{i}.",
        )
        db_session.add(qa)
        rows.append(qa)
    db_session.commit()
    stub_chat["answers"] = ["Answer."]

    ask(
        AskRequest(question="why did you say wait there?", follow_up_id=rows[0].id),
        db_session,
    )

    _, _, user = stub_chat["calls"][0]
    assert "FOLLOWING UP" in user
    assert user.count("Q1-text?") == 1     # anchored once, not doubled via the trail
    # The 2000-char answer survives whole: past the trail's 1500 cap, under
    # the follow-up block's own 4000 cap.
    assert "A" * 2000 in user
    # The anchor sits between the trail and the question it feeds.
    assert user.index("Q7-text?") < user.index("FOLLOWING UP")
    assert user.index("FOLLOWING UP") < user.index("why did you say wait there?")


def test_ask_follow_up_on_a_deleted_exchange_is_422(
    db_session, stub_market, stub_chat
):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    with pytest.raises(HTTPException) as exc:
        ask(AskRequest(question="hm, and then?", follow_up_id=99999), db_session)
    assert exc.value.status_code == 422
    assert "no longer exists" in exc.value.detail


def test_ask_validation_and_provider_errors(db_session, stub_market, stub_chat):
    # Empty and oversized questions fail fast — before any key check.
    with pytest.raises(HTTPException) as exc:
        ask(AskRequest(question="   "), db_session)
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as exc:
        ask(AskRequest(question="x" * (advisor_ask.QUESTION_MAX_CHARS + 1)), db_session)
    assert exc.value.status_code == 422

    # Integration off -> 503 (before the empty-portfolio 422, like reports).
    with pytest.raises(HTTPException) as exc:
        ask(AskRequest(question="Anything?"), db_session)
    assert exc.value.status_code == 503

    # Key on but no transactions -> the digest's ValueError as 422.
    enable_llm(db_session)
    with pytest.raises(HTTPException) as exc:
        ask(AskRequest(question="Anything?"), db_session)
    assert exc.value.status_code == 422
    assert db_session.query(AdvisorQuestion).count() == 0


def test_ask_gate_busy_maps_to_409(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    llm_gate.acquire("a news sweep")
    try:
        with pytest.raises(HTTPException) as exc:
            ask(AskRequest(question="Busy?"), db_session)
        assert exc.value.status_code == 409
        assert "a news sweep" in exc.value.detail
    finally:
        llm_gate.release("a news sweep")
    assert stub_chat["calls"] == []  # refused before any spend


def test_ask_empty_answer_retries_with_lower_think_then_fails(
    db_session, stub_market, stub_chat
):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["<think>only scratchpad</think> \n", "  "]

    with pytest.raises(HTTPException) as exc:
        ask(AskRequest(question="Well?"), db_session)
    assert exc.value.status_code == 503

    assert len(stub_chat["calls"]) == 2
    assert stub_chat["kwargs"][0]["think"] == "high"
    assert stub_chat["kwargs"][1]["think"] == "low"  # the dialed-down retry
    assert db_session.query(AdvisorQuestion).count() == 0  # nothing stored

    # …and a retry that lands an answer stores normally.
    stub_chat["answers"] = ["", "Recovered answer."]
    out = ask(AskRequest(question="Well?"), db_session)
    assert out.answer == "Recovered answer."
    assert db_session.query(AdvisorQuestion).count() == 1


# ---------- history ----------


def test_ask_history_newest_first_and_delete(db_session):
    base = datetime.now(timezone.utc)
    for i in (1, 2, 3):
        db_session.add(
            AdvisorQuestion(
                created_at=base + timedelta(minutes=i), model="m",
                question=f"Q{i}?", answer=f"A{i}.",
            )
        )
    db_session.commit()

    out = ask_history(db_session)
    assert [q.question for q in out.questions] == ["Q3?", "Q2?", "Q1?"]

    first_id = out.questions[-1].id
    delete_question(first_id, db_session)
    assert [q.question for q in ask_history(db_session).questions] == ["Q3?", "Q2?"]

    with pytest.raises(HTTPException) as exc:
        delete_question(first_id, db_session)
    assert exc.value.status_code == 404
