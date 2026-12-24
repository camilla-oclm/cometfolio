from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.models import NewsArticle, Setting
from app.routers.news import analyze_news, deep_dive_news, get_news, refresh_news
from app.routers.settings import SettingsUpdate, update_settings
from app.services import llm_catalog, llm_providers, news


@pytest.fixture
def stub_llm(monkeypatch):
    """Patch llm_providers with controllable search results, pages and chat
    answers. Gating (require_llm) is left real, so tests exercise it."""
    state = {
        "results": [],          # what web_search returns
        "pages": {},            # url -> {"title", "content"} for web_fetch
        "fetch_fail": set(),    # urls whose fetch raises
        "search_error": None,   # message -> web_search raises
        "queries": [],          # queries seen
        "chat_answers": [],     # consumed in order; an Exception is raised
        "chat_calls": [],       # (model, user prompt) seen
        "chat_kwargs": [],      # extra kwargs (think, max_tokens, ...) per call
    }

    def fake_search(db, query, max_results=5, name=None):
        if state["search_error"]:
            raise llm_providers.ProviderError(state["search_error"])
        state["queries"].append(query)
        return state["results"][:max_results]

    def fake_fetch(db, url):
        if url in state["fetch_fail"]:
            raise llm_providers.ProviderError("fetch failed")
        return state["pages"].get(url, {})

    def fake_chat(db, model, system, user, schema=None, **kwargs):
        llm_providers.require_llm(db)
        state["chat_calls"].append((model, user))
        state["chat_kwargs"].append(kwargs)
        answer = state["chat_answers"].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(llm_providers, "web_search", fake_search)
    monkeypatch.setattr(llm_providers, "web_fetch", fake_fetch)
    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    monkeypatch.setattr(news, "_analyze_failures", {})
    return state


def enable_llm(db):
    db.add(Setting(key="llm_enabled", value="1"))
    db.commit()


def add_article(db, ticker="AAPL", url="https://x.com/1", **kwargs):
    article = NewsArticle(
        ticker=ticker,
        url=url,
        fetched_at=datetime.now(timezone.utc),
        content=kwargs.pop("content", "Some article body"),
        **kwargs,
    )
    db.add(article)
    db.commit()
    return article


def result(url, title="A headline", content="snippet"):
    return {"title": title, "url": url, "content": content}


def test_aggregate_stores_fetched_articles(db_session, stub_market, stub_llm):
    stub_market["info"]["AAPL"] = {"shortName": "Apple Inc."}
    stub_llm["results"] = [
        result("https://news.example.com/a"),
        result("https://blog.example.org/b", title="Search title"),
    ]
    stub_llm["pages"] = {
        "https://news.example.com/a": {"title": "Full title A", "content": "Body A"},
        "https://blog.example.org/b": {"content": "Body B"},  # no page title
    }

    counts = news.aggregate(db_session, "AAPL")

    assert counts == {
        "found": 2, "added": 2, "failed": 0,
        "fetched": 2, "fetch_failed": 0, "fetch_skipped": 0,
    }
    # Company name feeds the query; bare ticker would search poorly.
    assert stub_llm["queries"] == ["AAPL Apple Inc. stock news"]
    arts = news.list_articles(db_session, "AAPL")
    assert [a.url for a in arts] == [
        "https://blog.example.org/b",
        "https://news.example.com/a",
    ]
    by_url = {a.url: a for a in arts}
    assert by_url["https://news.example.com/a"].title == "Full title A"
    assert by_url["https://news.example.com/a"].content == "Body A"
    # Without a page title, the search-result title is kept.
    assert by_url["https://blog.example.org/b"].title == "Search title"
    assert by_url["https://news.example.com/a"].source == "news.example.com"
    assert all(a.sentiment is None for a in arts)  # phase 2 untouched


def test_aggregate_without_company_name_uses_bare_ticker(
    db_session, stub_market, stub_llm
):
    counts = news.aggregate(db_session, "AAPL")
    assert counts == {
        "found": 0, "added": 0, "failed": 0,
        "fetched": 0, "fetch_failed": 0, "fetch_skipped": 0,
    }
    assert stub_llm["queries"] == ["AAPL stock news"]


def test_refresh_dedupes_stored_urls(db_session, stub_market, stub_llm):
    stub_llm["results"] = [result("https://x.com/1")]
    stub_llm["pages"]["https://x.com/1"] = {"content": "Body"}
    assert news.aggregate(db_session, "AAPL")["added"] == 1

    # Same URL again, plus a new one: only the new one is fetched/added.
    stub_llm["results"] = [result("https://x.com/1"), result("https://x.com/2")]
    stub_llm["pages"]["https://x.com/2"] = {"content": "Body 2"}
    assert news.aggregate(db_session, "AAPL") == {
        "found": 2, "added": 1, "failed": 0,
        "fetched": 1, "fetch_failed": 0, "fetch_skipped": 0,
    }
    assert len(news.list_articles(db_session, "AAPL")) == 2


def test_fetch_failure_falls_back_to_search_snippet(db_session, stub_market, stub_llm):
    stub_llm["results"] = [
        result("https://x.com/snippet", content="the snippet"),
        result("https://x.com/lost", content=""),
    ]
    stub_llm["fetch_fail"] = {"https://x.com/snippet", "https://x.com/lost"}

    counts = news.aggregate(db_session, "AAPL")

    # both fetches were refused; one still survived via its search snippet
    assert counts == {
        "found": 2, "added": 1, "failed": 1,
        "fetched": 2, "fetch_failed": 2, "fetch_skipped": 0,
    }
    (art,) = news.list_articles(db_session, "AAPL")
    assert art.url == "https://x.com/snippet"
    assert art.content == "the snippet"


# ---------- Negative cache for failed fetches ----------


def _backdate_failure(db, url, days):
    from app.models import NewsFetchFailure

    row = db.get(NewsFetchFailure, url)
    row.failed_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    db.commit()
    return row.failed_at


def test_failed_fetch_is_skipped_inside_the_ttl_and_retried_after(
    db_session, stub_market, stub_llm
):
    """A page the provider could not read is not asked for again within
    FETCH_FAILURE_TTL_DAYS (the same paywalled URL cost a call on every
    sweep before), but gets another chance once the TTL has passed."""
    from app.models import NewsFetchFailure

    url = "https://paywall.example.com/story"
    stub_llm["results"] = [result(url, content="the snippet")]
    stub_llm["fetch_fail"] = {url}
    counts = news.aggregate(db_session, "AAPL")
    assert counts["fetched"] == 1 and counts["fetch_failed"] == 1
    assert counts["fetch_skipped"] == 0
    row = db_session.get(NewsFetchFailure, url)
    assert row is not None and "fetch failed" in row.error

    # The same URL surfaces for another ticker (per-ticker dedupe would
    # fetch it again). The page is readable now — and still not asked for;
    # the snippet fallback stores the article all the same.
    stub_llm["fetch_fail"] = set()
    stub_llm["pages"][url] = {"title": "Full", "content": "Body"}
    counts = news.aggregate(db_session, "MSFT")
    assert counts["fetched"] == 0 and counts["fetch_skipped"] == 1
    assert counts["added"] == 1
    (art,) = news.list_articles(db_session, "MSFT")
    assert art.content == "the snippet"

    # Past the TTL the URL is fair game again.
    _backdate_failure(db_session, url, news.FETCH_FAILURE_TTL_DAYS + 1)
    counts = news.aggregate(db_session, "NVDA")
    assert counts["fetched"] == 1 and counts["fetch_skipped"] == 0
    (art,) = news.list_articles(db_session, "NVDA")
    assert art.content == "Body"


def test_repeat_failure_after_the_ttl_restarts_the_clock(
    db_session, stub_market, stub_llm
):
    from app.models import NewsFetchFailure

    url = "https://paywall.example.com/story"
    stub_llm["results"] = [result(url, content="snippet")]
    stub_llm["fetch_fail"] = {url}
    news.aggregate(db_session, "AAPL")
    old = _backdate_failure(db_session, url, news.FETCH_FAILURE_TTL_DAYS + 1)

    counts = news.aggregate(db_session, "MSFT")  # retried, refused again
    assert counts["fetched"] == 1 and counts["fetch_failed"] == 1
    db_session.expire_all()
    assert db_session.query(NewsFetchFailure).count() == 1  # upserted, one row per URL
    assert db_session.get(NewsFetchFailure, url).failed_at > old
    assert news.aggregate(db_session, "NVDA")["fetch_skipped"] == 1


def test_transient_fetch_errors_are_not_cached(
    db_session, stub_market, stub_llm, monkeypatch
):
    """A 429 quota pause or a network blip says nothing about the URL: it
    counts as a failed fetch for the outage alarm but earns no week-long
    skip — the next sweep must try the page for real."""
    from app.models import NewsFetchFailure

    url = "https://news.example.com/fine"
    stub_llm["results"] = [result(url, content="snippet")]
    for exc in (
        llm_providers.RateLimitError("429"),
        llm_providers.TransportError("ReadTimeout"),
    ):
        def refuse(db, u, exc=exc):
            raise exc

        monkeypatch.setattr(llm_providers, "web_fetch", refuse)
        db_session.query(NewsArticle).delete()
        db_session.commit()
        assert news.aggregate(db_session, "AAPL")["fetch_failed"] == 1
        assert db_session.query(NewsFetchFailure).count() == 0

    monkeypatch.setattr(llm_providers, "web_fetch", lambda db, u: {"content": "Body"})
    counts = news.aggregate(db_session, "MSFT")
    assert counts["fetched"] == 1 and counts["fetch_skipped"] == 0
    (art,) = news.list_articles(db_session, "MSFT")
    assert art.content == "Body"


def test_content_is_truncated(db_session, stub_market, stub_llm):
    stub_llm["results"] = [result("https://x.com/long")]
    stub_llm["pages"]["https://x.com/long"] = {"content": "x" * 30_000}
    news.aggregate(db_session, "AAPL")
    (art,) = news.list_articles(db_session, "AAPL")
    assert len(art.content) == news.MAX_CONTENT_CHARS


def test_list_orders_newest_first_with_unknown_dates_last(db_session):
    def add(url, published_at):
        db_session.add(
            NewsArticle(
                ticker="AAPL",
                url=url,
                fetched_at=datetime.now(timezone.utc),
                published_at=published_at,
                content="c",
            )
        )

    add("https://x.com/old", datetime(2026, 6, 1))
    add("https://x.com/undated", None)
    add("https://x.com/new", datetime(2026, 6, 10))
    db_session.commit()

    urls = [a.url for a in news.list_articles(db_session, "AAPL")]
    assert urls == ["https://x.com/new", "https://x.com/old", "https://x.com/undated"]


def test_gating_raises_before_any_http(db_session):
    # Real (unstubbed) client: switched off -> error before any network call.
    with pytest.raises(llm_providers.ProviderError, match="disabled"):
        llm_providers.web_search(db_session, "q")
    with pytest.raises(llm_providers.ProviderError, match="disabled"):
        llm_providers.web_fetch(db_session, "https://x.com")


def test_router_maps_provider_error_to_503(db_session, stub_market, stub_llm):
    stub_llm["search_error"] = "News web search is disabled"
    with pytest.raises(HTTPException) as exc:
        refresh_news("AAPL", db_session)
    assert exc.value.status_code == 503
    assert "disabled" in exc.value.detail


def test_get_news_returns_stored_articles_and_status(db_session):
    db_session.add(
        NewsArticle(
            ticker="AAPL",
            url="https://x.com/1",
            fetched_at=datetime.now(timezone.utc),
            content="c",
        )
    )
    db_session.commit()

    out = get_news("aapl", db_session)
    assert [a.url for a in out.articles] == ["https://x.com/1"]
    assert out.web_enabled is False and out.llm_enabled is False
    assert out.llm_ready is True  # conftest's stand-in Claude Code counts as installed


def test_get_news_pages_the_list_and_ships_an_excerpt_not_the_page_text(db_session):
    """The MARKET list had grown to 824 articles with up to 20k characters
    of page text each: 7.8 MB of JSON for a page that shows eight excerpts.
    The newest `limit` come back, each with its excerpt; the counts and the
    sentiment rollup still cover every stored article."""
    now = datetime.now(timezone.utc)
    for i in range(5):
        db_session.add(
            NewsArticle(
                ticker="AAPL",
                url=f"https://x.com/{i}",
                published_at=now - timedelta(days=i),
                fetched_at=now,
                content="Body   with\n\nspacing. " + "x" * 20_000,
                sentiment="bullish" if i >= 2 else None,
                sentiment_score=0.5 if i >= 2 else None,
                analyzed_at=now if i >= 2 else None,
            )
        )
    db_session.commit()

    out = get_news("AAPL", db_session, limit=2)

    assert [a.url for a in out.articles] == ["https://x.com/0", "https://x.com/1"]  # newest first
    assert out.total == 5 and out.unanalyzed == 2
    assert out.sentiment is not None and out.sentiment.analyzed == 3  # beyond the page too
    excerpt = out.articles[0].excerpt
    assert excerpt.startswith("Body with spacing. xxx") and excerpt.endswith("…")
    assert len(excerpt) == NewsArticle.EXCERPT_CHARS + 1
    assert "content" not in out.articles[0].model_dump()
    assert len(get_news("AAPL", db_session).articles) == 5  # the default page holds them all


# ---------- Settings: keys, toggles, masking ----------


def test_settings_switches_roundtrip_and_an_old_key_field_is_ignored(db_session):
    # An old client still sending the Ollama key: the field is ignored and
    # nothing is stored.
    out = update_settings(
        SettingsUpdate.model_validate({"news_web_enabled": True, "ollama_api_key": "sk-secret-123"}),
        db_session,
    )
    assert out.news_web_enabled is True and out.llm_enabled is False
    assert db_session.get(Setting, "ollama_api_key") is None
    assert "sk-secret-123" not in str(out.model_dump())

    out = update_settings(SettingsUpdate(llm_enabled=True), db_session)
    assert out.llm_enabled is True
    assert out.news_web_enabled is True  # the other switch untouched


def test_settings_llm_fields_and_model_reset(db_session):
    out = update_settings(SettingsUpdate(news_model="claude-sonnet-5-6"), db_session)
    assert out.news_model == "claude-sonnet-5-6"
    # Blank model falls back to the News default.
    out = update_settings(SettingsUpdate(news_model=""), db_session)
    assert out.news_model == "claude-haiku-5-5"


# ---------- Sentiment analysis (phase 2) ----------


def test_analyze_writes_normalized_sentiment(db_session, stub_llm):
    enable_llm(db_session)
    add_article(db_session, url="https://x.com/1", title="Up")
    add_article(db_session, url="https://x.com/2", title="Down")
    stub_llm["chat_answers"] = [
        # Clean answer, exactly as prompted (for /2 — newest first).
        '{"sentiment": "bearish", "score": -0.6, "rationale": "Guidance cut."}',
        # Fenced, synonym label, alternate rationale key, score out of range.
        '```json\n{"sentiment": "Positive", "score": 1.7, "reasoning": "Beat."}\n```',
    ]

    counts = news.analyze(db_session, "AAPL")

    assert counts == {"analyzed": 2, "failed": 0, "remaining": 0}
    by_url = {a.url: a for a in news.list_articles(db_session, "AAPL")}
    assert by_url["https://x.com/2"].sentiment == "bearish"
    assert by_url["https://x.com/2"].sentiment_score == -0.6
    assert by_url["https://x.com/2"].sentiment_rationale == "Guidance cut."
    assert by_url["https://x.com/1"].sentiment == "bullish"  # Positive -> bullish
    assert by_url["https://x.com/1"].sentiment_score == 1.0  # clamped
    assert by_url["https://x.com/1"].sentiment_rationale == "Beat."
    assert all(a.sentiment_model == "claude-haiku-5-5" for a in by_url.values())
    assert all(a.analyzed_at is not None for a in by_url.values())


def test_analyze_skips_already_analyzed_and_sends_full_content(db_session, stub_llm):
    enable_llm(db_session)
    add_article(
        db_session,
        url="https://x.com/done",
        sentiment="neutral",
        analyzed_at=datetime.now(timezone.utc),
    )
    content = "y" * news.MAX_CONTENT_CHARS  # as large as storage allows
    add_article(db_session, url="https://x.com/pending", content=content)
    stub_llm["chat_answers"] = ['{"sentiment": "neutral", "score": 0}']

    counts = news.analyze(db_session, "AAPL")

    assert counts == {"analyzed": 1, "failed": 0, "remaining": 0}
    assert len(stub_llm["chat_calls"]) == 1  # the analyzed one wasn't re-sent
    _, prompt = stub_llm["chat_calls"][0]
    assert content in prompt  # the whole stored article reaches the model


def test_analyze_unparseable_answer_stays_pending(db_session, stub_llm):
    enable_llm(db_session)
    add_article(db_session)
    stub_llm["chat_answers"] = ["Looks pretty good to me!", "Still prose."]

    counts = news.analyze(db_session, "AAPL")

    assert counts == {"analyzed": 0, "failed": 1, "remaining": 1}
    assert len(stub_llm["chat_calls"]) == 2  # the configured level, then the cheap one
    (art,) = news.list_articles(db_session, "AAPL")
    assert art.analyzed_at is None  # a retry can pick it up


def test_analyze_retries_an_unusable_rating_at_the_cheap_level(db_session, stub_llm):
    """The Fed's projection tables (2026-09-16): at think=max the reasoning
    trace spent the whole budget and the answer came back empty — on every
    sweep. One retry at the cheap level rates it."""
    enable_llm(db_session)
    update_settings(SettingsUpdate(news_think="max"), db_session)
    add_article(db_session)
    stub_llm["chat_answers"] = ["", '{"sentiment": "neutral", "score": 0.0, "rationale": "tables"}']

    counts = news.analyze(db_session, "AAPL")

    assert counts == {"analyzed": 1, "failed": 0, "remaining": 0}
    assert [k["think"] for k in stub_llm["chat_kwargs"]] == ["max", "low"]
    (art,) = news.list_articles(db_session, "AAPL")
    assert art.sentiment == "neutral" and art.analyzed_at is not None


def test_analyze_stops_asking_about_an_article_that_never_rates(db_session, stub_llm):
    """Unusable at both levels, run after run: after MAX_ANALYZE_FAILURES
    the article is left alone and no longer counts as remaining, so the
    sweep's drain loop ends and later sweeps spend nothing on it."""
    enable_llm(db_session)
    add_article(db_session, url="https://x.com/pill")
    stub_llm["chat_answers"] = ["prose"] * (2 * news.MAX_ANALYZE_FAILURES)

    for _ in range(news.MAX_ANALYZE_FAILURES):
        assert news.analyze(db_session, "AAPL")["failed"] == 1
    assert news.analyze(db_session, "AAPL") == {"analyzed": 0, "failed": 0, "remaining": 0}
    assert len(stub_llm["chat_calls"]) == 2 * news.MAX_ANALYZE_FAILURES

    # A fresh article is still rated; the given-up one stays unanalyzed.
    add_article(db_session, url="https://x.com/fresh")
    stub_llm["chat_answers"] = ['{"sentiment": "bullish", "score": 0.4, "rationale": "r"}']
    assert news.analyze(db_session, "AAPL") == {"analyzed": 1, "failed": 0, "remaining": 0}
    pending = [a for a in news.list_articles(db_session, "AAPL") if a.analyzed_at is None]
    assert [a.url for a in pending] == ["https://x.com/pill"]


def test_analyze_transport_error_keeps_partial_progress(db_session, stub_llm):
    enable_llm(db_session)
    add_article(db_session, url="https://x.com/1")
    add_article(db_session, url="https://x.com/2")
    stub_llm["chat_answers"] = [
        '{"sentiment": "bullish", "score": 0.5, "rationale": "r"}',
        llm_providers.ProviderError("Claude Code failed"),
    ]

    with pytest.raises(llm_providers.ProviderError):
        news.analyze(db_session, "AAPL")

    rated = [a for a in news.list_articles(db_session, "AAPL") if a.sentiment]
    assert len(rated) == 1  # the first article's rating was kept


def test_analyze_gating_and_router_503(db_session, stub_llm):
    add_article(db_session)
    with pytest.raises(llm_providers.ProviderError, match="disabled"):
        news.analyze(db_session, "AAPL")
    with pytest.raises(HTTPException) as exc:
        analyze_news("AAPL", db_session)
    assert exc.value.status_code == 503


def test_get_news_includes_sentiment_summary(db_session):
    add_article(
        db_session, url="https://x.com/1", sentiment="bullish", sentiment_score=0.8
    )
    add_article(
        db_session, url="https://x.com/2", sentiment="bullish", sentiment_score=0.4
    )
    add_article(
        db_session, url="https://x.com/3", sentiment="bearish", sentiment_score=-0.3
    )
    add_article(db_session, url="https://x.com/4")  # not analyzed

    out = get_news("AAPL", db_session)

    assert out.sentiment is not None
    assert out.sentiment.analyzed == 3
    assert out.sentiment.bullish == 2
    assert out.sentiment.bearish == 1
    assert out.sentiment.avg_score == pytest.approx(0.3)
    assert out.sentiment.label == "bullish"
    assert out.llm_enabled is False


def test_get_news_sentiment_none_when_unanalyzed(db_session):
    add_article(db_session)
    assert get_news("AAPL", db_session).sentiment is None


def test_rollup_windows_out_stale_articles(db_session):
    """The rollup is a mood gauge: only the last ROLLUP_WINDOW_DAYS of
    articles count (published date, falling back to fetched). An all-time
    average goes sticky as coverage accumulates and props labels up with
    months-old opinions; a ticker with only stale news reads unrated, not
    as its old opinion."""
    stale = datetime.now(timezone.utc) - timedelta(days=news.ROLLUP_WINDOW_DAYS + 10)
    # Three old bullish ratings that would dominate an all-time average…
    for i in range(3):
        add_article(
            db_session, url=f"https://x.com/old{i}", sentiment="bullish",
            sentiment_score=0.9, published_at=stale,
        )
    # …must lose to one fresh bearish one.
    add_article(
        db_session, url="https://x.com/new", sentiment="bearish",
        sentiment_score=-0.5,
    )

    rollup = news.sentiment_summary(news.list_articles(db_session, "AAPL"))
    assert rollup["analyzed"] == 1
    assert rollup["label"] == "bearish"
    assert rollup["avg_score"] == pytest.approx(-0.5)

    # Published date wins over a recent fetch: an old article fetched today
    # is still old news.
    add_article(
        db_session, url="https://x.com/oldnews", sentiment="bullish",
        sentiment_score=0.9, published_at=stale,
    )
    assert news.sentiment_summary(news.list_articles(db_session, "AAPL"))["analyzed"] == 1

    # Only stale coverage -> unrated, not the old label.
    db_session.query(NewsArticle).filter(
        NewsArticle.url.in_(["https://x.com/new"])
    ).delete(synchronize_session=False)
    db_session.commit()
    assert news.sentiment_summary(news.list_articles(db_session, "AAPL")) is None


# ---------- Deep-dive briefs (phase 3) ----------


def test_deep_dive_stores_brief_with_articles_and_sentiments(
    db_session, stub_market, stub_llm
):
    enable_llm(db_session)
    add_article(
        db_session,
        url="https://x.com/rated",
        title="Contract win",
        content="Body of the rated article",
        sentiment="bullish",
        sentiment_score=0.6,
        sentiment_rationale="Big award.",
    )
    add_article(
        db_session,
        url="https://x.com/raw",
        title="CFO departs",
        content="Body of the unrated article",
    )
    stub_llm["chat_answers"] = ["## Setup\nProse here. [1][2]\n\n## Bottom line\nNet."]

    brief = news.deep_dive(db_session, "AAPL")

    assert brief.id is not None
    assert brief.ticker == "AAPL"
    assert brief.model == "claude-haiku-5-5"
    assert brief.article_count == 2
    assert brief.content.startswith("## Setup")
    # The prompt carries both full contents plus the prior per-article rating.
    _, prompt = stub_llm["chat_calls"][0]
    assert "Body of the rated article" in prompt
    assert "Body of the unrated article" in prompt
    assert "bullish (+0.60) — Big award." in prompt
    # The News default reasoning level, and a budget with room for a
    # think=max trace (~15k tokens) AND the brief.
    kwargs = stub_llm["chat_kwargs"][0]
    assert kwargs["think"] == "medium"
    assert kwargs["max_tokens"] >= 32_000
    # And the brief is folded into the GET response, newest first.
    out = get_news("AAPL", db_session)
    assert [b.id for b in out.briefs] == [brief.id]


def test_deep_dive_caps_articles_at_newest(db_session, stub_market, stub_llm, monkeypatch):
    enable_llm(db_session)
    monkeypatch.setattr(news, "DEEP_DIVE_MAX_ARTICLES", 2)
    for i in range(3):
        add_article(
            db_session,
            url=f"https://x.com/{i}",
            content=f"body-{i}",
            published_at=datetime(2026, 6, 1 + i),
        )
    stub_llm["chat_answers"] = ["A brief."]

    brief = news.deep_dive(db_session, "AAPL")

    assert brief.article_count == 2
    _, prompt = stub_llm["chat_calls"][0]
    assert "body-2" in prompt and "body-1" in prompt  # the two newest
    assert "body-0" not in prompt


def test_deep_dive_empty_or_think_only_answer_stores_nothing(
    db_session, stub_market, stub_llm
):
    """An empty / thinking-only answer earns ONE retry at think="low" (the
    trace eating the budget is the usual cause — 32 lost briefs in the week
    after the 2026-08-28 model switch); a second empty answer is the failure
    and nothing is stored."""
    enable_llm(db_session)
    add_article(db_session)
    stub_llm["chat_answers"] = [
        "<think>pure scratchpad, no brief</think>  \n",
        "",
    ]

    with pytest.raises(llm_providers.ProviderError, match="empty brief"):
        news.deep_dive(db_session, "AAPL")

    assert news.list_briefs(db_session, "AAPL") == []
    assert [k["think"] for k in stub_llm["chat_kwargs"]] == ["medium", "low"]


def test_deep_dive_empty_answer_retries_at_low_think(
    db_session, stub_market, stub_llm
):
    enable_llm(db_session)
    add_article(db_session)
    stub_llm["chat_answers"] = ["<think>budget gone</think>", "## Setup\nRecovered."]

    brief = news.deep_dive(db_session, "AAPL")

    assert brief.content == "## Setup\nRecovered."
    kwargs = stub_llm["chat_kwargs"]
    assert [k["think"] for k in kwargs] == ["medium", "low"]
    assert all(k["max_tokens"] == news.DEEP_DIVE_MAX_TOKENS for k in kwargs)
    assert all(k["timeout"] == news.DEEP_DIVE_TIMEOUT_SECONDS for k in kwargs)


def test_deep_dive_timeout_retries_then_raises(db_session, stub_market, stub_llm):
    """A read timeout gets the same single degraded retry; a quota error does
    not — the sweep's 429 pause logic must still see it on the first try."""
    enable_llm(db_session)
    add_article(db_session)
    stub_llm["chat_answers"] = [
        llm_providers.TransportError("Claude Code took longer than 600s"),
        llm_providers.TransportError("Claude Code took longer than 600s"),
    ]
    with pytest.raises(llm_providers.TransportError):
        news.deep_dive(db_session, "AAPL")
    assert len(stub_llm["chat_calls"]) == 2

    stub_llm["chat_answers"] = [llm_providers.RateLimitError("429"), "never"]
    with pytest.raises(llm_providers.RateLimitError):
        news.deep_dive(db_session, "AAPL")
    assert len(stub_llm["chat_calls"]) == 3


def test_deep_dive_without_articles_is_422(db_session, stub_market, stub_llm):
    enable_llm(db_session)
    with pytest.raises(HTTPException) as exc:
        deep_dive_news("AAPL", db_session)
    assert exc.value.status_code == 422
    assert "No stored articles" in exc.value.detail


def test_deep_dive_gating_and_router_503(db_session, stub_market, stub_llm):
    add_article(db_session)  # articles exist, but the integration is off
    with pytest.raises(llm_providers.ProviderError, match="disabled"):
        news.deep_dive(db_session, "AAPL")
    with pytest.raises(HTTPException) as exc:
        deep_dive_news("AAPL", db_session)
    assert exc.value.status_code == 503


def teststrip_think_keeps_surrounding_prose():
    assert (
        news.strip_think("<think>hmm\nmore</think>The brief.") == "The brief."
    )
    assert news.strip_think("No tags at all.") == "No tags at all."


# ---------- Models + reasoning level ----------


def test_settings_models_validated_against_the_claude_models(db_session):
    # A Claude model round-trips with any of the effort levels.
    out = update_settings(
        SettingsUpdate(news_model="claude-sonnet-5-6", news_think="max"), db_session
    )
    assert (out.news_model, out.news_think) == ("claude-sonnet-5-6", "max")
    # Advisor is independent and untouched — still its default.
    assert out.advisor_model == "claude-sonnet-5-6" and out.advisor_think == "high"
    assert list(out.supported_models) == llm_catalog.available_models()

    # Anything else is rejected — an Ollama-era name included.
    with pytest.raises(HTTPException) as exc:
        update_settings(SettingsUpdate(advisor_model="kimi-k2.6"), db_session)
    assert exc.value.status_code == 422
    assert "Claude models" in exc.value.detail

    # An invalid reasoning level is rejected; blank resets to the default.
    with pytest.raises(HTTPException) as exc:
        update_settings(SettingsUpdate(news_think="off"), db_session)
    assert exc.value.status_code == 422
    assert update_settings(SettingsUpdate(news_think=""), db_session).news_think == "medium"


def test_analyze_and_deep_dive_send_configured_think(db_session, stub_market, stub_llm):
    enable_llm(db_session)
    update_settings(SettingsUpdate(news_think="max"), db_session)
    add_article(db_session)
    stub_llm["chat_answers"] = [
        '{"sentiment": "neutral", "score": 0, "rationale": "r"}',
        "A brief.",
    ]

    news.analyze(db_session, "AAPL")
    news.deep_dive(db_session, "AAPL")

    assert [k["think"] for k in stub_llm["chat_kwargs"]] == ["max", "max"]


def test_stale_stored_values_fall_back_to_the_default(db_session, stub_market, stub_llm):
    enable_llm(db_session)
    add_article(db_session)

    # A stale stored level ("off" was an Ollama-era level) falls back to the
    # News default instead of breaking the call.
    db_session.merge(Setting(key="news_think", value="off"))
    db_session.commit()
    stub_llm["chat_answers"] = ["A brief."]
    news.deep_dive(db_session, "AAPL")
    assert stub_llm["chat_kwargs"][0]["think"] == "medium"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("not json at all", None),
        ('["a", "list"]', None),
        ('{"sentiment": "sideways", "score": 0}', None),  # unknown label
        ('{"sentiment": "bearish"}', {"sentiment": "bearish", "score": None, "rationale": ""}),
        (
            'Sure! ```json\n{"sentiment": "negative", "score": -2, "rationale": "bad"}\n``` Hope that helps.',
            {"sentiment": "bearish", "score": -1.0, "rationale": "bad"},
        ),
    ],
)
def test_parse_sentiment_edge_cases(text, expected):
    assert news._parse_sentiment(text) == expected


def test_settings_legacy_base_currency_put_still_works(db_session):
    update_settings(SettingsUpdate(news_web_enabled=True, llm_enabled=True), db_session)
    # The sidebar dropdown sends only base_currency — must not touch the rest.
    out = update_settings(SettingsUpdate(base_currency="eur"), db_session)
    assert out.base_currency == "EUR"
    assert out.news_web_enabled is True and out.llm_enabled is True

    with pytest.raises(HTTPException):
        update_settings(SettingsUpdate(base_currency="XXX"), db_session)


def test_label_only_ratings_still_move_the_rollup_label(db_session):
    """A rating the model returned without a numeric score is a verdict all
    the same; two label-only bullish ratings must not read "neutral"."""
    add_article(db_session, url="https://x.com/a", sentiment="bullish", sentiment_score=None)
    add_article(db_session, url="https://x.com/b", sentiment="bullish", sentiment_score=None)
    rollup = news.sentiment_summary(news.list_articles(db_session, "AAPL"))
    assert rollup["analyzed"] == 2
    assert rollup["label"] == "bullish"


def test_prune_keeps_recent_briefs_articles_and_snapshots(db_session):
    from app.models import NewsBrief, NewsFetchFailure, SentimentSnapshot

    now = datetime.now(timezone.utc)
    db_session.add(NewsFetchFailure(url="https://x.com/refused-old", error="e",
                                    failed_at=now - timedelta(days=news.FETCH_FAILURE_KEEP_DAYS + 1)))
    db_session.add(NewsFetchFailure(url="https://x.com/refused-new", error="e", failed_at=now))
    for i in range(news.BRIEFS_KEEP_PER_TICKER + 5):
        db_session.add(NewsBrief(ticker="AAPL", created_at=now - timedelta(days=i),
                                 model="m", article_count=1, content=f"brief {i}"))
    db_session.add(NewsBrief(ticker="MSFT", created_at=now, model="m", article_count=1, content="keep"))
    old = now - timedelta(days=news.ARTICLE_KEEP_DAYS + 1)
    add_article(db_session, url="https://x.com/fresh")
    stale = add_article(db_session, url="https://x.com/stale")
    stale.fetched_at = old
    transcript = add_article(db_session, url="av-transcript://AAPL/2025Q1")
    transcript.fetched_at = old
    db_session.add(SentimentSnapshot(ticker="AAPL", date=(now - timedelta(days=news.SNAPSHOT_KEEP_DAYS + 1)).date(),
                                     label="bullish", avg_score=0.3, analyzed=3))
    db_session.add(SentimentSnapshot(ticker="AAPL", date=now.date(), label="bullish", avg_score=0.3, analyzed=3))
    db_session.commit()

    removed = news.prune(db_session)
    assert removed == {"briefs": 5, "articles": 1, "snapshots": 1, "fetch_failures": 1}
    assert [f.url for f in db_session.query(NewsFetchFailure)] == ["https://x.com/refused-new"]
    assert db_session.query(NewsBrief).filter_by(ticker="AAPL").count() == news.BRIEFS_KEEP_PER_TICKER
    assert db_session.query(NewsBrief).filter_by(ticker="MSFT").count() == 1
    urls = {a.url for a in db_session.query(NewsArticle).all()}
    assert urls == {"https://x.com/fresh", "av-transcript://AAPL/2025Q1"}
    assert db_session.query(SentimentSnapshot).count() == 1


def test_fetch_failures_are_recorded_at_commit_time_not_mid_loop(
    db_session, stub_market, stub_llm, monkeypatch
):
    """The failure upsert must be the LAST thing before the commit. Written
    mid-loop it opened the write transaction and held SQLite's lock across
    the remaining page fetches, and a sibling 3x worker's commit died
    "database is locked" (prod, 2026-09-05 22:13)."""
    from sqlalchemy import event

    from app.models import NewsFetchFailure

    timeline: list = []
    engine = db_session.get_bind()

    def on_execute(conn, cursor, statement, parameters, context, executemany):
        if "news_fetch_failures" in statement and statement.lstrip().upper().startswith("INSERT"):
            timeline.append("record")

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        stub_llm["results"] = [
            result("https://x.com/refused", content="snippet"),
            result("https://x.com/ok"),
        ]
        stub_llm["pages"] = {"https://x.com/ok": {"title": "t", "content": "Body"}}
        stub_llm["fetch_fail"] = {"https://x.com/refused"}
        stubbed_fetch = llm_providers.web_fetch

        def spy(db, url):
            timeline.append(("fetch", url))
            return stubbed_fetch(db, url)

        monkeypatch.setattr(llm_providers, "web_fetch", spy)
        counts = news.aggregate(db_session, "AAPL")
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)

    assert counts["added"] == 2 and counts["fetch_failed"] == 1
    assert timeline == [("fetch", "https://x.com/refused"), ("fetch", "https://x.com/ok"), "record"]
    assert db_session.get(NewsFetchFailure, "https://x.com/refused") is not None
