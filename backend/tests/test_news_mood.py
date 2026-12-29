"""Mood gauge: breadth/weighted mood/flips/history, the MARKET pseudo-ticker
branches in the news pipeline, and the sweep wiring."""
from datetime import date, datetime, timedelta, timezone

import pytest

from app.models import SentimentSnapshot, Transaction, TxType, WatchlistItem
from app.services import llm_providers, news, news_sweep


def article(db, ticker, url, sentiment=None, score=None):
    from app.models import NewsArticle

    db.add(
        NewsArticle(
            ticker=ticker,
            url=url,
            title=f"{ticker} headline",
            content="body",
            fetched_at=datetime.now(timezone.utc),
            sentiment=sentiment,
            sentiment_score=score,
            analyzed_at=datetime.now(timezone.utc) if sentiment else None,
        )
    )


def snap(db, ticker, d, label, score=0.0):
    db.add(SentimentSnapshot(ticker=ticker, date=d, label=label, avg_score=score, analyzed=1))


def buy(db, ticker, qty, price, d=None):
    db.add(
        Transaction(
            ticker=ticker,
            type=TxType.BUY,
            date=d or date(2026, 1, 5),
            quantity=qty,
            price=price,
            fees=0.0,
        )
    )


def test_build_mood_breadth_weighting_and_market(db_session, stub_market):
    db = db_session
    # Two holdings (one heavy bullish, one light bearish), one unrated
    # watchlist ticker, plus MARKET — which must not count in the breadth.
    buy(db, "AAA", 10, 10.0)   # value 100 at price 10
    buy(db, "BBB", 1, 10.0)    # value 10
    db.add(WatchlistItem(ticker="WWW"))
    db.commit()
    stub_market["quotes"] = {
        "AAA": {"price": 10.0, "prev_close": 10.0},
        "BBB": {"price": 10.0, "prev_close": 10.0},
    }
    article(db, "AAA", "u1", "bullish", 0.8)
    article(db, "BBB", "u2", "bearish", -0.4)
    article(db, "WWW", "u3")  # stored but unrated
    article(db, news.MARKET_TICKER, "u4", "neutral", 0.05)
    db.commit()

    mood = news.build_mood(db)
    assert mood["tickers"] == 3  # AAA, BBB, WWW — never MARKET
    assert (mood["bullish"], mood["bearish"], mood["neutral"]) == (1, 1, 0)
    assert mood["unrated"] == 1
    # Unweighted mean of 0.8 and -0.4; weighted tilts to the big position.
    assert mood["avg_score"] == pytest.approx(0.2, abs=0.001)
    assert mood["weighted_score"] == pytest.approx((100 * 0.8 + 10 * -0.4) / 110, abs=0.001)
    assert mood["market"]["label"] == "neutral"
    assert mood["market"]["analyzed"] == 1
    # The picker's names: holdings first, then the watchlist, never MARKET.
    assert [(n["ticker"], n["held"], n["label"]) for n in mood["names"]] == [
        ("AAA", True, "bullish"), ("BBB", True, "bearish"), ("WWW", False, None),
    ]


def test_snapshot_flips_feed(db_session):
    db = db_session
    today = date.today()
    snap(db, "AAA", today - timedelta(days=3), "bullish", 0.5)
    snap(db, "AAA", today - timedelta(days=2), "bullish", 0.5)
    snap(db, "AAA", today - timedelta(days=1), "neutral", 0.0)   # decisive flip
    snap(db, "BBB", today - timedelta(days=2), "bearish", -0.4)
    snap(db, "BBB", today - timedelta(days=1), "bearish", -0.4)  # no flip
    # A flip older than the window must not appear.
    snap(db, "CCC", today - timedelta(days=40), "bullish", 0.5)
    snap(db, "CCC", today - timedelta(days=30), "bearish", -0.4)
    db.commit()

    flips = news.snapshot_flips(db, ["AAA", "BBB", "CCC"], days=14)
    assert len(flips) == 1
    f = flips[0]
    assert (f["ticker"], f["from_label"], f["to_label"]) == ("AAA", "bullish", "neutral")
    assert f["date"] == today - timedelta(days=1)


def test_snapshot_flips_hysteresis_suppresses_boundary_chatter(db_session):
    """A name hugging the +0.15 band edge oscillated
    neutral<->bullish three times in four days on ±0.03 wobbles — label
    changes without a decisive (MIN_FLIP_DELTA) score move are not flips,
    and the anchor stays where the old label was established so the wobble
    can't ratchet. A slow genuine drift still registers once it strays far
    enough from that anchor."""
    db = db_session
    today = date.today()
    # Chatter around the band edge: no flips at all.
    snap(db, "ALV", today - timedelta(days=4), "bullish", 0.17)
    snap(db, "ALV", today - timedelta(days=3), "neutral", 0.14)
    snap(db, "ALV", today - timedelta(days=2), "bullish", 0.16)
    snap(db, "ALV", today - timedelta(days=1), "neutral", 0.13)
    # Slow drift: pairwise deltas are small, but vs the neutral anchor
    # (established at 0.02) the last reading is decisive -> exactly one flip.
    snap(db, "DRF", today - timedelta(days=3), "neutral", 0.02)
    snap(db, "DRF", today - timedelta(days=2), "neutral", 0.08)
    snap(db, "DRF", today - timedelta(days=1), "bullish", 0.16)
    db.commit()

    flips = news.snapshot_flips(db, ["ALV", "DRF"], days=14)
    assert [f["ticker"] for f in flips] == ["DRF"]
    assert (flips[0]["from_label"], flips[0]["to_label"]) == ("neutral", "bullish")

    # material() applies the same rule: ALV's live rollup differing by a
    # hair from the anchored label is NOT flagged as flipped.
    m = news.material(db, ["ALV"])["ALV"]
    assert m["flipped"] is False
    assert m["prev_label"] == "bullish"  # the anchored stance, not the wobble


def test_mood_history_separates_market(db_session):
    db = db_session
    today = date.today()
    snap(db, "AAA", today - timedelta(days=1), "bullish", 0.6)
    snap(db, "BBB", today - timedelta(days=1), "bearish", -0.2)
    snap(db, news.MARKET_TICKER, today - timedelta(days=1), "neutral", 0.1)
    db.commit()

    hist = news.mood_history(db, ["AAA", "BBB"])
    assert len(hist) == 1
    day = hist[0]
    assert (day["bullish"], day["bearish"]) == (1, 1)
    assert day["avg_score"] == pytest.approx(0.2, abs=0.001)
    assert day["market_score"] == pytest.approx(0.1, abs=0.001)


def test_market_aggregate_uses_macro_queries(db_session, monkeypatch):
    queries = []

    def fake_search(db, query, max_results, name=None):
        queries.append(query)
        return [{"url": f"https://x/{len(queries)}", "title": "t", "content": "c"}]

    monkeypatch.setattr(llm_providers, "web_search", fake_search)
    monkeypatch.setattr(llm_providers, "web_fetch", lambda db, url: {"content": "body", "title": "t"})

    res = news.aggregate(db_session, news.MARKET_TICKER)
    assert queries == news.MARKET_QUERIES
    assert res["added"] == len(news.MARKET_QUERIES)


def test_market_analyze_uses_market_prompt(db_session, monkeypatch):
    db = db_session
    article(db, news.MARKET_TICKER, "u1")
    db.commit()
    seen = {}

    def fake_chat(db, model, system, prompt, **kwargs):
        seen["system"] = system
        seen["prompt"] = prompt
        return '{"sentiment": "bearish", "score": -0.5, "rationale": "r"}'

    monkeypatch.setattr(llm_providers, "require_llm", lambda db: None)
    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    monkeypatch.setattr(news, "llm_config", lambda db: ("m", False))

    res = news.analyze(db, news.MARKET_TICKER)
    assert res["analyzed"] == 1
    assert seen["system"] == news.MARKET_SENTIMENT_SYSTEM
    assert "overall equity market" in seen["prompt"]
    # The analyze pass snapshots the rollup — MARKET gets a trail too.
    assert db.query(SentimentSnapshot).filter_by(ticker=news.MARKET_TICKER).count() == 1


def test_sweep_includes_market_last(db_session):
    db = db_session
    buy(db, "AAA", 1, 10.0)
    db.add(WatchlistItem(ticker="WWW"))
    db.commit()
    assert news_sweep._sweep_tickers(db) == ["AAA", "WWW", news.MARKET_TICKER]


def test_mood_route_precedes_ticker_route():
    """/api/news/mood must be registered before /{ticker}, or "MOOD" gets
    treated as a ticker symbol."""
    from app.routers.news import router

    paths = [r.path for r in router.routes]
    assert paths.index("/api/news/mood") < paths.index("/api/news/{ticker}")


# ---------- the week's mood: articles counted, not averaged (2026-12-29) ----------


def dated(db, ticker, sentiment, days_ago, n=1):
    from app.models import NewsArticle

    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    for _ in range(n):
        dated.count += 1
        db.add(
            NewsArticle(
                ticker=ticker, url=f"https://example.com/{dated.count}", title="headline", content="body",
                published_at=when, fetched_at=datetime.now(timezone.utc), sentiment=sentiment,
            )
        )


dated.count = 0


@pytest.mark.parametrize(
    "good, neutral, bad, net, tone",
    [
        (7, 0, 3, 40, "good"),
        (10, 7, 3, 35, "fairly good"),
        (55, 0, 45, 10, "fairly good"),
        (54, 1, 45, 9, "mixed"),
        (45, 1, 54, -9, "mixed"),
        (45, 0, 55, -10, "fairly bad"),
        (61, 0, 139, -39, "fairly bad"),
        (3, 0, 7, -40, "bad"),
        (0, 0, 5, -100, "bad"),
    ],
)
def test_mood_tally_words(good, neutral, bad, net, tone):
    got = news.mood_tally(good, neutral, bad)
    assert (got["net"], got["tone"], got["articles"]) == (net, tone, good + neutral + bad)


def test_mood_tally_says_nothing_about_a_handful():
    assert news.mood_tally(2, 1, 1) is None
    assert news.mood_tally(0, 0, 0) is None


def test_the_weeks_mood_counts_the_bad_news_an_average_hides(db_session, stub_market):
    """Two names, each with more mildly good articles than bad ones: averaged,
    neither is bearish; counted, the bad articles show."""
    db = db_session
    db.add_all([WatchlistItem(ticker="AAA"), WatchlistItem(ticker="BBB")])
    for t in ("AAA", "BBB"):
        dated(db, t, "bullish", 1, 5)
        dated(db, t, "bearish", 2, 3)
    dated(db, news.MARKET_TICKER, "bearish", 1, 6)
    dated(db, "ZZZ", "bearish", 1, 50)  # nobody holds or watches it
    db.commit()

    mood = news.build_mood(db)
    assert mood["bearish"] == 0
    yours, market = mood["yours_week"], mood["market_week"]
    assert (yours["good"], yours["neutral"], yours["bad"]) == (10, 0, 6)
    assert (yours["net"], yours["tone"]) == (25, "fairly good")
    assert (market["articles"], market["tone"]) == (6, "bad")


def test_the_week_is_seven_days_and_the_trend_ends_on_it(db_session, stub_market):
    db = db_session
    db.add(WatchlistItem(ticker="AAA"))
    dated(db, "AAA", "bullish", 6, 5)   # the week's first day
    dated(db, "AAA", "bearish", 7, 20)  # the day before it
    dated(db, "AAA", "bearish", 200, 5)  # outside the chart
    db.commit()

    mood = news.build_mood(db)
    assert (mood["yours_week"]["good"], mood["yours_week"]["bad"]) == (5, 0)
    trend = mood["trend"]
    today = datetime.now(timezone.utc).date()
    assert (trend[-1]["date"], trend[-1]["yours"], trend[-1]["market"]) == (today, 100, None)
    assert trend[0]["date"] == today - timedelta(days=7)
    assert trend[0]["yours"] == -100
    assert trend[1]["yours"] == -60  # the 20 bad ones with the 5 good


def test_no_news_at_all_leaves_the_mood_empty(db_session, stub_market):
    mood = news.build_mood(db_session)
    assert mood["yours_week"] is None and mood["market_week"] is None
    assert [(p["yours"], p["market"]) for p in mood["trend"]] == [(None, None)]
