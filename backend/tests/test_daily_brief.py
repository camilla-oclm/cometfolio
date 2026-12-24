from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.models import (
    AdvisorReport,
    DailyBrief,
    NewsArticle,
    Setting,
    Transaction,
    TxType,
)
from app.routers.daily_brief import generate_brief, get_brief
from app.services import daily_brief, llm_gate, llm_providers


def enable_llm(db):
    db.add(Setting(key="llm_enabled", value="1"))
    db.commit()


@pytest.fixture
def stub_chat(monkeypatch):
    """Patch llm_providers.chat; gating stays real."""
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


def seed(db, stub_market):
    """A priced two-sector book, MARKET + per-holding news, and an advisor
    report whose bottom line the brief should quote."""
    db.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 10),
                        quantity=10, price=100, fees=1),
            Transaction(ticker="XOM", type=TxType.BUY, date=date(2025, 2, 1),
                        quantity=5, price=100, fees=1),
            NewsArticle(
                ticker="MARKET", url="https://m.example/1",
                title="Fed holds rates", content="macro",
                sentiment="neutral", sentiment_score=0.0,
                sentiment_rationale="Wait and see",
                analyzed_at=datetime.now(timezone.utc),
            ),
            NewsArticle(
                ticker="AAPL", url="https://a.example/1", title="Chips rally",
                content="c", sentiment="bullish", sentiment_score=0.6,
                fetched_at=datetime.now(timezone.utc) - timedelta(hours=3),
            ),
            NewsArticle(
                ticker="AAPL", url="https://a.example/2", title="Old chip news",
                content="c", fetched_at=datetime.now(timezone.utc) - timedelta(days=9),
            ),
            NewsArticle(
                ticker="XOM", url="https://x.example/1", title="Crude slips",
                content="c", sentiment="bearish", sentiment_score=-0.4,
                fetched_at=datetime.now(timezone.utc) - timedelta(hours=5),
            ),
            AdvisorReport(
                kind="review", created_at=datetime(2026, 7, 20, tzinfo=timezone.utc),
                model="m", digest="d",
                content="## Prose\nBody.\n\n## Bottom line\nTrim the optics cluster.",
            ),
        ]
    )
    db.commit()
    stub_market["quotes"] = {
        "AAPL": {"price": 180.0, "prev_close": 178.0},
        "XOM": {"price": 110.0, "prev_close": 111.0},
    }
    stub_market["info"] = {
        "AAPL": {"shortName": "Apple", "sector": "Technology", "currency": "USD"},
        "XOM": {"shortName": "Exxon", "sector": "Energy", "currency": "USD"},
    }


def test_compose_packs_narrative_sectors_and_standing_view(db_session, stub_market):
    seed(db_session, stub_market)

    pack = daily_brief.compose(db_session)

    assert "MARKET NARRATIVE" in pack
    assert "Fed holds rates" in pack
    assert "OWNED SECTORS (by portfolio weight" in pack
    # Sectors carry their weights and only FRESH headlines (48h window).
    assert "- Technology (" in pack and "% of holdings)" in pack
    assert "* Chips rally [bullish]" in pack
    assert "* Crude slips [bearish]" in pack
    assert "Old chip news" not in pack
    # The advisor's standing view is quoted — the connective tissue.
    assert "THE ADVISER'S LATEST STANDING VIEW (review, 2026-07-20):" in pack
    assert "Trim the optics cluster." in pack


def test_daypart_buckets():
    assert daily_brief._daypart(7) == "morning"
    assert daily_brief._daypart(11) == "morning"
    assert daily_brief._daypart(12) == "midday"
    assert daily_brief._daypart(16) == "midday"
    assert daily_brief._daypart(17) == "evening"
    assert daily_brief._daypart(23) == "evening"


def test_framing_is_weekend_on_saturday_and_sunday():
    """The framing follows the calendar before the clock: a Saturday morning
    or a Sunday evening is a weekend wrap, a Friday evening an evening wrap."""
    assert daily_brief._framing(datetime(2026, 9, 5, 9, 0)) == "weekend"   # Sat
    assert daily_brief._framing(datetime(2026, 9, 6, 19, 0)) == "weekend"  # Sun
    assert daily_brief._framing(datetime(2026, 9, 4, 19, 0)) == "evening"  # Fri
    assert daily_brief._framing(datetime(2026, 9, 7, 8, 0)) == "morning"   # Mon
    assert daily_brief._DAYPART_HEADINGS["weekend"] == "Weekend wrap"


def test_compose_includes_the_days_tape(db_session, stub_market):
    """Value-weighted day moves, whole book + per sector, from the same
    cached quotes the holdings pass reads — sector-level like the rest."""
    seed(db_session, stub_market)

    pack = daily_brief.compose(db_session)

    assert "TODAY'S TAPE" in pack
    # AAPL 178->180 = +1.1% on $1800; XOM 111->110 = -0.9% on $550.
    assert "- Whole book: +0.6% today" in pack
    assert ": +1.1% today" in pack  # Technology
    assert ": -0.9% today" in pack  # Energy


def test_generate_frames_by_time_of_day(
    db_session, stub_market, stub_chat, monkeypatch
):
    """The system prompt carries the local-clock framing and the exact
    heading — an evening rewrite must not call itself a morning digest."""
    enable_llm(db_session)
    seed(db_session, stub_market)
    monkeypatch.setattr(daily_brief, "_framing", lambda now: "evening")
    stub_chat["answers"] = ["## Evening wrap — 29 July 2026\nTape."]

    daily_brief.generate(db_session)

    system = stub_chat["calls"][0][1]
    assert "short evening digest" in system
    assert "'## Evening wrap — " in system
    assert "no market session today" not in system


def test_generate_frames_the_weekend_as_a_wrap_of_the_week(
    db_session, stub_market, stub_chat, monkeypatch
):
    """On Saturday/Sunday the heading is the weekend wrap and the prompt
    tells the model there is no session, that the tape's day moves are
    the last session's, and to wrap the week for the sectors held."""
    enable_llm(db_session)
    seed(db_session, stub_market)
    monkeypatch.setattr(daily_brief, "_framing", lambda now: "weekend")
    stub_chat["answers"] = ["## Weekend wrap — 5 September 2026\nWeek."]

    daily_brief.generate(db_session)

    system = stub_chat["calls"][0][1]
    assert "'## Weekend wrap — " in system
    assert "no market session today" in system
    assert "LAST session's" in system
    assert "wrap of the week's tape" in system
    assert "Watch next week:" in system


def test_compose_degrades_without_market_news_and_errors_on_nothing(
    db_session, stub_market
):
    # Nothing stored at all -> a friendly error, no LLM spend implied.
    with pytest.raises(llm_providers.ProviderError, match="run a news sweep"):
        daily_brief.compose(db_session)

    # Holding news but no MARKET rows -> sector-only pack, no crash.
    seed(db_session, stub_market)
    db_session.query(NewsArticle).filter_by(ticker="MARKET").delete()
    db_session.commit()
    pack = daily_brief.compose(db_session)
    assert "no MARKET news stored yet" in pack
    assert "* Chips rally [bullish]" in pack


def test_generate_stores_one_per_day_and_replaces(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    seed(db_session, stub_market)
    stub_chat["answers"] = ["## The tape\nQuiet.\n\nWatch today: the Fed."]

    first = daily_brief.generate(db_session)

    assert first.date == date.today()
    assert first.model == "claude-haiku-5-5"  # the brief rides the News model
    assert first.content.startswith("## The tape")
    assert stub_chat["kwargs"][0]["think"] == "low"  # cheap by design
    assert stub_chat["kwargs"][0]["max_tokens"] == daily_brief.BRIEF_MAX_TOKENS
    assert daily_brief.today_exists(db_session) is True

    # Regenerating the same day replaces the row instead of adding one.
    stub_chat["answers"] = ["## The tape\nLouder.\n\nWatch today: CPI."]
    second = daily_brief.generate(db_session)
    assert second.id == first.id
    assert second.content.startswith("## The tape\nLouder")
    assert db_session.query(DailyBrief).count() == 1


def test_generate_empty_retries_without_thinking_then_errors(
    db_session, stub_market, stub_chat
):
    enable_llm(db_session)
    seed(db_session, stub_market)
    stub_chat["answers"] = ["", ""]

    with pytest.raises(llm_providers.ProviderError, match="empty brief"):
        daily_brief.generate(db_session)

    assert [k["think"] for k in stub_chat["kwargs"]] == ["low", False]
    assert db_session.query(DailyBrief).count() == 0


def test_routes_get_empty_history_and_specific_day(db_session, stub_market):
    out = get_brief(None, db_session)
    assert out.brief is None and out.dates == []

    yesterday = date.today() - timedelta(days=1)
    db_session.add_all(
        [
            DailyBrief(date=yesterday, model="m", content="old"),
            DailyBrief(date=date.today(), model="m", content="new"),
        ]
    )
    db_session.commit()

    out = get_brief(None, db_session)
    assert out.brief.content == "new"  # latest by default
    assert out.dates == [date.today(), yesterday]

    out = get_brief(yesterday, db_session)
    assert out.brief.content == "old"


def test_route_post_maps_gate_and_provider_errors(db_session, stub_market, stub_chat):
    # Provider off -> 503 with the friendly message.
    with pytest.raises(HTTPException) as exc:
        generate_brief(db_session)
    assert exc.value.status_code == 503

    # Gate held by another task -> 409, nothing spent.
    enable_llm(db_session)
    seed(db_session, stub_market)
    stub_chat["answers"] = ["never consumed"]
    with llm_gate.busy("a news sweep"):
        with pytest.raises(HTTPException) as exc:
            generate_brief(db_session)
    assert exc.value.status_code == 409
    assert stub_chat["answers"] == ["never consumed"]  # no call was spent


def test_today_exists_only_for_today(db_session):
    assert daily_brief.today_exists(db_session) is False
    db_session.add(
        DailyBrief(date=date.today() - timedelta(days=1), model="m", content="c")
    )
    db_session.commit()
    assert daily_brief.today_exists(db_session) is False
    db_session.add(DailyBrief(date=date.today(), model="m", content="c"))
    db_session.commit()
    assert daily_brief.today_exists(db_session) is True
