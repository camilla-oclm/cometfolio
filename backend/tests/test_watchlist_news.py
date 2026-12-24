from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.models import (
    NewsArticle,
    NewsBrief,
    SentimentSnapshot,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.news import latest_brief
from app.routers.watchlist import quotes, update_item
from app.schemas import WatchlistUpdate
from app.services import advisor, news

_url_seq = iter(range(10_000))


def add_article(db, ticker="NVDA", sentiment=None, score=None, days_ago=0, title="t"):
    art = NewsArticle(
        ticker=ticker,
        url=f"https://x.test/{ticker}/{next(_url_seq)}",
        title=title,
        published_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        sentiment=sentiment,
        sentiment_score=score,
        analyzed_at=datetime.now(timezone.utc) if sentiment else None,
    )
    db.add(art)
    db.commit()
    return art


def test_record_snapshot_upserts_one_row_per_day(db_session):
    news.record_snapshot(db_session, "NVDA")  # nothing rated yet
    assert db_session.query(SentimentSnapshot).count() == 0

    add_article(db_session, sentiment="bullish", score=0.8)
    news.record_snapshot(db_session, "NVDA")
    add_article(db_session, sentiment="bearish", score=-0.9)
    add_article(db_session, sentiment="bearish", score=-0.7)
    news.record_snapshot(db_session, "NVDA")  # same day: update in place

    snaps = db_session.query(SentimentSnapshot).all()
    assert len(snaps) == 1
    assert snaps[0].label == "bearish"
    assert snaps[0].analyzed == 3


def test_watchlist_quotes_carry_news_material(db_session, stub_market, stub_signals):
    db_session.add(WatchlistItem(ticker="NVDA", target_price=100))
    db_session.commit()
    stub_market["quotes"]["NVDA"] = {"price": 90.0, "prev_close": 88.0}
    add_article(db_session, sentiment="bullish", score=0.8, days_ago=1, title="a")
    add_article(db_session, sentiment="neutral", score=0.0, days_ago=20, title="b")
    db_session.add(
        NewsBrief(ticker="NVDA", model="m", article_count=2, content="brief text")
    )
    # Yesterday bearish, today bullish -> a flip.
    db_session.add(
        SentimentSnapshot(
            ticker="NVDA", date=date.today() - timedelta(days=1),
            label="bearish", avg_score=-0.5, analyzed=1,
        )
    )
    db_session.commit()
    news.record_snapshot(db_session, "NVDA")

    (row,) = quotes(db_session)
    # Quote-derived fields (guards the shared quote_state/pct_to_level path).
    assert row["currency"] == "USD"
    assert row["price"] == 90.0
    assert row["day_change_pct"] == pytest.approx(90 / 88 * 100 - 100, abs=1e-3)
    assert row["to_target_pct"] == pytest.approx(100 / 90 * 100 - 100, abs=1e-3)
    assert row["sentiment_label"] == "bullish"
    assert row["sentiment_analyzed"] == 2
    assert row["articles_7d"] == 1
    assert row["latest_news_at"] is not None
    assert row["prev_sentiment_label"] == "bearish"
    assert row["sentiment_flipped"] is True
    assert row["latest_brief_at"] is not None
    assert row["rsi14"] == 55.0  # technicals still present


def test_watchlist_quotes_default_without_news(db_session, stub_market, stub_signals):
    db_session.add(WatchlistItem(ticker="ISSC"))
    db_session.commit()

    (row,) = quotes(db_session)
    assert row["alert_id"] is None  # no bell without an armed target alert
    assert row["sentiment_label"] is None
    assert row["sentiment_analyzed"] == 0
    assert row["articles_7d"] == 0
    assert row["latest_news_at"] is None
    assert row["sentiment_flipped"] is False
    assert row["latest_brief_at"] is None


def test_no_flip_when_labels_agree(db_session, stub_market, stub_signals):
    db_session.add(WatchlistItem(ticker="NVDA"))
    db_session.commit()
    add_article(db_session, sentiment="bullish", score=0.8)
    db_session.add(
        SentimentSnapshot(
            ticker="NVDA", date=date.today() - timedelta(days=1),
            label="bullish", avg_score=0.6, analyzed=1,
        )
    )
    db_session.commit()
    news.record_snapshot(db_session, "NVDA")

    (row,) = quotes(db_session)
    assert row["prev_sentiment_label"] == "bullish"
    assert row["sentiment_flipped"] is False


def test_latest_brief_endpoint(db_session):
    with pytest.raises(HTTPException) as exc:
        latest_brief("NVDA", db_session)
    assert exc.value.status_code == 404

    db_session.add(NewsBrief(ticker="NVDA", model="m", article_count=1, content="old"))
    db_session.commit()
    db_session.add(NewsBrief(ticker="NVDA", model="m", article_count=2, content="new"))
    db_session.commit()

    out = latest_brief("nvda", db_session)  # case-insensitive
    assert out.content == "new"


def test_moves_digest_packs_watchlist_research(db_session, stub_market, stub_signals):
    db_session.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 10),
                        quantity=10, price=100, fees=1),
            WatchlistItem(ticker="NVDA", target_price=100, notes="wait for a dip"),
        ]
    )
    db_session.commit()
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 119.0}
    stub_market["quotes"]["NVDA"] = {"price": 90.0, "prev_close": 88.0}
    add_article(db_session, sentiment="bullish", score=0.8, title="upgrade")
    db_session.add(
        NewsBrief(ticker="NVDA", model="m", article_count=1, content="the brief body")
    )
    db_session.add(
        SentimentSnapshot(
            ticker="NVDA", date=date.today() - timedelta(days=1),
            label="bearish", avg_score=-0.5, analyzed=1,
        )
    )
    db_session.commit()
    news.record_snapshot(db_session, "NVDA")

    digest = advisor.build_digest(db_session, kind="moves")
    assert "WATCHLIST RESEARCH" in digest
    # The moves digest renders the watchlist ONCE — the research pack is a
    # strict superset of the shared WATCHLIST block, which is skipped here
    # (audit #8: no duplicate facts, no second quote fetch)…
    assert "WATCHLIST (researched but not held)" not in digest
    assert digest.count("(11.1% to target)") == 1
    # …while the shared block (other kinds) must agree on the target
    # distance (price 90, target 100 -> +11.1%, same sign).
    review_digest = advisor.build_digest(db_session, kind="review")
    assert review_digest.count("(11.1% to target)") == 1
    assert "FLIPPED from bearish" in digest
    assert "the brief body" in digest
    assert "upgrade [bullish]" in digest
    assert "RSI(14) 55.0" in digest
    assert "wait for a dip" in digest
    # The research pack only appears for the moves lens.
    assert "WATCHLIST RESEARCH" not in advisor.build_digest(db_session, kind="review")


def test_news_material_batch_shape(db_session):
    add_article(db_session, sentiment="bullish", score=0.8, days_ago=1)
    add_article(db_session, sentiment="bullish", score=0.5, days_ago=20)
    db_session.add(NewsBrief(ticker="NVDA", model="m", article_count=2, content="b"))
    db_session.add(
        SentimentSnapshot(
            ticker="NVDA", date=date.today() - timedelta(days=1),
            label="bearish", avg_score=-0.5, analyzed=1,
        )
    )
    db_session.commit()
    news.record_snapshot(db_session, "NVDA")

    out = news.material(db_session, ["NVDA", "GHOST"])
    m = out["NVDA"]
    assert m["rollup"]["label"] == "bullish"
    assert m["rollup"]["analyzed"] == 2
    assert m["articles_7d"] == 1
    assert m["latest_news_at"] is not None
    assert m["prev_label"] == "bearish"
    assert m["prev_date"] == date.today() - timedelta(days=1)
    assert m["flipped"] is True
    assert m["latest_brief_at"] is not None
    # Tickers with nothing stored get inert defaults, never KeyErrors.
    ghost = out["GHOST"]
    assert ghost["rollup"] is None and ghost["flipped"] is False
    assert ghost["articles_7d"] == 0 and ghost["latest_brief_at"] is None


def test_watchlist_and_scout_agree_on_flip_and_brief(
    db_session, stub_market, stub_signals
):
    """Drift guard: the watchlist row and the scout digest must tell the same
    flip/brief story — both sides now come from news.material."""
    db_session.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 10),
                        quantity=10, price=100, fees=1),
            WatchlistItem(ticker="NVDA", target_price=100),
        ]
    )
    db_session.commit()
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 119.0}
    stub_market["quotes"]["NVDA"] = {"price": 90.0, "prev_close": 88.0}
    add_article(db_session, sentiment="bullish", score=0.8)
    db_session.add(
        NewsBrief(ticker="NVDA", model="m", article_count=1, content="brief body")
    )
    db_session.add(
        SentimentSnapshot(
            ticker="NVDA", date=date.today() - timedelta(days=1),
            label="bearish", avg_score=-0.5, analyzed=1,
        )
    )
    db_session.commit()
    news.record_snapshot(db_session, "NVDA")

    (row,) = quotes(db_session)
    digest = advisor.build_digest(db_session, kind="moves")
    assert row["sentiment_flipped"] is True
    assert f"FLIPPED from {row['prev_sentiment_label']}" in digest
    assert (row["latest_brief_at"] is not None) == (
        "Latest deep-dive brief for NVDA" in digest
    )


def test_update_item_edits_and_clears_target(db_session):
    item = WatchlistItem(ticker="NVDA", target_price=100, notes="old")
    db_session.add(item)
    db_session.commit()

    out = update_item(item.id, WatchlistUpdate(target_price=120), db_session)
    assert out.target_price == 120
    assert out.notes == "old"  # omitted -> unchanged

    out = update_item(item.id, WatchlistUpdate(notes="new"), db_session)
    assert out.target_price == 120  # omitted -> unchanged
    assert out.notes == "new"

    # An explicit null clears the target (distinguished from omission).
    out = update_item(item.id, WatchlistUpdate(target_price=None), db_session)
    assert out.target_price is None
    assert out.notes == "new"


def test_moves_is_a_known_kind():
    assert "moves" in advisor.KINDS
    assert "capital-allocation" in advisor.KINDS["moves"]
    # Every lens must know the broker does fractional shares, or sizing
    # advice degenerates into "one share costs too much".
    for system in advisor.KINDS.values():
        assert "fractional shares" in system
