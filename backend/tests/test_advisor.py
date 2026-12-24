from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi import HTTPException

from app.models import (
    AdviceCall,
    AdvisorReport,
    Candidate,
    CashFlow,
    NewsArticle,
    NewsBrief,
    PriceBar,
    SentimentSnapshot,
    Setting,
    Snapshot,
    Theme,
    TickerTheme,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.advisor import delete_report, generate_report, get_report, get_reports
from app.services import advice, advisor, llm_providers
from app.services.clock import local_date_of_utc

# A successful generate() is followed by the scorecard extraction pass, which
# reads the report's bottom line on the same stubbed chat — queue this answer
# for it.
NO_CALLS = '{"calls": []}'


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

    def fake_chat_full(db, model, system, user, schema=None, **kwargs):
        # The scorecard extractor reads the full response shape.
        return llm_providers.ChatResult(
            content=fake_chat(db, model, system, user, schema=schema, **kwargs),
            done_reason="stop",
        )

    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    monkeypatch.setattr(llm_providers, "chat_full", fake_chat_full)
    return state


def enable_llm(db):
    db.add(Setting(key="llm_enabled", value="1"))
    db.commit()


def seed_portfolio(db, stub_market):
    """Two priced holdings, one sell, a dividend and a watchlist row."""
    db.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 10),
                        quantity=10, price=100, fees=1),
            Transaction(ticker="MSFT", type=TxType.BUY, date=date(2025, 3, 5),
                        quantity=4, price=300, fees=1),
            Transaction(ticker="AAPL", type=TxType.SELL, date=date(2025, 9, 1),
                        quantity=2, price=150, fees=1),
            Transaction(ticker="AAPL", type=TxType.DIVIDEND, date=date(2026, 1, 15),
                        price=12),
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


def test_digest_normalizes_pence_watchlist_quote(db_session, stub_market):
    """A GBp (London pence) watchlist quote must be normalized to GBP in the
    shared digest, matching the scout pack and every other consumer — the raw
    pence price would read ~100x high and invert the distance-to-target."""
    seed_portfolio(db_session, stub_market)  # digest needs a portfolio to exist
    db_session.add(WatchlistItem(ticker="VOD.L", target_price=28.0, notes="uk telco"))
    db_session.commit()
    # Yahoo reports GBp; raw quote is in pence (2650 = £26.50). (Without info
    # or a stored currency a London quote is unpriced, never guessed.)
    stub_market["info"]["VOD.L"] = {"currency": "GBp"}
    stub_market["quotes"]["VOD.L"] = {"price": 2650.0, "prev_close": 2600.0}

    digest = advisor.build_digest(db_session)

    assert "- VOD.L: last 26.50 GBP, target 28.00 (5.7% to target)" in digest
    assert "2,650" not in digest      # the raw pence price never appears
    assert "-98.9%" not in digest     # nor the inverted distance it produced


def test_digest_theme_lines_carry_both_sides_of_the_split(
    db_session, stub_market
):
    """One computed line per theme: pct vs cap, held members, any dead
    entry that matches nothing held or watchlisted; then the holdings in NO
    theme (so the review desk can catch a newcomer never given one). Each
    holding and watchlist line names its theme."""
    seed_portfolio(db_session, stub_market)
    tech = Theme(name="megacap tech", cap_pct=10.0)
    chips = Theme(name="chips", cap_pct=None, color=1)
    db_session.add_all([tech, chips])
    db_session.flush()
    for t in ("AAPL", "GHOSTQ", "ZZZZ"):
        db_session.add(TickerTheme(ticker=t, theme_id=tech.id))
    db_session.add(TickerTheme(ticker="NVDA", theme_id=chips.id))
    # Held member with no quote: real exposure the sum can't count — the
    # digest must say so, and must NOT call it a dead entry.
    db_session.add(Transaction(ticker="GHOSTQ", type=TxType.BUY,
                               date=date(2026, 1, 5), quantity=1, price=50))
    db_session.commit()

    digest = advisor.build_digest(db_session)

    assert "Theme exposure — megacap tech:" in digest
    assert "ABOVE CAP" in digest             # AAPL alone far exceeds 10%
    assert "members held: AAPL" in digest
    assert "held but unpriced, excluded from the sum: GHOSTQ" in digest
    assert "dead entries?): ZZZZ" in digest
    # A theme with no member held is still measured (watched-only NVDA).
    assert "Theme exposure — chips: 0.0% | members held: none" in digest
    assert "Holdings in no theme (" in digest
    assert "MSFT" in digest.split("Holdings in no theme (")[1].splitlines()[0]
    # The per-line tags: a holding and a watched name carry their theme.
    assert "- AAPL (Apple Inc.) | Technology | theme: megacap tech | weight" in digest
    assert "- MSFT (" in digest and "theme: " not in digest.split("- MSFT (")[1].splitlines()[0]
    # The next report reads the weights back from these very lines: the theme
    # field once hid every themed name from "Weight shifts" (2026-12-22 review A5).
    assert {t for t, _ in advisor._PREV_WEIGHT.findall(digest)} == {"AAPL", "MSFT"}
    assert "(-16.7% to target) | theme: chips | note: wait for a dip" in digest


def test_digest_without_themes_has_no_theme_lines(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    digest = advisor.build_digest(db_session)
    assert "Theme exposure" not in digest
    assert "Holdings in no theme" not in digest
    assert "theme: " not in digest


def test_digest_covers_all_sections(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    db_session.add(
        NewsArticle(
            ticker="AAPL", url="https://x.com/1", title="Apple beats",
            fetched_at=datetime.now(timezone.utc), content="body",
            sentiment="bullish", sentiment_score=0.7,
        )
    )
    db_session.add(
        NewsBrief(
            ticker="AAPL", created_at=datetime.now(timezone.utc),
            model="m", article_count=3,
            content="Full brief body with the bottom line.",
        )
    )
    db_session.commit()

    digest = advisor.build_digest(db_session)

    for fragment in [
        "PORTFOLIO DIGEST",
        "TOTALS",
        "HOLDINGS (by weight",
        "- AAPL (Apple Inc.) | Technology",
        "first bought 2025-01-10",
        "PERFORMANCE & RISK",
        "Sector exposure: Technology 100.0%",
        "GOAL",
        "RECENT ACTIVITY",
        "SELL 2.0000 @ 150.00",
        "DIVIDEND total 12.00",
        "WATCHLIST",
        "- NVDA: last 120.00 USD, target 100.00 (-16.7% to target) | note: wait for a dip",
        "NEWS CONTEXT",
        "* Apple beats [bullish]",
        "Full brief body with the bottom line.",  # full brief, not a summary
        "- MSFT: no stored news",
    ]:
        assert fragment in digest, f"missing: {fragment}"


def test_digest_flags_core_holdings(db_session, stub_market):
    """A ticker in the core_holdings setting gets CORE HOLD on its holdings
    line and the section header explains the marker; the shared rules tell
    every lens what the marker means. Nothing is marked when unset."""
    seed_portfolio(db_session, stub_market)

    digest = advisor.build_digest(db_session)
    assert "CORE HOLD" not in digest  # unset -> unmarked

    db_session.add(Setting(key="core_holdings", value="AAPL"))
    db_session.commit()
    digest = advisor.build_digest(db_session)

    assert "; CORE HOLD = long-term position out of advice scope)" in digest
    aapl = next(l for l in digest.splitlines() if l.startswith("- AAPL"))
    msft = next(l for l in digest.splitlines() if l.startswith("- MSFT"))
    assert aapl.endswith("| CORE HOLD") and "CORE HOLD" not in msft
    # The rule the digest marker relies on rides in every lens's system prompt.
    assert "no buy, trim, exit or hold calls on a CORE HOLD" in advisor._SHARED_RULES


def test_digest_investor_policy_section(db_session, stub_market):
    """The stated mandate leads the digest (INVESTOR POLICY, ahead of the
    memory block so no cut can eat it), capped honestly; absent when unset —
    the adviser must not be handed an empty mandate to hallucinate around.
    The rule making it binding rides the shared HEAD, so every lens AND the
    ask voice inherit it."""
    seed_portfolio(db_session, stub_market)

    digest = advisor.build_digest(db_session)
    assert "INVESTOR POLICY" not in digest  # unset -> no section

    db_session.add(Setting(
        key="investor_policy",
        value="Max 10% per position. Keep >= $200 cash. No leveraged ETFs.",
    ))
    db_session.commit()
    digest = advisor.build_digest(db_session)

    assert "INVESTOR POLICY (the client's standing mandate, stated in Settings)" in digest
    assert "No leveraged ETFs." in digest
    assert digest.index("INVESTOR POLICY") < digest.index("PREVIOUS REVIEW REPORT")
    assert "the mandate outranks your own taste" in advisor._RULES_HEAD

    # Over-long policies are cut with an honest marker, not silently.
    db_session.query(Setting).filter_by(key="investor_policy").update(
        {"value": "x" * (advisor.POLICY_EMBED_MAX_CHARS + 500)}
    )
    db_session.commit()
    digest = advisor.build_digest(db_session)
    section = digest.split("INVESTOR POLICY")[1].split("PREVIOUS")[0]
    assert "[…]" in section
    assert len(section) < advisor.POLICY_EMBED_MAX_CHARS + 200


def test_investor_policy_setting_roundtrip(db_session):
    from app.routers.settings import SettingsUpdate, get_setting, update_settings

    out = update_settings(
        SettingsUpdate(investor_policy="  Max 10% per position.  "), db_session
    )
    assert out.investor_policy == "Max 10% per position."  # stored trimmed
    assert get_setting(db_session, "investor_policy") == "Max 10% per position."

    out = update_settings(SettingsUpdate(investor_policy=""), db_session)
    assert out.investor_policy == ""


def test_core_holdings_setting_normalizes_and_validates(db_session):
    from app.routers.settings import SettingsUpdate, update_settings

    out = update_settings(SettingsUpdate(core_holdings="btc-usd, vwce.de"), db_session)
    assert out.core_holdings == "BTC-USD, VWCE.DE"
    assert advisor.core_holdings(db_session) == {"BTC-USD", "VWCE.DE"}

    with pytest.raises(HTTPException) as exc:
        update_settings(SettingsUpdate(core_holdings="not a ticker!"), db_session)
    assert exc.value.status_code == 422

    out = update_settings(SettingsUpdate(core_holdings=""), db_session)
    assert out.core_holdings == "" and advisor.core_holdings(db_session) == set()


def test_digest_without_transactions_raises(db_session, stub_market):
    with pytest.raises(ValueError, match="No transactions"):
        advisor.build_digest(db_session)
    with pytest.raises(HTTPException) as exc:
        generate_report("review", db_session)
    assert exc.value.status_code == 503  # gating fires before the digest

    enable_llm(db_session)
    with pytest.raises(HTTPException) as exc:
        generate_report("review", db_session)
    assert exc.value.status_code == 422


def test_generate_stores_report_with_digest(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["## Driving forces\nProse.\n\n## Bottom line\nNet.", NO_CALLS]

    report = advisor.generate(db_session, "review")

    assert report.id is not None
    assert report.kind == "review"
    assert report.model == "claude-sonnet-5-6"  # the Advisor default
    assert report.content.startswith("## Driving forces")
    assert "PORTFOLIO DIGEST" in report.digest
    # The model received the review framing and exactly the stored digest.
    model, system, user = stub_chat["calls"][0]
    assert system == advisor.REVIEW_SYSTEM
    assert user == report.digest
    kwargs = stub_chat["kwargs"][0]
    assert kwargs["think"] == "high"
    assert kwargs["max_tokens"] >= 8_000

    out = get_reports(db_session)
    assert [r.id for r in out.reports] == [report.id]
    assert out.llm_enabled is True and out.llm_ready is True


def test_generate_unknown_kind_and_router_404(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    with pytest.raises(ValueError, match="Unknown analysis kind"):
        advisor.generate(db_session, "horoscope")
    with pytest.raises(HTTPException) as exc:
        generate_report("horoscope", db_session)
    assert exc.value.status_code == 404


def test_premortem_folded_into_review(db_session, stub_market):
    # premortem is no longer a separate kind — its guidance lives in review.
    assert "premortem" not in advisor.KINDS
    assert not hasattr(advisor, "PREMORTEM_SYSTEM")
    assert "pre-mortem" in advisor.REVIEW_SYSTEM.lower()
    with pytest.raises(HTTPException) as exc:
        generate_report("premortem", db_session)
    assert exc.value.status_code == 404


def test_retired_kinds_404(db_session):
    """The 2026-07-28 consolidation: rotate+scout merged into moves,
    letter+audit into journal (and the older premortem/prospector folds
    stay retired). Old kinds 404 at the router; the old prompt constants
    are gone as module attributes."""
    for old in ("premortem", "prospector", "audit", "letter", "scout", "rotate"):
        assert old not in advisor.KINDS
        with pytest.raises(HTTPException) as exc:
            generate_report(old, db_session)
        assert exc.value.status_code == 404
    for gone in ("AUDIT_SYSTEM", "LETTER_SYSTEM", "SCOUT_SYSTEM", "ROTATE_SYSTEM"):
        assert not hasattr(advisor, gone)
    assert sorted(advisor.KINDS) == ["journal", "moves", "review"]


def test_generate_empty_answer_retries_once_then_stores_nothing(
    db_session, stub_market, stub_chat
):
    """An empty answer is retried once (identical call — nothing was stored);
    only a second empty answer fails the generation."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["<think>only scratchpad</think> \n", "  "]

    with pytest.raises(llm_providers.ProviderError, match="empty report"):
        advisor.generate(db_session, "review")

    assert len(stub_chat["calls"]) == 2  # the retry actually happened
    assert advisor.list_reports(db_session) == []


def test_generate_recovers_from_one_empty_answer(db_session, stub_market, stub_chat):
    """One model flake (empty content on a normal stop) must not lose the
    lens — the production case: a One Button run's letter step died on this."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["", "## Bottom line\nAll good.", NO_CALLS]

    # A sizing kind: review skips extraction, which would hide the third call.
    report = advisor.generate(db_session, "moves")

    assert len(stub_chat["calls"]) == 3  # empty, the retry, then extraction
    assert report.content == "## Bottom line\nAll good."
    # Both attempts sent the same digest — the retry re-ran, not re-built.
    assert stub_chat["calls"][0][2] == stub_chat["calls"][1][2] == report.digest


def test_generate_empty_retry_dials_thinking_down(db_session, stub_market, stub_chat):
    """The diagnosed budget failure: at think=max the reasoning trace can eat
    the whole shared token budget before any answer comes out — an identical
    retry dies on the same wall. The second attempt must lower the think level
    so an answer fits; the first keeps the configured level."""
    enable_llm(db_session)
    db_session.add(Setting(key="advisor_think", value="max"))
    db_session.commit()
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["", "## Bottom line\nDone.", NO_CALLS]

    advisor.generate(db_session, "journal")

    assert stub_chat["kwargs"][0]["think"] == "max"
    assert stub_chat["kwargs"][1]["think"] == "low"


def test_gating_and_router_503(db_session, stub_market, stub_chat):
    seed_portfolio(db_session, stub_market)
    with pytest.raises(llm_providers.ProviderError, match="disabled"):
        advisor.generate(db_session, "review")
    with pytest.raises(HTTPException) as exc:
        generate_report("review", db_session)
    assert exc.value.status_code == 503


def test_reports_listed_newest_first(db_session):
    for i in range(2):
        db_session.add(
            AdvisorReport(
                kind="review", created_at=datetime.now(timezone.utc),
                model="m", digest=f"d{i}", content=f"c{i}",
            )
        )
    db_session.commit()
    out = get_reports(db_session)
    assert [r.id for r in out.reports] == [2, 1]
    assert out.llm_enabled is False


def test_digest_context_parses_header_fields():
    digest = (
        "PORTFOLIO DIGEST — 2026-07-21, base currency EUR\n\nTOTALS\n"
        "Holdings value: 12,345.67 EUR across 8 positions | invested capital: "
        "10,000.00 EUR\n"
        "Unrealized P&L: 2,345.67 EUR (23.46%) — price effect 2,000.00, "
        "FX effect 345.67\n"
        "No live price for: ABC, XYZ — excluded from value figures above\n"
    )
    assert advisor.digest_context(digest) == {
        "digest_as_of": "2026-07-21",
        "digest_snapshot": "12,345.67 EUR · 8 positions · unrealized 23.46%",
        "digest_unpriced": "ABC, XYZ",
    }
    # Degrades to Nones on anything unrecognized (e.g. legacy or stub digests).
    assert advisor.digest_context("not a digest") == {
        "digest_as_of": None,
        "digest_snapshot": None,
        "digest_unpriced": None,
    }


def test_list_rows_summarize_digest_and_detail_route_serves_it(
    db_session, stub_market, stub_chat
):
    """I4: the list response carries a small parsed summary instead of the full
    digest (100k+ chars per report); GET /api/advisor/{id} serves the digest."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["## Bottom line\nNet.", NO_CALLS]
    report = advisor.generate(db_session, "review")

    out = get_reports(db_session)
    row = out.reports[0]
    assert set(row.model_dump()) == {
        "id", "kind", "created_at", "model", "content",
        "digest_as_of", "digest_snapshot", "digest_unpriced", "diff",
    }
    assert row.digest_as_of == date.today().isoformat()
    assert "2 positions" in row.digest_snapshot
    assert row.digest_unpriced is None  # every holding is priced in this seed

    full = get_report(report.id, db_session)
    assert full.digest == report.digest
    assert full.content == report.content
    with pytest.raises(HTTPException) as exc:
        get_report(report.id + 999, db_session)
    assert exc.value.status_code == 404


# ---------- Journal lens: quarterly letter + conduct audit ----------

def test_journal_digest_has_full_log_and_realized(db_session, stub_market):
    seed_portfolio(db_session, stub_market)

    digest = advisor.build_digest(db_session, "journal")

    for fragment in [
        "FULL TRADE LOG",
        "- 2025-01-10 AAPL: BUY 10.0000 @ 100.00, fees 1.00",
        "- 2025-03-05 MSFT: BUY 4.0000 @ 300.00, fees 1.00",
        "- 2025-09-01 AAPL: SELL 2.0000 @ 150.00, fees 1.00",
        "- 2026-01-15 AAPL: DIVIDEND total 12.00",
        "REALIZED OUTCOMES",
        # AAPL: proceeds 2*150-1=299 minus cost 2*100.1=200.2 -> +98.80, still held.
        "- AAPL: realized 98.80 USD from 1 sell(s) after 1 buy(s) — still holding part of it",
        # Fees: AAPL buy 1 + AAPL sell 1 + MSFT buy 1 = 3.00.
        "Total fees paid across the whole history: 3.00 USD",
    ]:
        assert fragment in digest, f"missing: {fragment}"

    # The shared digest (review) must NOT carry the journal-only sections.
    assert "FULL TRADE LOG" not in advisor.build_digest(db_session, "review")


def test_journal_digest_windows_period(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    start = advisor._months_ago(date.today(), advisor.LETTER_PERIOD_MONTHS)
    in_window = date.today()
    db_session.add_all(
        [
            # A decision inside the window, and a snapshot/flow to anchor it.
            Transaction(ticker="AAPL", type=TxType.BUY, date=in_window,
                        quantity=1, price=200, fees=0),
            Snapshot(date=start + timedelta(days=1), currency="USD",
                     total_value=1000, cost_basis=900),
            CashFlow(date=in_window, amount=500, currency="USD", notes="top-up"),
        ]
    )
    db_session.commit()

    digest = advisor.build_digest(db_session, "journal")

    assert f"PERIOD COVERED: {start.isoformat()} ->" in digest
    assert "Holdings value 1,000.00 ->" in digest
    assert "Net external cash this period: 500.00 USD across 1 flow(s)" in digest
    # No market history in the stub -> the TWR line degrades, not crashes.
    assert "not enough price history in the window" in digest
    # First journal, so the memory block says so instead of comparing.
    assert "This is the first journal report" in digest

    # The window decisions list holds the recent trade, not the old ones.
    decisions = digest.split("DECISIONS THIS PERIOD")[1].split("NEWS DEVELOPMENTS")[0]
    assert f"- {in_window.isoformat()} AAPL: BUY 1.0000 @ 200.00" in decisions
    assert "2025-01-10" not in decisions  # the original buy is out of the window


def test_journal_memory_feeds_previous_bottom_line(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    db_session.add(
        AdvisorReport(
            kind="journal", created_at=datetime(2026, 3, 31, tzinfo=timezone.utc),
            model="m", digest="d",
            content="## The quarter\nProse.\n\n## Bottom line\nWatch the rate path.",
        )
    )
    db_session.commit()

    digest = advisor.build_digest(db_session, "journal")

    assert "PREVIOUS JOURNAL REPORT (memory)" in digest
    assert "Dated 2026-03-31" in digest
    assert "Watch the rate path." in digest
    assert "WHAT CHANGED since 2026-03-31" in digest
    assert "This is the first journal report" not in digest


def test_generate_moves_and_journal_store_with_framing(
    db_session, stub_market, stub_chat, monkeypatch
):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    monkeypatch.setattr(
        advisor.technicals,
        "quick_signals",
        lambda ticker: {"trend": "up", "rsi14": 55.0, "vs_sma200_pct": 8.0},
    )
    stub_chat["answers"] = [
        "## The book\nOne list.\n\n## Bottom line\nTrim MSFT, buy NVDA.",
        NO_CALLS,
        "## The quarter\nDear you.\n\n## Bottom line\nStay the course.",
        NO_CALLS,
    ]

    moves = advisor.generate(db_session, "moves")
    journal = advisor.generate(db_session, "journal")

    assert moves.kind == "moves"
    for section in ("HOLDINGS SIGNALS", "WATCHLIST RESEARCH", "MARKET NARRATIVE"):
        assert section in moves.digest, f"moves digest missing {section}"
    # The discovery pool never reaches the moves desk — candidates enter
    # only through the investor's own promote (2026-08-06).
    assert "DISCOVERY CANDIDATES" not in moves.digest
    assert journal.kind == "journal"
    assert "PERIOD COVERED" in journal.digest
    assert "FULL TRADE LOG" in journal.digest
    # Each lens received its own system framing and its own digest, and the
    # revived scorecard extraction followed each store — reading only the
    # report's bottom-line text.
    assert stub_chat["calls"][0][1] == advisor.MOVES_SYSTEM
    assert stub_chat["calls"][0][2] == moves.digest
    assert stub_chat["calls"][1][1] == advice.EXTRACT_SYSTEM
    assert stub_chat["calls"][1][2] == (
        f"Report dated {local_date_of_utc(moves.created_at).isoformat()}:\nTrim MSFT, buy NVDA."
    )
    assert stub_chat["calls"][2][1] == advisor.JOURNAL_SYSTEM
    assert stub_chat["calls"][2][2] == journal.digest
    assert stub_chat["calls"][3][1] == advice.EXTRACT_SYSTEM
    assert stub_chat["calls"][3][2] == (
        f"Report dated {local_date_of_utc(journal.created_at).isoformat()}:\nStay the course."
    )


def test_list_reports_keeps_full_history(db_session):
    # The whole point is a longitudinal journal — nothing is silently evicted.
    for i in range(12):
        db_session.add(
            AdvisorReport(kind="review", model="m", digest="d", content=f"r{i}")
        )
    db_session.commit()

    reports = advisor.list_reports(db_session)
    assert len(reports) == 12
    assert reports[0].content == "r11"  # newest first


def test_delete_report_removes_one_and_404s_when_missing(db_session):
    report = AdvisorReport(kind="review", model="m", digest="d", content="c")
    db_session.add(report)
    db_session.commit()
    db_session.refresh(report)
    report_id = report.id

    delete_report(report_id, db_session)  # 204, no body
    assert advisor.list_reports(db_session) == []

    with pytest.raises(HTTPException) as exc:
        delete_report(report_id, db_session)
    assert exc.value.status_code == 404


# ---------- Moves lens: sell side + buy side as one book ----------

def test_moves_digest_has_holdings_signals(db_session, stub_market, monkeypatch):
    seed_portfolio(db_session, stub_market)
    # quick_signals reaches market_data.get_history (unstubbed) — pin it.
    monkeypatch.setattr(
        advisor.technicals,
        "quick_signals",
        lambda ticker: {"trend": "up", "rsi14": 55.0, "vs_sma200_pct": 8.0},
    )
    # A sentiment flip on AAPL: prior snapshot bullish, newest bearish.
    today = date.today()
    db_session.add_all(
        [
            NewsArticle(
                ticker="AAPL", url="https://x.com/a", title="Apple slips",
                fetched_at=datetime.now(timezone.utc), content="b",
                sentiment="bearish", sentiment_score=-0.4,
            ),
            SentimentSnapshot(ticker="AAPL", date=today - timedelta(days=2),
                              label="bullish", avg_score=0.5, analyzed=3),
            SentimentSnapshot(ticker="AAPL", date=today - timedelta(days=1),
                              label="bearish", avg_score=-0.4, analyzed=2),
        ]
    )
    db_session.commit()

    digest = advisor.build_digest(db_session, "moves")

    assert "HOLDINGS SIGNALS" in digest
    signals = digest.split("HOLDINGS SIGNALS")[1]
    assert "- AAPL: weight" in signals and "unrealized" in signals
    assert "technicals: trend up, RSI(14) 55.0, 8.0% vs 200-day" in signals
    assert "FLIPPED from bullish" in signals
    assert "- MSFT: weight" in signals  # every held position gets a signal line
    # …and the buy side rides in the same digest: one book, both sides.
    assert "WATCHLIST RESEARCH" in digest
    # Macro context yes — the discovery pool, never: candidates reach this
    # desk only through the investor's own promote (2026-08-06).
    assert "MARKET NARRATIVE" in digest
    assert "DISCOVERY CANDIDATES" not in digest

    # The shared review digest must NOT carry the moves-only sections.
    review = advisor.build_digest(db_session, "review")
    assert "HOLDINGS SIGNALS" not in review
    assert "WATCHLIST RESEARCH" not in review
    assert "MARKET NARRATIVE" not in review


def test_generate_moves_stores_with_framing(db_session, stub_market, stub_chat, monkeypatch):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    monkeypatch.setattr(
        advisor.technicals,
        "quick_signals",
        lambda ticker: {"trend": "down", "rsi14": 70.0, "vs_sma200_pct": -3.0},
    )
    stub_chat["answers"] = ["## Trims\nCut MSFT.\n\n## Bottom line\nTrim MSFT, hold AAPL.", NO_CALLS]

    report = advisor.generate(db_session, "moves")

    assert report.kind == "moves"
    assert report.model == "claude-sonnet-5-6"  # the Advisor default
    assert "HOLDINGS SIGNALS" in report.digest
    _model, system, user = stub_chat["calls"][0]
    assert system == advisor.MOVES_SYSTEM
    assert user == report.digest
    assert stub_chat["kwargs"][0]["think"] == "high"


def test_brief_lines_embeds_the_bottom_line_not_a_prefix():
    """A stored brief's '## Bottom line' IS its conclusion. Embedding that
    instead of a 4k head-slice is what keeps the scout digest inside budget —
    every stored brief exceeds the prefix cap, so prefixes meant ~100k of
    half-finished reasoning crowding later sections out of the payload."""
    body = "## Working out\n" + ("x" * 20_000) + "\n## Bottom line\nBuy the dip."
    brief = NewsBrief(
        ticker="AAPL", content=body, model="m",
        created_at=datetime(2026, 7, 25, tzinfo=timezone.utc), article_count=3,
    )
    lines = advisor._brief_lines("AAPL", brief)
    assert lines[-1] == "Buy the dip."
    assert "x" * 100 not in "\n".join(lines)


def test_brief_lines_falls_back_to_a_prefix_without_a_bottom_line():
    """Older briefs (or a model that ignored the format) have no heading —
    those must still be embedded, just cut, rather than vanishing."""
    brief = NewsBrief(
        ticker="AAPL", content="y" * 20_000, model="m",
        created_at=datetime(2026, 7, 25, tzinfo=timezone.utc), article_count=1,
    )
    body = advisor._brief_lines("AAPL", brief)[-1]
    assert advisor.BRIEF_TRUNCATED_MARKER in body
    assert len(body) <= advisor.BRIEF_EMBED_MAX_CHARS + len(advisor.BRIEF_TRUNCATED_MARKER) + 1


def test_memory_block_capped_bottom_line(db_session, stub_market):
    """A pathological previous bottom line cannot blow up the digest head —
    it gets the same embed cap + marker as briefs."""
    seed_portfolio(db_session, stub_market)
    db_session.add(
        AdvisorReport(
            kind="review", created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
            model="m", digest="d",
            content="## Bottom line\n" + "z" * 20_000,
        )
    )
    db_session.commit()

    digest = advisor.build_digest(db_session, "review")
    memory = digest.split("PREVIOUS REVIEW REPORT (memory)")[1].split("WHAT CHANGED")[0]
    assert advisor.BRIEF_TRUNCATED_MARKER in memory
    assert "z" * (advisor.BRIEF_EMBED_MAX_CHARS + 10) not in memory


# ---------- Memory + WHAT CHANGED + material_change ----------

def age_all_timestamps(db, when: datetime) -> None:
    """Backdate created_at/added_at on seeded rows so 'since the previous
    report' deltas are driven only by rows a test adds afterwards."""
    for t in db.query(Transaction).all():
        t.created_at = when
    for w in db.query(WatchlistItem).all():
        w.added_at = when
    db.commit()


def seed_prev_report(db, kind: str, when: datetime, digest: str = "d",
                     content: str = "## Bottom line\nPrior verdict.") -> AdvisorReport:
    report = AdvisorReport(kind=kind, created_at=when, model="m",
                           digest=digest, content=content)
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def test_memory_block_first_run_and_delta_run(db_session, stub_market):
    seed_portfolio(db_session, stub_market)

    first = advisor.build_digest(db_session, "review")
    assert "PREVIOUS REVIEW REPORT (memory)" in first
    assert "This is the first review report" in first
    assert "WHAT CHANGED" not in first
    # TOTALS still leads (digest_context scans the head only).
    assert first.index("TOTALS") < first.index("PREVIOUS REVIEW REPORT")
    assert advisor.digest_context(first)["digest_as_of"] == date.today().isoformat()

    seed_prev_report(
        db_session, "review", datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
    )
    delta = advisor.build_digest(db_session, "review")
    assert "Dated 2026-07-18; its bottom line was:" in delta
    assert "Prior verdict." in delta
    assert "WHAT CHANGED since 2026-07-18" in delta
    assert "This is the first review report" not in delta


def test_moves_prompt_hold_watch_lines_are_not_carried_forward():
    """2026-09-09: twelve consecutive Moves reports restated the same
    hold/watch lines — the prompt now says a hold or watch line is that
    day's remark, written only for a reason and never carried forward."""
    assert "never carried forward for its own sake" in advisor.MOVES_SYSTEM
    assert "stands a standing call down" in advisor.MOVES_SYSTEM
    assert "a name with nothing to say today gets no line" in advisor.MOVES_SYSTEM


def test_memory_block_splits_moves_calls_from_hold_watch_remarks(db_session, stub_market):
    """The Moves memory embed separates the calls the tracker scores from
    that day's hold/watch remarks; prose and leftover lines stay with the
    calls verbatim; other lenses keep the block whole."""
    seed_portfolio(db_session, stub_market)
    seed_prev_report(
        db_session, "moves", datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc),
        content=(
            "## Bottom line\n"
            "Nothing new on the sell side.\n"
            "- MRK (Merck) — exit full position at market; window to 2026-09-10.\n"
            "- SBUX (Starbucks) — hold; nothing to add before the results on 2026-09-16.\n"
            "- CSCO (CSCO Holding) — buy ~$100 toward sup 1,318.40.\n"
            "- UPS (United Parcel) — watch; not above the 4.60 target.\n"
            "- NVDA — sell half into strength.\n"
        ),
    )
    digest = advisor.build_digest(db_session, "moves")
    memory = digest.split("PREVIOUS MOVES REPORT (memory)")[1].split("WHAT CHANGED")[0]
    assert "Dated 2026-09-08; its bottom line was:" in memory
    calls_at = memory.index(advisor.MEMORY_CALLS_LABEL)
    remarks_at = memory.index(advisor.MEMORY_REMARKS_LABEL)
    assert calls_at < remarks_at
    calls = memory[calls_at:remarks_at]
    remarks = memory[remarks_at:]
    for line in ("Nothing new on the sell side.", "MRK (Merck) — exit", "CSCO (CSCO Holding) — buy", "NVDA — sell half"):
        assert line in calls and line not in remarks
    for line in ("SBUX (Starbucks) — hold", "UPS (United Parcel) — watch"):
        assert line in remarks and line not in calls

    # Another lens: the block is unchanged, whole.
    seed_prev_report(
        db_session, "review", datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc),
        content="## Bottom line\nagree: MRK exit — fine.\nwatch: SBUX print.",
    )
    review = advisor.build_digest(db_session, "review")
    review_memory = review.split("PREVIOUS REVIEW REPORT (memory)")[1].split("WHAT CHANGED")[0]
    assert advisor.MEMORY_CALLS_LABEL not in review_memory
    assert "agree: MRK exit — fine." in review_memory


def test_what_changed_lines(db_session, stub_market):
    """Each computed delta line, driven by seeded rows: trades, stored-close
    moves, flips, watchlist adds + target crossings, pool changes, value
    then->now, weight shifts parsed from the previous digest."""
    seed_portfolio(db_session, stub_market)
    prev_at = datetime.now(timezone.utc) - timedelta(days=10)
    prev_date = prev_at.date()
    age_all_timestamps(db_session, prev_at - timedelta(days=1))
    # The previous digest carries AAPL at 30% — today it computes ~50.7%.
    prev_digest = (
        "PORTFOLIO DIGEST — old\n"
        "- AAPL (Apple Inc.) | Technology | weight 30.0% | 8.0000 @ avg 100.00\n"
        "- MSFT (Microsoft) | Technology | weight 49.3% | 4.0000 @ avg 300.00\n"
    )
    seed_prev_report(db_session, "review", prev_at, digest=prev_digest)

    today = date.today()
    db_session.add_all(
        [
            # A trade recorded after the previous report (created_at is now).
            Transaction(ticker="MSFT", type=TxType.BUY, date=today,
                        quantity=1, price=333, fees=0),
            # Stored closes: AAPL +15% since; NVDA crosses its 100 target.
            PriceBar(ticker="AAPL", date=prev_date - timedelta(days=3), close=100.0),
            PriceBar(ticker="AAPL", date=today - timedelta(days=1), close=115.0),
            PriceBar(ticker="NVDA", date=prev_date - timedelta(days=3), close=90.0),
            PriceBar(ticker="NVDA", date=today - timedelta(days=1), close=120.0),
            # A sentiment flip inside the window.
            SentimentSnapshot(ticker="AAPL", date=today - timedelta(days=3),
                              label="bullish", avg_score=0.5, analyzed=3),
            SentimentSnapshot(ticker="AAPL", date=today - timedelta(days=1),
                              label="bearish", avg_score=-0.4, analyzed=2),
            # Watchlist add + pool changes after the previous report.
            WatchlistItem(ticker="AMD", target_price=200.0),
            Candidate(ticker="NEWC", source="gap", status="new"),
            Candidate(ticker="GONE", source="gap", status="promoted",
                      created_at=prev_at - timedelta(days=2),
                      resolved_at=datetime.now(timezone.utc)),
            # A value anchor at the previous report date.
            Snapshot(date=prev_date - timedelta(days=1), currency="USD",
                     total_value=1000.0, cost_basis=900.0),
        ]
    )
    db_session.commit()

    digest = advisor.build_digest(db_session, "review")
    changed = digest.split("WHAT CHANGED since")[1].split("HOLDINGS (by weight")[0]

    assert "Trades recorded since (1):" in changed
    assert f"- {today.isoformat()} MSFT: BUY 1.0000 @ 333.00" in changed
    assert "AAPL +15.0%" in changed
    assert "Sentiment flips since: AAPL bullish -> bearish" in changed
    assert "added AMD (target 200.00)" in changed
    assert "NVDA crossed its target price" in changed
    assert "1 new discovery candidate(s)" in changed
    assert "GONE promoted to the watchlist" in changed
    assert "Holdings value then -> now: 1,000.00 ->" in changed
    # Both names shifted over 1pp (the extra MSFT share moved both weights):
    # AAPL 30.0 -> 45.1, MSFT 49.3 -> 54.9, parsed from the previous digest.
    assert "AAPL 30.0% -> 45.1%" in changed
    assert "MSFT 49.3% -> 54.9%" in changed


def test_what_changed_anchor_excludes_prev_report_day(db_session, stub_market):
    """The then-anchor is the last close STRICTLY before the previous
    report's date: reports run in the morning, so a close dated on that
    report's own day landed after it was written and belongs to this
    window. With the old <= anchor this window was empty and every name
    rendered +0.0% (the 2026-08-04 all-flat digests)."""
    seed_portfolio(db_session, stub_market)
    prev_at = datetime.now(timezone.utc) - timedelta(days=1)
    prev_date = local_date_of_utc(prev_at)
    age_all_timestamps(db_session, prev_at - timedelta(days=1))
    seed_prev_report(db_session, "review", prev_at)
    db_session.add_all([
        PriceBar(ticker="AAPL", date=prev_date - timedelta(days=3), close=100.0),
        # Landed the evening after the morning report -> inside the window.
        PriceBar(ticker="AAPL", date=prev_date, close=112.0),
    ])
    db_session.commit()

    digest = advisor.build_digest(db_session, "review")
    changed = digest.split("WHAT CHANGED since")[1].split("HOLDINGS (by weight")[0]
    assert "AAPL +12.0%" in changed
    # The gate shares the helper, so the same move wakes the lens.
    assert "AAPL moved +12.0%" in advisor.material_change(db_session, "review")


def test_what_changed_unticked_store_says_so(db_session, stub_market):
    """A rerun before any new close lands (same-day second press) must say
    the store has not ticked — not list every holding at +0.0% — and the
    gate must stay quiet. Once one name's close lands, it renders alongside
    a count of the names still waiting."""
    seed_portfolio(db_session, stub_market)
    prev_at = datetime.now(timezone.utc)
    prev_date = local_date_of_utc(prev_at)
    age_all_timestamps(db_session, prev_at - timedelta(days=1))
    seed_prev_report(db_session, "review", prev_at)
    db_session.add_all([
        PriceBar(ticker="AAPL", date=prev_date - timedelta(days=1), close=100.0),
        PriceBar(ticker="MSFT", date=prev_date - timedelta(days=1), close=300.0),
    ])
    db_session.commit()

    digest = advisor.build_digest(db_session, "review")
    changed = digest.split("WHAT CHANGED since")[1].split("HOLDINGS (by weight")[0]
    assert "+0.0%" not in changed
    assert "no close newer than the previous report" in changed
    assert advisor.material_change(db_session, "review") is None

    # An EU close lands while the US names are still open: the ticked name
    # renders, the rest are counted, and a 4% move still isn't material.
    db_session.add(PriceBar(ticker="AAPL", date=prev_date, close=104.0))
    db_session.commit()
    digest = advisor.build_digest(db_session, "review")
    changed = digest.split("WHAT CHANGED since")[1].split("HOLDINGS (by weight")[0]
    assert "AAPL +4.0%" in changed
    assert "no newer close stored yet for 1 name(s)" in changed
    assert advisor.material_change(db_session, "review") is None


def test_material_change_truth_table(db_session, stub_market, monkeypatch):
    """The One Button's run/skip signal, one signal at a time — and strictly
    network-free (a quote call in this path would hang every skip check on
    Yahoo)."""
    monkeypatch.setattr(
        advisor.market_data, "get_quotes",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network call")),
    )
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)

    # No previous report -> always run.
    for kind in advisor.KINDS:
        assert advisor.material_change(db_session, kind) == f"first {kind} report"

    # Fresh report + nothing new -> skip (review and moves).
    fresh_review = seed_prev_report(db_session, "review", now)
    fresh_moves = seed_prev_report(db_session, "moves", now)
    assert advisor.material_change(db_session, "review") is None
    assert advisor.material_change(db_session, "moves") is None

    # A recorded DIVIDEND is routine income, not a decision — it must never
    # by itself wake the lenses (it still shows in WHAT CHANGED).
    db_session.add(Transaction(ticker="AAPL", type=TxType.DIVIDEND,
                               date=date.today(), price=10))
    db_session.commit()
    assert advisor.material_change(db_session, "review") is None
    assert advisor.material_change(db_session, "moves") is None

    # A newly recorded trade wakes both.
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date.today(),
                               quantity=1, price=180, fees=0))
    db_session.commit()
    assert "trade(s) recorded" in advisor.material_change(db_session, "review")
    assert "trade(s) recorded" in advisor.material_change(db_session, "moves")

    # An RSU vest is a material book change too (new shares appeared).
    fresh_review.created_at = datetime.now(timezone.utc)
    fresh_moves.created_at = datetime.now(timezone.utc)
    db_session.commit()
    db_session.add(Transaction(ticker="MSFT", type=TxType.RSU, date=date.today(),
                               quantity=2, price=300, fees=0))
    db_session.commit()
    assert "trade(s) recorded" in advisor.material_change(db_session, "moves")

    # Reset the anchor after the trade; a sentiment flip wakes both.
    fresh_review.created_at = datetime.now(timezone.utc)
    fresh_moves.created_at = datetime.now(timezone.utc)
    db_session.commit()
    assert advisor.material_change(db_session, "review") is None
    today = date.today()
    db_session.add_all([
        SentimentSnapshot(ticker="AAPL", date=today - timedelta(days=1),
                          label="bullish", avg_score=0.5, analyzed=3),
        SentimentSnapshot(ticker="AAPL", date=today, label="bearish",
                          avg_score=-0.4, analyzed=2),
    ])
    db_session.commit()
    assert "sentiment flipped on AAPL" in advisor.material_change(db_session, "review")


def test_material_change_moves_only_and_price_signals(db_session, stub_market, monkeypatch):
    """Same-day re-press framing: with a new day material by itself, the
    specific signals are what wake a lens a SECOND time in one day — so the
    previous reports here are seeded today."""
    monkeypatch.setattr(
        advisor.market_data, "get_quotes",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network call")),
    )
    seed_portfolio(db_session, stub_market)
    prev_at = datetime.now(timezone.utc)
    age_all_timestamps(db_session, prev_at - timedelta(days=1))
    seed_prev_report(db_session, "review", prev_at)
    seed_prev_report(db_session, "moves", prev_at)

    # A watchlist add is material for moves only.
    db_session.add(WatchlistItem(ticker="AMD", target_price=None))
    db_session.commit()
    assert advisor.material_change(db_session, "review") is None
    assert "added to the watchlist" in advisor.material_change(db_session, "moves")
    db_session.query(WatchlistItem).filter_by(ticker="AMD").delete()
    db_session.commit()

    # Pool churn wakes NO lens since the pool left the moves digest
    # (2026-08-06): a fresh or resolved candidate changes nothing a lens
    # can see. Promotion still wakes moves — as the watchlist add it is.
    db_session.add(Candidate(ticker="NEWC", source="gap", status="new"))
    db_session.commit()
    assert advisor.material_change(db_session, "review") is None
    assert advisor.material_change(db_session, "moves") is None
    db_session.query(Candidate).delete()
    db_session.commit()

    # A 9% stored-close move is noise; 10% is material (for review too).
    prev_date = prev_at.date()
    db_session.add_all([
        PriceBar(ticker="AAPL", date=prev_date - timedelta(days=2), close=100.0),
        PriceBar(ticker="AAPL", date=date.today(), close=109.0),
    ])
    db_session.commit()
    assert advisor.material_change(db_session, "review") is None
    db_session.query(PriceBar).filter_by(ticker="AAPL", date=date.today()).delete()
    db_session.add(PriceBar(ticker="AAPL", date=date.today(), close=110.0))
    db_session.commit()
    assert "AAPL moved +10.0%" in advisor.material_change(db_session, "review")


def test_material_change_new_day_and_journal_cadence(db_session, stub_market):
    """2026-08-11: a new market day — a day of news and trading — is
    material by itself, so review/moves skip only same-day re-presses. The
    journal is untouched: cadence-only, a quarter at a time."""
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    age_all_timestamps(db_session, now - timedelta(days=40))

    # A report from the day before the last trading day + a totally quiet
    # book -> still runs: a new market day lies between. (Plain "yesterday"
    # failed every weekend: Saturday -> Sunday brings no new session.)
    gap = (date.today() - advisor.last_trading_day(date.today())).days + 1
    seed_prev_report(db_session, "review", now - timedelta(days=gap))
    reason = advisor.material_change(db_session, "review")
    assert "a new market day" in reason

    # Journal runs on cadence alone: 2 months in -> wait; a quarter -> run.
    two_months = advisor._months_ago(date.today(), 2)
    journal = seed_prev_report(
        db_session, "journal",
        datetime(two_months.year, two_months.month, two_months.day,
                 tzinfo=timezone.utc),
    )
    assert advisor.material_change(db_session, "journal") is None
    quarter = advisor._months_ago(date.today(), advisor.LETTER_PERIOD_MONTHS)
    journal.created_at = datetime(quarter.year, quarter.month, quarter.day,
                                  tzinfo=timezone.utc)
    db_session.commit()
    assert "a quarter has passed" in advisor.material_change(db_session, "journal")


def _flip(ticker: str, day: date) -> list[SentimentSnapshot]:
    """A bullish->bearish label flip landing on ``day``."""
    return [
        SentimentSnapshot(ticker=ticker, date=day - timedelta(days=1),
                          label="bullish", avg_score=0.5, analyzed=3),
        SentimentSnapshot(ticker=ticker, date=day, label="bearish",
                          avg_score=-0.4, analyzed=2),
    ]


def test_material_change_flips_held_only_and_capped_once_a_day(db_session, stub_market):
    """2026-09-05: labels flip on almost every sweep, and a flip on ANY
    name re-ran both lenses on every re-press. Now a watchlist flip wakes
    nothing, a held-name flip wakes a same-day re-run ONCE (two reports
    already dated today = the flip is ignored), while a recorded trade
    still runs the lens regardless of the cap."""
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    today = date.today()
    age_all_timestamps(db_session, now - timedelta(days=1))
    seed_prev_report(db_session, "review", now)

    # NVDA is watchlist-only: its flip is not a wake signal (it still
    # renders in the digest's WHAT CHANGED lines).
    db_session.add_all(_flip("NVDA", today))
    db_session.commit()
    assert advisor.material_change(db_session, "review") is None
    assert "NVDA bullish -> bearish" in advisor.build_digest(db_session, "review")

    # A held name's flip wakes the lens: one report today, the re-run is due.
    db_session.add_all(_flip("AAPL", today))
    db_session.commit()
    assert "sentiment flipped on AAPL" in advisor.material_change(db_session, "review")

    # The re-run happened: two reports dated today -> the flip is spent.
    seed_prev_report(db_session, "review", now)
    assert advisor.material_change(db_session, "review") is None
    assert advisor.skip_note(db_session, "review") == (
        "Sentiment flips already re-ran this lens today"
    )
    # Moves has one report today, so the same flip still wakes it.
    seed_prev_report(db_session, "moves", now)
    assert "sentiment flipped on AAPL" in advisor.material_change(db_session, "moves")

    # Trades ignore the cap.
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=today,
                               quantity=1, price=180, fees=0))
    db_session.commit()
    assert "trade(s) recorded" in advisor.material_change(db_session, "review")


def test_reports_on_counts_same_kind_local_day(db_session):
    """The cap counts same-kind reports dated today only: yesterday's and
    the other lens's reports don't spend review's flip re-run."""
    now = datetime.now(timezone.utc)
    seed_prev_report(db_session, "review", now - timedelta(days=1))
    seed_prev_report(db_session, "moves", now)
    assert advisor._reports_on(db_session, "review", date.today()) == 0
    seed_prev_report(db_session, "review", now)
    seed_prev_report(db_session, "review", now)
    assert advisor._reports_on(db_session, "review", date.today()) == 2
    assert advisor._reports_on(db_session, "moves", date.today()) == 1


def test_skip_note_wording(db_session, stub_market):
    """The One Button's skip detail: a plain skip names the anchor day, the
    journal names the day its cadence next fires."""
    seed_portfolio(db_session, stub_market)
    seed_prev_report(db_session, "review", datetime(2026, 7, 17, 19, 54))
    assert advisor.skip_note(db_session, "review") == "Nothing material since 2026-07-17"

    seed_prev_report(db_session, "journal", datetime(2026, 6, 15, 8, 0))
    assert advisor.skip_note(db_session, "journal") == (
        "Quarterly letter - next due 2026-09-15"
    )


def test_next_letter_due_matches_the_gate():
    """The due day is the first day material_change's cadence check fires,
    including past month-end clamping: a Nov 30 letter is due Mar 1 (the
    +3-month hop clamps to Feb 28, where the gate is still shut)."""
    assert advisor._next_letter_due(date(2026, 6, 15)) == date(2026, 9, 15)
    assert advisor._next_letter_due(date(2026, 5, 31)) == date(2026, 8, 31)
    due = advisor._next_letter_due(date(2026, 11, 30))
    assert due == date(2027, 3, 1)
    assert date(2026, 11, 30) <= advisor._months_ago(due, advisor.LETTER_PERIOD_MONTHS)
    assert date(2026, 11, 30) > advisor._months_ago(
        due - timedelta(days=1), advisor.LETTER_PERIOD_MONTHS
    )


def test_prompt_contracts():
    """The merged mandates must not lose their load-bearing behaviors."""
    assert "pre-mortem" in advisor.REVIEW_SYSTEM.lower()
    assert "capital-allocation" in advisor.MOVES_SYSTEM
    assert "HOLDINGS SIGNALS" in advisor.MOVES_SYSTEM
    # The moves universe is CLOSED to holdings + watchlist (2026-08-06:
    # the mover may only suggest stocks already
    # on the watchlist). The discovery pool is out of its digest entirely;
    # promotion is the investor's decision in the app, and names endorsed by
    # older reports (still visible in lens memory) stay out of scope.
    assert "Your universe is CLOSED" in advisor.MOVES_SYSTEM
    assert "does not exist for this desk" in advisor.MOVES_SYSTEM
    assert "drop it without discussion" in advisor.MOVES_SYSTEM
    assert "DISCOVERY CANDIDATES" not in advisor.MOVES_SYSTEM
    assert "never a source of new names" in advisor.MOVES_SYSTEM
    assert "funding" in advisor.MOVES_SYSTEM
    # Event calls must carry their date INTO the bottom line — the scorecard
    # extractor reads nothing else, and a stated date is what gives the call
    # its event-capped judging window (the CAT Aug-11 lesson, 2026-08-11).
    assert "states that date on its line" in advisor.MOVES_SYSTEM
    assert "quarterly letter" in advisor.JOURNAL_SYSTEM
    assert "## Conduct" in advisor.JOURNAL_SYSTEM
    assert "citing specific trades" in advisor.JOURNAL_SYSTEM
    for system in advisor.KINDS.values():
        assert "WHAT CHANGED" in system      # every lens is delta-aware
        assert "## Bottom line" in system    # the scorecard's extraction contract
        # …and standing-call aware: a change to the open record must be owned.
        assert "never silently contradict a standing call" in system
    # One sizing voice (audit #1): review is the risk desk — verdicts, no
    # sized orders — and moves must answer its disputes.
    assert "risk desk, not the order desk" in advisor.REVIEW_SYSTEM
    assert "'agree:'" in advisor.REVIEW_SYSTEM
    assert "'dispute:'" in advisor.REVIEW_SYSTEM
    assert advisor._REPORT_CONTRACT not in advisor.REVIEW_SYSTEM
    assert "REVIEW DESK VERDICT" in advisor.MOVES_SYSTEM
    assert "REVIEW DESK VERDICT" not in advisor.JOURNAL_SYSTEM
    # One sizing convention (audit #4) for the lenses that do size.
    assert "trim to 6%" in advisor._REPORT_CONTRACT
    assert "trim to 6%" not in advisor._REVIEW_CONTRACT


# ---------- STANDING CALLS (scorecard phase-2: the record in every digest) ----------


def seed_standing_call(db, **overrides) -> AdviceCall:
    """One scorecard row, open by default (made 10 days ago, unfollowed)."""
    fields = dict(
        report_id=1, kind="review", ticker="MSFT", name="Microsoft",
        action="trim", size_hint="to 2%", rationale="stretched",
        created_at=datetime.now(timezone.utc) - timedelta(days=10),
        last_affirmed_at=datetime.now(timezone.utc) - timedelta(days=1),
        times_affirmed=3,
    )
    fields.update(overrides)
    call = AdviceCall(**fields)
    db.add(call)
    db.commit()
    return call


def test_digest_standing_calls_in_every_kind(db_session, stub_market):
    """Every lens sees the adviser's whole open record — cross-lens, in the
    same tail-cut-safe zone as the memory block — with the originating lens
    tagged '(this lens)' only in its own digest."""
    seed_portfolio(db_session, stub_market)
    seed_standing_call(db_session, kind="moves")

    for kind in advisor.KINDS:
        digest = advisor.build_digest(db_session, kind)
        head = "STANDING CALLS (the adviser's own open record)"
        assert head in digest
        # Placement: after the memory block, before HOLDINGS — the whole-digest
        # tail cut can never reach it.
        assert (
            digest.index(f"PREVIOUS {kind.upper()} REPORT (memory)")
            < digest.index(head)
            < digest.index("HOLDINGS (by weight")
        )
        block = digest.split(head)[1].split("HOLDINGS (by weight")[0]
        assert "- MSFT (Microsoft) — TRIM to 2%" in block
        assert ("by moves (this lens)" in block) == (kind == "moves")


def test_digest_standing_calls_line_and_record_format(db_session, stub_market):
    """The open-call line carries the whole story — name, action + size,
    origin, affirmations, signed move, act-by date — and the record line the
    followed-vs-ignored headline."""
    seed_portfolio(db_session, stub_market)
    made = datetime.now(timezone.utc) - timedelta(days=10)
    last = datetime.now(timezone.utc) - timedelta(days=1)
    seed_standing_call(db_session, created_at=made, last_affirmed_at=last)
    # A second open call from another lens, past its follow window (30 days
    # old), nameless and unpriced — the degraded renderings.
    older = datetime.now(timezone.utc) - timedelta(days=30)
    seed_standing_call(
        db_session, ticker="ORCL", name=None, kind="moves", action="buy",
        size_hint="", created_at=older, last_affirmed_at=None, times_affirmed=1,
    )
    # Stored closes: 100 on the call day, 110 yesterday -> +10.0% since.
    stub_market["closes"] = pd.DataFrame(
        {"MSFT": [100.0, 110.0]},
        index=pd.to_datetime([made.date(), date.today() - timedelta(days=1)]),
    )

    digest = advisor.build_digest(db_session, "review")

    # The act-by date runs from the LAST affirmation (E2), not the first call.
    # Every day on the line is the local day of its UTC stamp, so "made" and
    # "judged to" stay 90 days apart whatever the host's clock.
    made_day, last_day, older_day = (local_date_of_utc(t) for t in (made, last, older))
    follow_end = last_day + timedelta(days=advice.FOLLOW_WINDOW_DAYS)
    assert (
        f"- MSFT (Microsoft) — TRIM to 2%, made {made_day.isoformat()} "
        f"by review (this lens), affirmed ×3 (last {last_day.isoformat()}), "
        f"price +10.0% since the call, follow window to {follow_end.isoformat()}"
    ) in digest
    # Follow window closed -> the judging horizon (90 days) is what's shown.
    judged_to = older_day + timedelta(days=advice.RET_WINDOW_DAYS)
    assert (
        f"- ORCL — BUY, made {older_day.isoformat()} by moves, affirmed "
        f"×1 (last {older_day.isoformat()}), price n/a since the call, "
        f"judged to {judged_to.isoformat()}"
    ) in digest
    # The MSFT sell-side call with the price up is a miss (ORCL is unpriced —
    # pending, not scored); ORCL's follow window closed unacted: ignored,
    # while both calls remain open.
    assert (
        "Record: hit rate 0% (0/1 scored) | following was worth n/a/call, "
        "ignoring left n/a/call on the table "
        "(aligned: an avoided fall counts positive) | "
        "2 open, 0 followed, 1 ignored"
    ) in digest


def test_digest_standing_calls_empty_record(db_session, stub_market):
    """No extracted calls yet: the section still appears with one honest
    line, and the digest builds for every kind."""
    seed_portfolio(db_session, stub_market)
    for kind in advisor.KINDS:
        digest = advisor.build_digest(db_session, kind)
        assert "STANDING CALLS (the adviser's own open record)" in digest
        assert "No standing calls yet" in digest
        assert "Record: " not in digest


def test_digest_standing_calls_resolved_coda_and_open_cap(db_session, stub_market):
    """Recently resolved calls get one coda line each; resolutions older than
    the window stay out; the open list truncates honestly and the whole block
    stays inside its ~45-line budget."""
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    # Withdrawn three days ago -> coda. (No closes stubbed: moves are n/a.)
    seed_standing_call(
        db_session, ticker="NVDA", name=None, action="buy", size_hint="",
        created_at=now - timedelta(days=40), last_affirmed_at=None,
        times_affirmed=1, reversed_at=now - timedelta(days=3),
    )
    # Followed long ago (AAPL sell 2025-09-01 sits in this call's window)
    # -> resolved, but far outside the coda's reach.
    seed_standing_call(
        db_session, ticker="AAPL", name=None, action="trim", size_hint="",
        created_at=datetime(2025, 8, 25, tzinfo=timezone.utc),
        last_affirmed_at=None, times_affirmed=1,
    )
    # Two more open calls than the list shows -> honest truncation note.
    for i in range(advisor.STANDING_OPEN_MAX + 2):
        seed_standing_call(db_session, ticker=f"T{i}", name=None, size_hint="")

    digest = advisor.build_digest(db_session, "review")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]

    assert "…plus 2 more open calls, oldest omitted" in block
    assert "Recently resolved:" in block
    assert (
        f"- NVDA — buy made {local_date_of_utc(now - timedelta(days=40)).isoformat()} "
        f"by review: withdrawn {(now - timedelta(days=3)).date().isoformat()}, "
        "judged move n/a"
    ) in block
    assert "- AAPL" not in block  # resolved 2025 — not "recent"
    assert f"{advisor.STANDING_OPEN_MAX + 2} open, 1 followed" in block
    assert len(block.strip().splitlines()) <= 45


def test_digest_standing_calls_fresh_follow_keeps_honest_tense(
    db_session, stub_market
):
    """A call acted on while its follow window is still open must not claim
    the window 'ran to' a future date — the coda says the window is open,
    and the future end date must not outrank truly recent resolutions."""
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=5)
    db_session.add(
        Transaction(ticker="MSFT", type=TxType.SELL,
                    date=local_date_of_utc(now - timedelta(days=2)),
                    quantity=1, price=340, fees=1)
    )
    db_session.commit()
    seed_standing_call(db_session, created_at=made, last_affirmed_at=None,
                       times_affirmed=1)

    digest = advisor.build_digest(db_session, "review")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]

    end = (local_date_of_utc(made) + timedelta(days=14)).isoformat()
    assert f"acted on, follow window open to {end}" in block
    assert "window ran to" not in block


def test_digest_standing_calls_lapsed_coda(db_session, stub_market):
    """A lapsed proposal leaves the digest's open list and gets an honest
    coda line + record count — the lenses see they walked away from it."""
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    seed_standing_call(db_session, kind="moves", ticker="GONE", name=None,
                       action="buy", size_hint="",
                       created_at=now - timedelta(days=20),
                       last_affirmed_at=None, times_affirmed=1)
    for days in (7, 5):
        db_session.add(AdvisorReport(
            kind="moves", created_at=now - timedelta(days=days), model="m",
            digest="d", content="## Bottom line\nnothing", calls_extracted_at=now,
        ))
    db_session.commit()

    digest = advisor.build_digest(db_session, "moves")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]
    assert "- GONE — BUY" not in block  # not open anymore
    assert "1 lapsed" in block
    lapse_day = (now - timedelta(days=7)).date().isoformat()
    assert (
        f"- GONE — buy made {local_date_of_utc(now - timedelta(days=20)).isoformat()} "
        f"by moves: abandoned by its lens, lapsed {lapse_day}"
    ) in block


def test_digest_review_verdict_for_moves_only(db_session, stub_market):
    """The review desk's latest bottom line rides ONLY the moves digest —
    that is where a dispute becomes a re-sized order (lenses otherwise never
    see each other's reports); absent while no review exists, and never
    echoed into the review or journal digests."""
    seed_portfolio(db_session, stub_market)
    assert "REVIEW DESK VERDICT" not in advisor.build_digest(db_session, "moves")

    when = datetime.now(timezone.utc) - timedelta(days=1)
    seed_prev_report(
        db_session, "review", when,
        content="Body.\n\n## Bottom line\nagree: MSFT trim stands. "
                "dispute: AAPL — the evidence moved, re-examine the size.",
    )
    moves = advisor.build_digest(db_session, "moves")
    head = (
        f"REVIEW DESK VERDICT ({local_date_of_utc(when).isoformat()} — "
        "the risk lens's latest bottom line)"
    )
    assert head in moves
    assert "dispute: AAPL — the evidence moved, re-examine the size." in moves
    assert "REVIEW DESK VERDICT" not in advisor.build_digest(db_session, "review")
    assert "REVIEW DESK VERDICT" not in advisor.build_digest(db_session, "journal")


def test_moves_digest_recent_decisions_replace_the_raw_dump(db_session, stub_market):
    """The sizing lens gets RECENT DECISIONS (7 days, decisions-only, an
    acknowledge mandate) INSTEAD of the shared last-20 RECENT ACTIVITY dump —
    the 08-12 CAT trim sat as that dump's 20th line and was re-pitched as
    untouched. Review keeps the dump; dividends stay out of decisions."""
    seed_portfolio(db_session, stub_market)
    db_session.add_all([
        Transaction(ticker="AAPL", type=TxType.SELL, date=date.today() - timedelta(days=1),
                    quantity=0.5, price=180.0),
        Transaction(ticker="AAPL", type=TxType.DIVIDEND, date=date.today() - timedelta(days=1),
                    quantity=0, price=3.0),
    ])
    db_session.commit()

    db_session.add(Transaction(ticker="MSFT", type=TxType.RSU,
                               date=date.today() - timedelta(days=2),
                               quantity=2, price=300.0))
    db_session.commit()
    moves = advisor.build_digest(db_session, "moves")
    assert "RECENT DECISIONS" in moves
    assert "acknowledge these before advising" in moves
    assert f"{(date.today() - timedelta(days=1)).isoformat()}: SELL AAPL 0.5000 @ 180.00 USD" in moves
    assert f"{(date.today() - timedelta(days=2)).isoformat()}: RSU MSFT 2.0000 @ 300.00 USD" in moves
    assert "RECENT ACTIVITY" not in moves
    assert "DIVIDEND" not in moves.split("RECENT DECISIONS")[1].split("\n\n")[0]

    review = advisor.build_digest(db_session, "review")
    assert "RECENT ACTIVITY" in review
    assert "RECENT DECISIONS" not in review


def test_moves_digest_recent_decisions_none_when_quiet(db_session, stub_market):
    seed_portfolio(db_session, stub_market)  # trades all predate the window
    moves = advisor.build_digest(db_session, "moves")
    idx = moves.find("RECENT DECISIONS")
    assert idx >= 0
    assert moves[idx:idx + 300].splitlines()[1] == "None."


def test_digest_carries_known_earnings_dates(db_session, stub_market):
    """A cached report date rides the holdings line as 'earnings YYYY-MM-DD
    (in Nd)' — deterministic event dates, so the lenses stop depending on
    news prose. No key configured -> the cache read is all that happens."""
    import json as _json

    seed_portfolio(db_session, stub_market)
    in_9 = (date.today() + timedelta(days=9)).isoformat()
    db_session.add(Setting(
        key="earnings_calendar",
        value=_json.dumps({"fetched_at": "2000-01-01T00:00:00",
                           "events": {"AAPL": [in_9]}}),
    ))
    db_session.commit()

    digest = advisor.build_digest(db_session)
    aapl = next(l for l in digest.splitlines() if l.startswith("- AAPL"))
    msft = next(l for l in digest.splitlines() if l.startswith("- MSFT"))
    assert f"| earnings {in_9} (in 9d)" in aapl
    assert "earnings" not in msft  # no date known -> no tail, never guessed


def test_prev_weight_regex_tolerates_parentheses_in_company_names():
    from app.services.advisor import _PREV_WEIGHT

    digest = (
        "- ACME (Acme (Holdings) Ltd) | Industrials | weight 12.5% | 10 @ avg 1\n"
        "- PLAIN (Plain Co) | Tech | weight 3.0% | 1 @ avg 1\n"
    )
    found = {m.group(1): m.group(2) for m in _PREV_WEIGHT.finditer(digest)}
    assert found == {"ACME": "12.5", "PLAIN": "3.0"}


def test_report_list_ships_content_for_the_newest_report_per_lens_only(db_session):
    from datetime import datetime, timedelta, timezone

    from app.models import AdvisorReport
    from app.routers.advisor import get_reports

    now = datetime.now(timezone.utc)
    for i, kind in enumerate(["moves", "moves", "review", "moves"]):
        db_session.add(AdvisorReport(kind=kind, created_at=now - timedelta(days=3 - i),
                                     model="m", digest="d", content=f"report {i}"))
    db_session.commit()
    rows = get_reports(db_session).reports  # newest first
    assert [r.content for r in rows] == ["report 3", "report 2", None, None]
    assert all(r.content is not None for r in get_reports(db_session, full=True).reports)


def test_report_rows_carry_the_call_diff_for_moves(db_session):
    """WP2 (2026-09-06 review, M2): every moves row diffs its bottom line
    against the previous moves report's — machine-made from the parser.
    The first report of the lens and other kinds carry none."""
    from datetime import datetime, timedelta, timezone

    from app.models import AdvisorReport
    from app.routers.advisor import get_reports

    now = datetime.now(timezone.utc)
    older = AdvisorReport(
        kind="moves", created_at=now - timedelta(days=2), model="m", digest="d",
        content="## Bottom line\n"
        "- NVDA (NVIDIA) — buy ~$100 toward sup 187.40, from cash; window to 2026-09-14.\n"
        "- MRK (Merck) — exit full position at market; window to 2026-09-10.\n",
    )
    review = AdvisorReport(
        kind="review", created_at=now - timedelta(days=1), model="m", digest="d",
        content="## Bottom line\n- NVDA — agree with the buy.\n",
    )
    newer = AdvisorReport(
        kind="moves", created_at=now, model="m", digest="d",
        content="## Bottom line\n"
        "- NVDA (NVIDIA) — watch; the buy is off for now.\n"
        "- MRK (Merck) — exit full position at market; window to 2026-09-10.\n",
    )
    db_session.add_all([older, review, newer])
    db_session.commit()

    rows = {r.id: r for r in get_reports(db_session).reports}
    assert rows[older.id].diff is None
    assert rows[review.id].diff is None
    d = rows[newer.id].diff
    assert d.prev_report_id == older.id
    assert [(i.ticker, i.action, i.change, i.note) for i in d.items] == [
        ("NVDA", "buy", "stood_down", "buy → watch"),
    ]
    assert d.unchanged == 1
    assert d.summary == "NVDA buy → watch · 1 unchanged"
