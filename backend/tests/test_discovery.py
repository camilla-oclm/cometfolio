from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from fastapi import HTTPException

from app.models import (
    Candidate,
    NewsArticle,
    Setting,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.discovery import (
    dismiss_candidate,
    get_candidate_quotes,
    get_candidates,
    promote_candidate,
    run_discovery,
)
from app.schemas import DismissRequest
from app.services import advisor, discovery, llm_providers, news


def enable_llm(db):
    db.add(Setting(key="llm_enabled", value="1"))
    db.add(Setting(key="news_web_enabled", value="1"))
    db.commit()


def seed_portfolio(db, stub_market):
    """One priced holding, a fully sold ticker, a watched name and MARKET news."""
    db.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 10),
                        quantity=10, price=100, fees=1),
            Transaction(ticker="CAT", type=TxType.BUY, date=date(2025, 2, 1),
                        quantity=5, price=50),
            Transaction(ticker="CAT", type=TxType.SELL, date=date(2025, 3, 1),
                        quantity=5, price=40),
            WatchlistItem(ticker="NVDA", target_price=100, notes="dip"),
            NewsArticle(
                ticker="MARKET", url="https://m.example/1",
                title="AI capex is exploding", content="capex",
                sentiment="bullish", sentiment_score=0.6,
                sentiment_rationale="Buildout accelerating",
                analyzed_at=datetime.now(timezone.utc),
            ),
        ]
    )
    db.commit()
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 119.0}
    stub_market["info"]["AAPL"] = {"currency": "USD", "sector": "Technology"}


@pytest.fixture
def stub_chat(monkeypatch):
    """Patch llm_providers.chat with scripted answers; gating stays real.
    `calls` records (system, user) per call, `kwargs` the keyword arguments
    (think, timeout, max_tokens, schema) so retries and ceilings are checkable."""
    state = {"answers": [], "calls": [], "kwargs": []}

    def fake_chat(db, model, system, user, schema=None, **kwargs):
        llm_providers.require_llm(db)
        state["calls"].append((system, user))
        state["kwargs"].append({"schema": schema, **kwargs})
        answer = state["answers"].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    return state


@pytest.fixture
def stub_search(monkeypatch):
    """Patch llm_providers.web_search with per-query canned results."""
    state = {"results": {}, "queries": [], "error_for": set()}

    def fake_search(db, query, max_results=5):
        state["queries"].append(query)
        if query in state["error_for"]:
            raise llm_providers.ProviderError("search quota exhausted")
        return state["results"].get(query, [])

    monkeypatch.setattr(llm_providers, "web_search", fake_search)
    return state


@pytest.fixture
def stub_fetch(monkeypatch):
    """Patch llm_providers.web_fetch with canned pages (the research pass
    fetches sources; a url in error_for refuses, like a paywalled domain)."""
    state = {"pages": {}, "calls": [], "error_for": set()}

    def fake_fetch(db, url):
        state["calls"].append(url)
        if url in state["error_for"]:
            raise llm_providers.ProviderError("403 bot-hostile")
        return state["pages"].get(url, {})

    monkeypatch.setattr(llm_providers, "web_fetch", fake_fetch)
    return state


PLAN_ANSWER = """{"queries": [
  {"query": "defensive dividend stocks europe", "angle": "gap",
   "rationale": "USD-heavy tech book lacks defensive EUR ballast"},
  {"query": "power grid AI datacenter electricity suppliers", "angle": "consequence",
   "rationale": "AI capex -> datacenter power demand -> grid suppliers"}
]}"""

RATIONALE = (
    "Chain: AI capex -> EUR utilities.\nFills: EUR ballast.\n"
    "Numbers: P/E 21.5.\nBear case: rates.\nCheck first: filings."
)


def test_run_full_pipeline(db_session, stub_market, stub_chat, stub_search, stub_fetch):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    db_session.add_all(
        [
            Candidate(ticker="OLDC", source="gap", status="new"),
            Candidate(
                ticker="BADC", source="consequence", status="dismissed",
                dismiss_reason="weak_thesis",
            ),
        ]
    )
    db_session.commit()

    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "Euro dividend picks", "content": "euro snippet"},
        ],
        "power grid AI datacenter electricity suppliers": [
            {"url": "https://e.example/b", "title": "Grid winners", "content": "..."},
            {"url": "https://e.example/c", "title": "More grid", "content": "..."},
        ],
        # The research pass's follow-up search for the surviving finalist.
        "Newton Utilities (NEWT) stock analysis outlook": [
            {"url": "https://e.example/deep", "title": "NEWT deep dive", "content": "deep snippet"},
        ],
    }
    stub_fetch["pages"] = {
        "https://e.example/a": {"title": "Euro dividend picks", "content": "full page text"},
        "https://e.example/deep": {"title": "NEWT deep dive", "content": "full deep text"},
    }
    stub_chat["answers"] = [
        PLAN_ANSWER,
        # ONE triage call over the whole pool (global result numbers:
        # 1 = gap query's result, 2-3 = consequence query's): a valid new
        # name, a watched one, an already-pooled one, an unresolvable
        # symbol, an in-run duplicate, and junk (dies in parsing).
        """{"candidates": [
          {"ticker": "NEWT", "name": "Newton Utilities", "thesis": "Cheap EUR utility", "result": 1},
          {"ticker": "NVDA", "name": "NVIDIA", "thesis": "already watched", "result": 1},
          {"ticker": "OLDC", "name": "Old Candidate", "thesis": "already pooled", "result": 1},
          {"ticker": "GONE", "name": "Ghost Corp", "thesis": "no quote resolves", "result": 2},
          {"ticker": "NEWT", "name": "Newton again", "thesis": "dup in run", "result": 1},
          {"ticker": "NOT A TICKER", "name": "Junk", "thesis": "bad symbol", "result": 1}
        ]}""",
        # The deep-research pass for NEWT (GONE dies at the quote gate
        # BEFORE any research spend).
        RATIONALE,
    ]
    stub_market["quotes"]["NEWT"] = {"price": 50.0, "prev_close": 49.0}
    stub_market["info"]["NEWT"] = {
        "currency": "USD",
        "sector": "Utilities",
        "marketCap": 5_000_000_000,
        "trailingPE": 21.5,
        "dividendYield": 1.2,
        "fiftyTwoWeekLow": 40.0,
        "fiftyTwoWeekHigh": 60.0,
    }
    # GONE stays unquoted -> price None -> validation gate drops it

    assert discovery.last_scan_at(db_session) is None  # never scanned yet
    counts = discovery.run(db_session)

    assert counts == {
        "queries": 2,
        "proposed": 5,  # junk symbol dies in parsing, before proposals
        "skipped_known": 3,  # NVDA (watched), OLDC (pooled), NEWT dup
        "shortlisted": 2,  # NEWT + GONE
        "researched": 1,  # NEWT only — GONE never reached research
        "dropped_invalid": 1,  # GONE
        "added": 1,
    }
    # A successful scan stamps the One Button's 24h-cooldown anchor.
    assert discovery.last_scan_at(db_session) is not None
    stored = db_session.scalars(
        select(Candidate).where(Candidate.ticker == "NEWT")
    ).one()
    assert stored.status == "new"
    assert stored.source == "gap"
    assert stored.theme == "USD-heavy tech book lacks defensive EUR ballast"
    assert stored.thesis == "Cheap EUR utility"
    assert stored.evidence_url == "https://e.example/a"
    assert stored.evidence_title == "Euro dividend picks"
    assert stored.rationale == RATIONALE  # the research answer IS the record
    assert stored.last_price == 50.0
    # Hard facts captured at scan time, straight from market data.
    assert stored.market_cap == 5_000_000_000
    assert stored.pe_ratio == 21.5
    assert stored.dividend_yield_pct == 1.2
    assert stored.week52_low == 40.0
    assert stored.week52_high == 60.0

    # The planner saw the gap profile, narrative, exclusion list and the
    # dismissal-taste block (BADC was dismissed with a reason).
    plan_system, plan_user = stub_chat["calls"][0]
    assert plan_system == discovery.PLAN_SYSTEM
    assert "PORTFOLIO GAP PROFILE" in plan_user
    assert "MARKET NARRATIVE" in plan_user
    assert "AI capex is exploding" in plan_user
    assert "CAT" in plan_user  # even fully sold tickers are off-limits
    assert "don't propose more of the same pattern" in plan_user
    assert "the thesis didn't convince: BADC" in plan_user
    # The single triage call got every result, angle-tagged, plus exclusions.
    triage_system, triage_user = stub_chat["calls"][1]
    assert triage_system == discovery.TRIAGE_SYSTEM
    assert "[1] (angle: gap — USD-heavy tech book lacks defensive EUR ballast)" in triage_user
    assert "[3] (angle: consequence — AI capex -> datacenter power demand -> grid suppliers)" in triage_user
    assert "NVDA" in triage_user
    # The research call reasoned WITH the context, facts and fetched pages.
    research_system, research_user = stub_chat["calls"][2]
    assert research_system == discovery.RESEARCH_SYSTEM
    assert "PORTFOLIO GAP PROFILE" in research_user
    assert "MARKET NARRATIVE" in research_user
    assert "Sourcing angle: gap" in research_user
    assert "Live quote: 50.00 USD" in research_user
    assert "P/E 21.50" in research_user
    assert "full page text" in research_user      # the evidence url, fetched
    assert "full deep text" in research_user      # the follow-up source, fetched
    assert len(stub_chat["calls"]) == 3  # plan + triage + one research — no more
    # Every discovery call carries the pipeline's long ceiling — the planner
    # and the research pass ride the News reasoning level, and at think=max a
    # hosted model runs past the provider's 120 s default (the 2026-08-28..09-03
    # failure streak). Plan and research at the configured level, triage low.
    assert [k["timeout"] for k in stub_chat["kwargs"]] == [
        discovery.DISCOVERY_TIMEOUT_SECONDS
    ] * 3
    configured = news.llm_config(db_session)[1]
    assert [k["think"] for k in stub_chat["kwargs"]] == [configured, "low", configured]
    assert stub_chat["kwargs"][2]["max_tokens"] == discovery.RESEARCH_MAX_TOKENS


def test_run_cap_interleaves_angles(
    db_session, stub_market, stub_chat, stub_search, stub_fetch
):
    """When triage picks more fresh names than the research slots, both
    angles must survive the cut — a plain prefix would drop whichever angle
    the triage listed last. The angle comes from the pick's supporting
    result, not from the model."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)

    import json

    plan = {
        "queries": [
            {"query": "gap one", "angle": "gap", "rationale": "g1"},
            {"query": "con one", "angle": "consequence", "rationale": "c1"},
        ]
    }
    stub_search["results"] = {
        "gap one": [{"url": "https://e.example/g", "title": "G", "content": "..."}],
        "con one": [{"url": "https://e.example/c", "title": "C", "content": "..."}],
    }
    # Six picks: four lean on the gap result (1), two on consequence (2).
    picks = (
        [{"ticker": f"GA{i}", "name": f"GA{i}", "thesis": "t", "result": 1}
         for i in range(4)]
        + [{"ticker": f"CO{i}", "name": f"CO{i}", "thesis": "t", "result": 2}
           for i in range(2)]
    )
    stub_chat["answers"] = [
        json.dumps(plan),
        json.dumps({"candidates": picks}),
        RATIONALE, RATIONALE, RATIONALE,  # one research pass per slot
    ]
    for p in picks:
        stub_market["quotes"][p["ticker"]] = {"price": 10.0, "prev_close": 10.0}

    counts = discovery.run(db_session)
    assert counts["proposed"] == 6
    assert counts["shortlisted"] == discovery.MAX_NEW_PER_RUN
    assert counts["added"] == discovery.MAX_NEW_PER_RUN
    assert counts["researched"] == discovery.MAX_NEW_PER_RUN
    stored = discovery.list_candidates(db_session, status="new")
    by_angle = {"gap": 0, "consequence": 0}
    for c in stored:
        by_angle[c.source] += 1
    # 3 slots, interleaved: gap, consequence, gap.
    assert by_angle["gap"] == 2
    assert by_angle["consequence"] == 1


def test_run_raises_on_unusable_plan(db_session, stub_market, stub_chat):
    """An unusable plan earns ONE retry at the cheap reasoning level (the
    usual cause is the trace eating the token budget before any JSON, and an
    identical call dies on the same wall); a second unusable answer is the
    failure, and nothing is stamped."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = ["no json here at all", "still nothing usable"]
    with pytest.raises(llm_providers.ProviderError, match="no usable search queries"):
        discovery.run(db_session)
    assert len(stub_chat["calls"]) == 2
    assert stub_chat["kwargs"][0]["think"] == news.llm_config(db_session)[1]
    assert stub_chat["kwargs"][1]["think"] == "low"
    assert discovery.last_scan_at(db_session) is None


def test_plan_timeout_retries_once_at_low_think(
    db_session, stub_market, stub_chat, stub_search
):
    """The 2026-08-28..09-03 failure: the News scope at think=max ran the
    planner past the read timeout on every One Button press, and the scan
    died at its first call. A transport failure now earns one retry at the
    cheap level — a shallow plan beats a dead scan."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = [
        llm_providers.TransportError("Claude Code took longer than 600s"),
        PLAN_ANSWER,
    ]
    counts = discovery.run(db_session)  # searches find nothing: a clean empty scan
    assert counts["queries"] == 2
    assert counts["added"] == 0
    assert [k["think"] for k in stub_chat["kwargs"]] == [
        news.llm_config(db_session)[1], "low"
    ]
    assert discovery.last_scan_at(db_session) is not None


def test_plan_second_timeout_raises(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = [
        llm_providers.TransportError("Claude Code took longer than 600s"),
        llm_providers.TransportError("Claude Code took longer than 600s"),
    ]
    with pytest.raises(llm_providers.TransportError, match="took longer"):
        discovery.run(db_session)
    assert len(stub_chat["calls"]) == 2
    assert discovery.last_scan_at(db_session) is None


def test_plan_quota_error_is_not_retried(db_session, stub_market, stub_chat):
    """A 429 is not latency — a cheaper retry would only burn more quota, and
    a rejected key is permanent. Both propagate on the first attempt."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = [llm_providers.RateLimitError("429 slow down"), PLAN_ANSWER]
    with pytest.raises(llm_providers.RateLimitError):
        discovery.run(db_session)
    assert len(stub_chat["calls"]) == 1


def test_triage_prose_answer_is_rerolled_once(
    db_session, stub_market, stub_chat, stub_search
):
    """A triage answer that is no JSON object at all gets one re-roll; an
    empty candidate list is a legitimate 'nothing today' and is not."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "A", "content": "..."},
        ],
        "power grid AI datacenter electricity suppliers": [],
    }
    stub_chat["answers"] = [PLAN_ANSWER, "I could not find anything.", '{"candidates": []}']
    counts = discovery.run(db_session)
    assert counts["proposed"] == 0
    assert len(stub_chat["calls"]) == 3
    assert stub_chat["kwargs"][2]["think"] == "low"


def test_run_survives_one_failed_search(
    db_session, stub_market, stub_chat, stub_search, stub_fetch
):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["error_for"] = {"defensive dividend stocks europe"}
    stub_search["results"] = {
        "power grid AI datacenter electricity suppliers": [
            {"url": "https://e.example/b", "title": "Grid winners", "content": "..."},
        ],
    }
    stub_chat["answers"] = [
        PLAN_ANSWER,
        '{"candidates": [{"ticker": "NEWT", "name": "N", "thesis": "t", "result": 1}]}',
        RATIONALE,
    ]
    stub_market["quotes"]["NEWT"] = {"price": 50.0, "prev_close": 49.0}
    counts = discovery.run(db_session)
    assert counts["added"] == 1
    assert counts["researched"] == 1


def test_run_reraises_when_every_search_fails(
    db_session, stub_market, stub_chat, stub_search
):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["error_for"] = {
        "defensive dividend stocks europe",
        "power grid AI datacenter electricity suppliers",
    }
    stub_chat["answers"] = [PLAN_ANSWER]
    with pytest.raises(llm_providers.ProviderError, match="quota"):
        discovery.run(db_session)


def test_run_no_raise_when_a_query_runs_but_finds_nothing(
    db_session, stub_market, stub_chat, stub_search
):
    """One search fails, the other runs and legitimately extracts zero names.
    That is 'nothing today' (added=0), not a failure to surface as 503."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["error_for"] = {"defensive dividend stocks europe"}
    stub_search["results"] = {
        "power grid AI datacenter electricity suppliers": [
            {"url": "https://e.example/b", "title": "Grid", "content": "..."},
        ],
    }
    stub_chat["answers"] = [PLAN_ANSWER, '{"candidates": []}']  # triage: nothing
    counts = discovery.run(db_session)  # must NOT raise
    assert counts["added"] == 0
    assert counts["proposed"] == 0


def test_run_requires_web_search_up_front(db_session, stub_market, stub_chat):
    """LLM enabled but web search off must fail before spending any call."""
    db_session.add_all(
        [
            Setting(key="llm_enabled", value="1"),
            # news_web_enabled deliberately absent/off
        ]
    )
    db_session.commit()
    seed_portfolio(db_session, stub_market)
    stub_chat["answers"] = [PLAN_ANSWER]  # would be consumed if we got that far
    with pytest.raises(llm_providers.ProviderError, match="web search is off"):
        discovery.run(db_session)
    assert stub_chat["calls"] == []  # no planning call was spent


def test_validation_gate_drops_zero_price(
    db_session, stub_market, stub_chat, stub_search
):
    """A ticker that resolves to a degenerate 0.0 quote is not a live name."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "A", "content": "..."},
        ],
        "power grid AI datacenter electricity suppliers": [],
    }
    stub_chat["answers"] = [
        PLAN_ANSWER,
        '{"candidates": [{"ticker": "ZERO", "name": "Z", "thesis": "t", "result": 1}]}',
    ]
    stub_market["quotes"]["ZERO"] = {"price": 0.0, "prev_close": 0.0}
    counts = discovery.run(db_session)
    assert counts["dropped_invalid"] == 1
    assert counts["added"] == 0
    assert counts["researched"] == 0  # dead symbols never reach research


def test_research_failure_stores_candidate_without_rationale(
    db_session, stub_market, stub_chat, stub_search, stub_fetch
):
    """A finalist whose deep-research call dies (e.g. a 429) is stored thin
    rather than lost — the scan already spent the searches finding it."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "A", "content": "snip"},
        ],
        "power grid AI datacenter electricity suppliers": [],
    }
    stub_chat["answers"] = [
        PLAN_ANSWER,
        '{"candidates": [{"ticker": "NEWT", "name": "N", "thesis": "t", "result": 1}]}',
        llm_providers.RateLimitError("429 slow down"),
    ]
    stub_market["quotes"]["NEWT"] = {"price": 50.0, "prev_close": 49.0}

    counts = discovery.run(db_session)

    assert counts["added"] == 1
    assert counts["researched"] == 0
    stored = db_session.scalars(
        select(Candidate).where(Candidate.ticker == "NEWT")
    ).one()
    assert stored.rationale is None
    assert stored.thesis == "t"  # the triage lead survives
    assert len(stub_chat["calls"]) == 3  # a quota error is not retried


def test_research_empty_answer_retries_at_low_think(
    db_session, stub_market, stub_chat, stub_search, stub_fetch
):
    """The 2026-08-29 scan: at think=max the reasoning trace ate the whole
    research budget and two of three finalists were stored thin. An empty
    answer now earns one retry at the cheap level, whose rationale is stored."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "A", "content": "snip"},
        ],
        "power grid AI datacenter electricity suppliers": [],
    }
    stub_chat["answers"] = [
        PLAN_ANSWER,
        '{"candidates": [{"ticker": "NEWT", "name": "N", "thesis": "t", "result": 1}]}',
        "<think>budget gone</think>",  # strips to nothing — the 08-29 shape
        RATIONALE,
    ]
    stub_market["quotes"]["NEWT"] = {"price": 50.0, "prev_close": 49.0}

    counts = discovery.run(db_session)

    assert counts["researched"] == 1
    stored = db_session.scalars(
        select(Candidate).where(Candidate.ticker == "NEWT")
    ).one()
    assert stored.rationale == RATIONALE
    assert stub_chat["kwargs"][2]["think"] == news.llm_config(db_session)[1]
    assert stub_chat["kwargs"][3]["think"] == "low"
    assert stub_chat["kwargs"][3]["max_tokens"] == discovery.RESEARCH_MAX_TOKENS


def test_research_timeout_twice_stores_thin(
    db_session, stub_market, stub_chat, stub_search, stub_fetch
):
    """Two transport failures on the research pass: the finalist is still
    stored (thin), the scan completes and stamps."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "A", "content": "snip"},
        ],
        "power grid AI datacenter electricity suppliers": [],
    }
    stub_chat["answers"] = [
        PLAN_ANSWER,
        '{"candidates": [{"ticker": "NEWT", "name": "N", "thesis": "t", "result": 1}]}',
        llm_providers.TransportError("Claude Code took longer than 600s"),
        llm_providers.TransportError("Claude Code took longer than 600s"),
    ]
    stub_market["quotes"]["NEWT"] = {"price": 50.0, "prev_close": 49.0}

    counts = discovery.run(db_session)

    assert counts == {
        "queries": 2, "proposed": 1, "skipped_known": 0, "shortlisted": 1,
        "researched": 0, "dropped_invalid": 0, "added": 1,
    }
    assert len(stub_chat["calls"]) == 4
    assert discovery.last_scan_at(db_session) is not None


def test_research_fetch_degrades_to_snippet(
    db_session, stub_market, stub_chat, stub_search, stub_fetch
):
    """A refused page fetch (paywall/bot-hostile — ~10% of fetches on a
    normal day) degrades to the search snippet, the news idiom; the research
    pass still runs and its rationale is stored."""
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    stub_search["results"] = {
        "defensive dividend stocks europe": [
            {"url": "https://e.example/a", "title": "A", "content": "the fallback snippet"},
        ],
        "power grid AI datacenter electricity suppliers": [],
    }
    stub_fetch["error_for"] = {"https://e.example/a"}
    stub_chat["answers"] = [
        PLAN_ANSWER,
        '{"candidates": [{"ticker": "NEWT", "name": "N", "thesis": "t", "result": 1}]}',
        RATIONALE,
    ]
    stub_market["quotes"]["NEWT"] = {"price": 50.0, "prev_close": 49.0}

    counts = discovery.run(db_session)

    assert counts["researched"] == 1
    _, research_user = stub_chat["calls"][2]
    assert "the fallback snippet" in research_user
    assert "search snippet" in research_user  # labeled as degraded, not fetched


def test_parse_non_list_payloads_are_safe():
    """A model answering a scalar where an array is required must degrade to
    [] (a friendly 'nothing usable'), not crash the run with a TypeError."""
    assert discovery._parse_queries('{"queries": true}') == []
    assert discovery._parse_queries('{"queries": 5}') == []
    assert discovery._parse_candidates('{"candidates": {"ticker": "X"}}') == []


def test_parse_queries_defensive():
    assert discovery._parse_queries("garbage") == []
    fenced = '```json\n{"queries": [{"query": "q", "angle": "nonsense", "rationale": "r"}]}\n```'
    [q] = discovery._parse_queries(fenced)
    assert q["angle"] == "consequence"  # unknown angle defaults, not drops
    many = {
        "queries": [
            {"query": f"q{i}", "angle": "gap", "rationale": ""} for i in range(20)
        ]
    }
    import json

    assert len(discovery._parse_queries(json.dumps(many))) == discovery.MAX_QUERIES


def test_parse_candidates_rejects_bad_symbols():
    import json

    raw = {
        "candidates": [
            {"ticker": "ads.de", "name": "Adidas", "thesis": "t", "result": 1},
            {"ticker": "BRK-B", "name": "Berkshire", "thesis": "t", "result": "2"},
            {"ticker": "NOT A TICKER", "name": "junk", "thesis": "t", "result": 1},
            {"ticker": "WAYTOOLONGSYMBOL", "name": "junk", "thesis": "t", "result": 1},
            {"ticker": "", "name": "junk", "thesis": "t", "result": 1},
        ]
    }
    parsed = discovery._parse_candidates(json.dumps(raw))
    assert [c["ticker"] for c in parsed] == ["ADS.DE", "BRK-B"]
    assert parsed[1]["result"] == 2


def test_known_tickers(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    db_session.add(Candidate(ticker="OLDC", source="gap", status="dismissed"))
    db_session.commit()
    known = discovery.known_tickers(db_session)
    assert {"AAPL", "CAT", "NVDA", "OLDC", "MARKET"} <= known


def test_opportunities_digest_excludes_the_pool(
    db_session, stub_market, stub_signals
):
    """The moves digest carries the watchlist research pack and the macro
    MARKET NARRATIVE — and NEVER the discovery pool, even when candidates
    are pending (2026-08-06): promotion is the
    investor's decision in the app, so an unpromoted name must be invisible
    to the lens that sizes entries."""
    seed_portfolio(db_session, stub_market)
    digest0 = advisor.build_digest(db_session, kind="moves")
    assert "WATCHLIST RESEARCH" in digest0
    assert "MARKET NARRATIVE" in digest0
    assert "DISCOVERY CANDIDATES" not in digest0

    db_session.add_all(
        [
            Candidate(
                ticker="NEWT", name="Newton Utilities", source="gap",
                theme="EUR ballast", thesis="Cheap EUR utility",
                evidence_url="https://e.example/a", evidence_title="Euro picks",
                last_price=50.0, currency="USD", status="new",
                market_cap=5_000_000_000, pe_ratio=21.5,
                dividend_yield_pct=1.2, week52_low=40.0, week52_high=60.0,
            ),
            Candidate(
                ticker="BADC", source="consequence", status="dismissed",
                dismiss_reason="cant_buy",
            ),
        ]
    )
    db_session.commit()
    stub_market["quotes"]["NEWT"] = {"price": 52.0, "prev_close": 50.0}

    digest = advisor.build_digest(db_session, kind="moves")
    assert "WATCHLIST RESEARCH" in digest
    assert "MARKET NARRATIVE" in digest
    # Pending and dismissed candidates alike stay out of the payload.
    assert "DISCOVERY CANDIDATES" not in digest
    assert "NEWT" not in digest
    assert "BADC" not in digest
    # Shape still comes from the shared sections, not a repeated gap profile.
    assert "PORTFOLIO GAP PROFILE" not in digest
    assert "PERFORMANCE & RISK" in digest


def test_discovery_stays_out_of_the_moves_mandate():
    assert "prospector" not in advisor.KINDS
    assert "scout" not in advisor.KINDS
    assert not hasattr(advisor, "PROSPECTOR_SYSTEM")
    # The moves universe is closed to holdings + watchlist; the pool is the
    # investor's promote-or-dismiss space, not the lens's (2026-08-06).
    assert "DISCOVERY CANDIDATES" not in advisor.MOVES_SYSTEM
    assert "WATCHLIST RESEARCH" in advisor.MOVES_SYSTEM
    assert "Your universe is CLOSED" in advisor.MOVES_SYSTEM


def test_pool_route_serves_rationale(db_session, stub_market):
    """The pool GET with ?full=true ships the research write-up (null on
    legacy rows): a script reads it there. The plain GET says only whether
    there is one; the UI's 'Why' block loads it per candidate."""
    db_session.add_all(
        [
            Candidate(ticker="RSCH", source="gap", status="new", sector="Utilities",
                      rationale="Chain: A -> B."),
            Candidate(ticker="THIN", source="gap", status="new", sector="Other"),
        ]
    )
    db_session.commit()
    out = get_candidates(db_session, full=True)
    by = {c.ticker: c for c in out.candidates}
    assert by["RSCH"].rationale == "Chain: A -> B."
    assert by["THIN"].rationale is None
    summary = {c.ticker: c for c in get_candidates(db_session).candidates}
    assert summary["RSCH"].has_rationale is True and summary["THIN"].has_rationale is False


def test_candidate_sector_backfilled_and_persisted(db_session, stub_market):
    from app.routers.discovery import get_candidates

    db_session.add(Candidate(ticker="AAPL", source="gap", status="new"))
    db_session.commit()
    stub_market["info"] = {"AAPL": {"sector": "Technology"}}

    aapl = next(c for c in get_candidates(db_session).candidates if c.ticker == "AAPL")
    assert aapl.sector == "Technology"
    # Persisted: a second list no longer depends on market data.
    stub_market["info"] = {}
    again = next(c for c in get_candidates(db_session).candidates if c.ticker == "AAPL")
    assert again.sector == "Technology"


def test_candidate_sector_fallbacks(db_session, stub_market):
    from app.routers.discovery import get_candidates

    db_session.add_all([
        Candidate(ticker="XYZ", source="gap", status="new"),  # no sector -> Other
        Candidate(ticker="BTC-USD", source="consequence", status="new"),  # -> Crypto
    ])
    db_session.commit()
    stub_market["info"] = {"XYZ": {"quoteType": "ETF"}}
    got = {c.ticker: c.sector for c in get_candidates(db_session).candidates}
    assert got["XYZ"] == "Other"
    assert got["BTC-USD"] == "Crypto"


def test_promote_creates_watchlist_item(db_session):
    db_session.add(
        Candidate(ticker="NEWT", source="gap", thesis="Cheap EUR utility", status="new")
    )
    db_session.commit()
    candidate = db_session.scalars(select(Candidate)).one()

    out = promote_candidate(candidate.id, db_session)
    assert out.status == "promoted"
    assert out.resolved_at is not None
    item = db_session.scalars(select(WatchlistItem)).one()
    assert item.ticker == "NEWT"
    assert item.notes == "[discovery] Cheap EUR utility"


def test_promote_does_not_duplicate_a_watched_ticker(db_session):
    """A pending candidate whose ticker is already on the watchlist promotes
    without adding a second row."""
    db_session.add_all(
        [
            WatchlistItem(ticker="NEWT", notes="added by hand"),
            Candidate(ticker="NEWT", source="gap", thesis="t", status="new"),
        ]
    )
    db_session.commit()
    candidate = db_session.scalars(select(Candidate)).one()
    promote_candidate(candidate.id, db_session)
    rows = db_session.scalars(
        select(WatchlistItem).where(WatchlistItem.ticker == "NEWT")
    ).all()
    assert len(rows) == 1
    assert rows[0].notes == "added by hand"  # the existing row is left intact


def test_resolving_is_one_way(db_session):
    """A resolved candidate can't be re-resolved — a dismissed name must not
    be promotable back onto the watchlist via a direct API call."""
    db_session.add(Candidate(ticker="NEWT", source="gap", status="new"))
    db_session.commit()
    candidate = db_session.scalars(select(Candidate)).one()

    dismiss_candidate(candidate.id, db=db_session)
    with pytest.raises(HTTPException) as exc:
        promote_candidate(candidate.id, db_session)
    assert exc.value.status_code == 409
    # No watchlist row leaked from the refused promote.
    assert db_session.scalars(select(WatchlistItem)).all() == []
    # Re-dismiss is refused too.
    with pytest.raises(HTTPException) as exc2:
        dismiss_candidate(candidate.id, db=db_session)
    assert exc2.value.status_code == 409


def test_dismiss_and_404(db_session):
    db_session.add(Candidate(ticker="NEWT", source="gap", status="new"))
    db_session.commit()
    candidate = db_session.scalars(select(Candidate)).one()
    out = dismiss_candidate(candidate.id, db=db_session)
    assert out.status == "dismissed"
    assert out.dismiss_reason is None  # reasonless dismissal stays valid
    with pytest.raises(HTTPException) as exc:
        promote_candidate(999, db_session)
    assert exc.value.status_code == 404


def test_dismiss_with_reason_stored_and_planner_learns(db_session):
    """A one-tap reason persists on the row, renders in dismissed_patterns()
    for the scan planner — and "not_now" (timing, not taste) never does."""
    db_session.add_all(
        [
            Candidate(ticker="RRL", source="gap", status="new"),
            Candidate(ticker="LATR", source="gap", status="new"),
            Candidate(ticker="BARE", source="consequence", status="new"),
        ]
    )
    db_session.commit()
    ids = {c.ticker: c.id for c in db_session.scalars(select(Candidate))}

    out = dismiss_candidate(ids["RRL"], DismissRequest(reason="cant_buy"), db_session)
    assert out.status == "dismissed"
    assert out.dismiss_reason == "cant_buy"
    dismiss_candidate(ids["LATR"], DismissRequest(reason="not_now"), db_session)
    dismiss_candidate(ids["BARE"], db=db_session)  # no reason given

    lines = "\n".join(discovery.dismissed_patterns(db_session))
    assert "don't propose more of the same pattern" in lines
    assert "not buyable on the investor's broker: RRL" in lines
    # A "not now" rides back as a SOFT pattern (decision D4, 2026-09-06 review
    # E8: 78 of 88 dismissals were "not now" — at that rate it is the taste).
    assert "passed on for now" in lines and "LATR" in lines
    assert "BARE" not in lines  # reasonless dismissals teach nothing

    # And the whole block vanishes when nothing carries a reason.
    db_session.query(Candidate).filter(Candidate.ticker.in_(["RRL", "LATR"])).delete()
    db_session.commit()
    assert discovery.dismissed_patterns(db_session) == []

    # The reason vocabulary is closed — prose is rejected at the schema edge.
    with pytest.raises(ValidationError):
        DismissRequest(reason="just because")


def test_get_candidates_lists_newest_first(db_session, stub_market):
    db_session.add_all(
        [
            Candidate(ticker="AAA", source="gap", status="new"),
            Candidate(ticker="BBB", source="consequence", status="dismissed"),
        ]
    )
    db_session.commit()
    res = get_candidates(db_session)
    assert [c.ticker for c in res.candidates] == ["BBB", "AAA"]


def test_candidate_quotes_endpoint(db_session, stub_market):
    """GET /quotes serves live price + move since discovery for pending rows
    only — quoteless tickers are absent, and the pool GET itself never
    touches market data (it must stay instant for a big pool)."""
    db_session.add_all(
        [
            Candidate(ticker="NEWT", source="gap", status="new", last_price=50.0),
            Candidate(ticker="DARK", source="gap", status="new", last_price=10.0),
            Candidate(ticker="ZERO", source="gap", status="new", last_price=None),
            Candidate(
                ticker="BADC", source="consequence", status="dismissed",
                last_price=20.0,
            ),
        ]
    )
    db_session.commit()
    stub_market["quotes"]["NEWT"] = {"price": 55.0, "prev_close": 54.0}
    stub_market["quotes"]["ZERO"] = {"price": 7.0, "prev_close": 7.0}
    stub_market["quotes"]["BADC"] = {"price": 99.0, "prev_close": 99.0}
    # DARK gets no quote at all.

    res = get_candidate_quotes(db_session)
    by = {q.ticker: q for q in res.quotes}
    assert by["NEWT"].live_price == 55.0
    assert by["NEWT"].since_discovery_pct == pytest.approx(10.0)
    assert by["ZERO"].live_price == 7.0
    assert by["ZERO"].since_discovery_pct is None  # no discovery price stored
    assert "DARK" not in by  # quoteless -> absent, the stored price shows
    assert "BADC" not in by  # resolved rows aren't quoted at all

    # The pool GET stays market-free: even with quotes stubbed in, its rows
    # carry no live fields (they moved to /quotes on purpose).
    pool = get_candidates(db_session)
    assert not hasattr(pool.candidates[0], "live_price")
    assert pool.llm_enabled is False and pool.web_enabled is False  # flags still ride the pool GET


def test_run_endpoint_maps_provider_error(db_session):
    with pytest.raises(HTTPException) as exc:
        run_discovery(db_session)
    assert exc.value.status_code == 503
