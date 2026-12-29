"""On-demand news aggregation and sentiment: search the web for a ticker's
recent news on the free news feeds, fetch each article, store it locally,
and (separately, also on demand) rate stored articles with a Claude model.

Both actions are button-driven only — never part of the 15-min background
loop — because the free cloud tier has small quotas. Articles are deduped
by (ticker, url), so a refresh only fetches what isn't already stored, and
a failed fetch falls back to the search-result snippet rather than losing
the article.
"""
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models import (
    NewsArticle,
    NewsBrief,
    NewsFetchFailure,
    SentimentSnapshot,
    Transaction,
    WatchlistItem,
)
from app.services import llm_catalog, llm_providers, market_data

log = logging.getLogger(__name__)

MAX_RESULTS = 5
MAX_CONTENT_CHARS = 20_000

# Negative cache for page fetches. A URL the provider could not read is not
# fetched again for this long — the ~10% of hostile domains (seekingalpha,
# gurufocus, cnbc et al) fail the same way every sweep, and each retry is a
# provider call that cannot succeed. Provider-wide conditions (a 429 quota
# pause, a network blip) say nothing about the URL and are never cached.
FETCH_FAILURE_TTL_DAYS = 7
_TRANSIENT_FETCH_ERRORS = (llm_providers.TransportError, llm_providers.RateLimitError)

# Reserved pseudo-ticker for market/macro news. It rides the whole pipeline
# (search -> sentiment -> rollup -> snapshots, so the market mood gets a
# trail and flip detection like any ticker) but is never a position — keep
# it out of portfolio logic. Six letters, so it can't collide with a real
# US symbol.
MARKET_TICKER = "MARKET"
MARKET_QUERIES = [
    "stock market today S&P 500 news",
    "Federal Reserve interest rates inflation outlook",
    "global equity markets outlook this week",
]

# Sentiment analysis: one chat call per article, bounded per run. The full
# stored content (already capped at MAX_CONTENT_CHARS) goes to the model,
# with generous output room — the budget includes the thinking trace, and at
# the higher reasoning levels that alone can run past the old 2k cap.
MAX_ANALYZE_PER_RUN = 10
ANALYZE_MAX_TOKENS = 6_000
# An article whose rating came back unusable this many times (each time at
# the configured reasoning level AND at the cheap one) is left alone for the
# rest of this process: the Fed's projection tables of 2026-09-16 spent the
# whole budget reasoning, twice per sweep, on every sweep. It stays
# unanalyzed — a restart, or a change of model, gives it another try.
MAX_ANALYZE_FAILURES = 2
_analyze_failures: dict[int, int] = {}

SENTIMENT_SYSTEM = (
    "You rate news sentiment for a long-term stock investor. Respond with a "
    "single raw JSON object, no code fences and no other text, with exactly "
    'these keys: "sentiment" (one of "bullish", "bearish", "neutral"), '
    '"score" (number from -1 = very bearish to 1 = very bullish), '
    '"rationale" (one short sentence).'
)

MARKET_SENTIMENT_SYSTEM = (
    "You rate what a news piece implies for the overall equity market, for a "
    "long-term investor. Respond with a single raw JSON object, no code "
    'fences and no other text, with exactly these keys: "sentiment" (one of '
    '"bullish", "bearish", "neutral" — the market direction the piece '
    'supports), "score" (number from -1 = very bearish to 1 = very bullish), '
    '"rationale" (one short sentence).'
)

# Passed as the structured-output schema (--json-schema); _parse_sentiment
# stays defensive regardless.
SENTIMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "sentiment": {"type": "string", "enum": ["bullish", "bearish", "neutral"]},
        "score": {"type": "number"},
        "rationale": {"type": "string"},
    },
    "required": ["sentiment", "score", "rationale"],
}

# Models often answer "positive"/"negative" despite the enum in the prompt.
_SENTIMENT_ALIASES = {
    "bullish": "bullish",
    "bearish": "bearish",
    "neutral": "neutral",
    "positive": "bullish",
    "negative": "bearish",
    "mixed": "neutral",
}


def _company_name(ticker: str) -> str:
    info = market_data.get_info(ticker)
    return info.get("shortName") or info.get("longName") or ""


def llm_config(db: Session) -> tuple[str, str]:
    """The (model, think) pair for the News LLM calls (sentiment, deep dive,
    sweep). Reads the News-scoped settings, falling back to the News default
    so the buttons keep working on blank/stale values."""
    return llm_catalog.model_config(db, "news")


def list_articles(db: Session, ticker: str, limit: int | None = None) -> list[NewsArticle]:
    """Stored articles for a ticker, newest first (unknown dates last);
    the newest `limit` when given."""
    query = (
        select(NewsArticle)
        .where(NewsArticle.ticker == ticker)
        .order_by(NewsArticle.published_at.desc().nulls_last(), NewsArticle.id.desc())
    )
    if limit is not None:
        query = query.limit(limit)
    return list(db.scalars(query).all())


def article_heads(db: Session, ticker: str) -> list[Any]:
    """Every stored article of a ticker WITHOUT its text — the columns the
    counts and sentiment_summary read (rows with attribute access). The
    page text is most of a ticker's bytes; a list view has no use for it."""
    return list(
        db.execute(
            select(
                NewsArticle.id,
                NewsArticle.sentiment,
                NewsArticle.sentiment_score,
                NewsArticle.published_at,
                NewsArticle.fetched_at,
                NewsArticle.analyzed_at,
            ).where(NewsArticle.ticker == ticker)
        ).all()
    )


def _recent_fetch_failures(db: Session, now: datetime) -> set[str]:
    """URLs that failed within FETCH_FAILURE_TTL_DAYS — not worth another call."""
    cutoff = now.replace(tzinfo=None) - timedelta(days=FETCH_FAILURE_TTL_DAYS)
    return set(
        db.scalars(
            select(NewsFetchFailure.url).where(NewsFetchFailure.failed_at >= cutoff)
        ).all()
    )


def _record_fetch_failure(db: Session, url: str, error: str, now: datetime) -> None:
    """Upsert the URL's failure so the next sweep skips it; a repeat failure
    after the TTL restarts the clock. Call it right before the commit, never
    mid-loop: the upsert is the transaction's first write, so it takes
    SQLite's write lock and holds it until the commit — across every page
    fetch still to come for that ticker (tens of seconds each). At 3x a
    sibling worker's commit then waits busy_timeout and dies "database is
    locked", which crashed the first sweep after the cache shipped
    (2026-09-05)."""
    values = {"failed_at": now, "error": error[:300]}
    stmt = (
        sqlite_insert(NewsFetchFailure)
        .values(url=url, **values)
        .on_conflict_do_update(index_elements=["url"], set_=values)
    )
    db.execute(stmt)


def aggregate(db: Session, ticker: str) -> dict[str, int]:
    """Search for recent news and store articles not already in the DB.

    Returns {"found", "added", "failed", "fetched", "fetch_failed",
    "fetch_skipped"}. Raises ProviderError when the integration is
    off/unconfigured or the search itself fails; per-URL fetch failures
    degrade to the search snippet instead (and are reported via
    fetched/fetch_failed so a wholesale outage can be spotted). A URL that
    failed within FETCH_FAILURE_TTL_DAYS is not attempted at all: it goes
    straight to the snippet and counts as fetch_skipped, not fetched.
    """
    if ticker == MARKET_TICKER:
        queries, name = MARKET_QUERIES, ""
    else:
        name = _company_name(ticker)
        queries = [f"{ticker} {name} stock news" if name else f"{ticker} stock news"]
    results: list[dict] = []
    for query in queries:
        # The name lets the free news feeds also search Yahoo Finance, which
        # matches company names, not sentences.
        results.extend(
            llm_providers.web_search(db, query, max_results=MAX_RESULTS, name=name or None)
        )

    stored = {
        url
        for (url,) in db.execute(
            select(NewsArticle.url).where(NewsArticle.ticker == ticker)
        )
    }
    now = datetime.now(timezone.utc)
    added = failed = 0
    # Fetch attempts/failures are tracked separately from `failed` (which means
    # "no content at all, not even a snippet"). A failed fetch usually still
    # yields an article from the search snippet, so it is invisible in `added` —
    # which is exactly what makes a TOTAL web_fetch outage silent: every article
    # would quietly degrade to snippet-only content and the sweep would look
    # healthy. news_sweep aggregates these across tickers to catch that.
    # Baseline measured 2026-07-24: ~10% of fetches fail on any given day
    # (paywalled/bot-hostile domains — seekingalpha, gurufocus, cnbc et al).
    fetched = fetch_failed = fetch_skipped = 0
    recent_failures = _recent_fetch_failures(db, now)
    failures: list[tuple[str, str]] = []  # recorded with the articles, at commit time
    for r in results:
        url = r["url"]
        if url in stored:
            continue
        stored.add(url)
        content = ""
        title = r.get("title") or ""
        if url in recent_failures:
            fetch_skipped += 1
        else:
            try:
                fetched += 1
                page = llm_providers.web_fetch(db, url)
                content = (page.get("content") or "").strip()
                title = page.get("title") or title
            except llm_providers.ProviderError as exc:
                fetch_failed += 1
                if not isinstance(exc, _TRANSIENT_FETCH_ERRORS):
                    failures.append((url, str(exc)))
                log.warning("news fetch failed for %s: %s", url, exc)
        if not content:
            # Fall back to the search-result snippet; skip if even that's empty.
            content = (r.get("content") or "").strip()
        if not content:
            failed += 1
            continue
        db.add(
            NewsArticle(
                ticker=ticker,
                url=url,
                title=title.strip(),
                source=urlparse(url).hostname or "",
                # The free news feeds date their items (None when a source
                # doesn't).
                published_at=r.get("published"),
                fetched_at=now,
                content=content[:MAX_CONTENT_CHARS],
            )
        )
        added += 1
    for url, error in failures:
        _record_fetch_failure(db, url, error, now)
    db.commit()
    return {
        "found": len(results),
        "added": added,
        "failed": failed,
        "fetched": fetched,
        "fetch_failed": fetch_failed,
        "fetch_skipped": fetch_skipped,
    }


def _parse_sentiment(text: str) -> dict | None:
    """Best-effort parse of a model's sentiment answer. Strips code fences,
    accepts common label synonyms, clamps the score to [-1, 1]. Returns
    {sentiment, score, rationale} or None when unusable."""
    cleaned = re.sub(r"```[a-z]*", "", text).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    sentiment = _SENTIMENT_ALIASES.get(str(data.get("sentiment", "")).strip().lower())
    if sentiment is None:
        return None
    try:
        score = max(-1.0, min(1.0, float(data.get("score"))))
    except (TypeError, ValueError):
        score = None
    rationale = str(data.get("rationale") or data.get("reasoning") or "").strip()
    return {"sentiment": sentiment, "score": score, "rationale": rationale}


def analyze(db: Session, ticker: str) -> dict[str, int]:
    """Rate stored, not-yet-analyzed articles with the configured cloud model.

    Returns {"analyzed": n, "failed": n, "remaining": n}. Raises ProviderError
    up front when the integration is off/unconfigured; a transport error
    mid-run keeps what's already written and re-raises. An answer that does
    not parse gets one retry at the cheap reasoning level (a reasoning trace
    that ate the budget is the usual cause); still unusable, it counts as
    failed and stays unanalyzed, so a later run can pick it up — until
    MAX_ANALYZE_FAILURES, after which this process stops asking and the
    article no longer counts as remaining.
    """
    llm_providers.require_llm(db)  # gate up front with the friendly error
    model, think = llm_config(db)

    pending = [
        a
        for a in db.scalars(
            select(NewsArticle)
            .where(NewsArticle.ticker == ticker, NewsArticle.analyzed_at.is_(None))
            .order_by(NewsArticle.id.desc())
        ).all()
        if _analyze_failures.get(a.id, 0) < MAX_ANALYZE_FAILURES
    ]
    is_market = ticker == MARKET_TICKER
    system = MARKET_SENTIMENT_SYSTEM if is_market else SENTIMENT_SYSTEM
    subject = "Subject: the overall equity market" if is_market else f"Ticker: {ticker}"
    analyzed = failed = 0
    for article in pending[:MAX_ANALYZE_PER_RUN]:
        prompt = (
            f"{subject}\n"
            f"Headline: {article.title}\n"
            f"Article:\n{article.content}"
        )
        try:
            answer = llm_providers.chat_degrading(
                db,
                model,
                think,
                system,
                prompt,
                usable=lambda text: _parse_sentiment(text) is not None,
                label=f"sentiment for article {article.id}",
                schema=SENTIMENT_SCHEMA,
                max_tokens=ANALYZE_MAX_TOKENS,
            )
        except llm_providers.ProviderError:
            db.commit()  # keep articles already rated this run
            raise
        parsed = _parse_sentiment(answer) if answer is not None else None
        if parsed is None:
            _analyze_failures[article.id] = _analyze_failures.get(article.id, 0) + 1
            log.warning(
                "unparseable sentiment for article %s (%d of %d tries)",
                article.id, _analyze_failures[article.id], MAX_ANALYZE_FAILURES,
            )
            failed += 1
            continue
        _analyze_failures.pop(article.id, None)
        article.sentiment = parsed["sentiment"]
        article.sentiment_score = parsed["score"]
        article.sentiment_rationale = parsed["rationale"]
        article.sentiment_model = model
        article.analyzed_at = datetime.now(timezone.utc)
        analyzed += 1
    db.commit()
    record_snapshot(db, ticker)
    return {
        "analyzed": analyzed,
        "failed": failed,
        "remaining": len(pending) - analyzed,
    }


def record_snapshot(db: Session, ticker: str) -> None:
    """Upsert today's sentiment-rollup snapshot for the ticker. Runs after
    every analyze pass — an unchanged label is still a data point ("as of
    today, still bullish"), which is what lets a flip clear again the next
    day. No-op until at least one article has been rated."""
    rollup = sentiment_summary(list_articles(db, ticker))
    if rollup is None:
        return
    values = {
        "label": rollup["label"],
        "avg_score": rollup["avg_score"],
        "analyzed": rollup["analyzed"],
    }
    stmt = (
        sqlite_insert(SentimentSnapshot)
        .values(ticker=ticker, date=date.today(), **values)
        .on_conflict_do_update(index_elements=["ticker", "date"], set_=values)
    )
    db.execute(stmt)
    db.commit()


# Deep dive: one chat call over ALL stored articles for the ticker (newest
# first, capped so the prompt can't grow without bound). Thinking follows the
# configured reasoning level and the output budget is deliberately huge —
# quota is not a concern, depth is the whole point — so the call can take
# minutes on a thinking model. The reasoning trace shares this budget
# (the output cap): at think=max glm-5.3-flash spent ~15k tokens
# thinking per brief, so the old 16k cap was hit 75 times in the week after
# the 2026-08-28 model switch and 32 of those briefs came back EMPTY. Sized
# like the advisor's and the discovery planner's (b3f77e0, same reasoning).
DEEP_DIVE_MAX_ARTICLES = 15
DEEP_DIVE_MAX_TOKENS = 32_000
DEEP_DIVE_TIMEOUT_SECONDS = 600.0
DEEP_DIVE_BRIEF_HISTORY = 10

DEEP_DIVE_SYSTEM = (
    "You are a seasoned buy-side equity analyst writing an internal research "
    "brief for a long-term investor. You are given every recent news article "
    "stored for one ticker. Read them all and reason across them at maximum "
    "depth: catalysts, risks, second-order effects, connections and "
    "contradictions between articles, what looks already priced in versus "
    "overlooked. Your job is to surface what someone skimming these headlines "
    "would miss — do NOT summarize the articles one by one. Weigh source "
    "quality and recency, and say so when the articles disagree or when the "
    "evidence is thin. Some articles may carry an earlier single-article "
    "sentiment rating; treat those as hints only and re-read the text itself.\n"
    "Write the brief as markdown prose (short ## section headings are fine, "
    "no bullet-point dumps), reference articles inline by their bracketed "
    "number like [3], and end with a section titled '## Bottom line' stating "
    "the outcome of your reasoning in a few sentences. The reader knows this "
    "is research input and not financial advice — no disclaimers."
)


def strip_think(text: str) -> str:
    """Drop inline <think>…</think> blocks some models emit despite the
    thinking field being separate."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)


def list_briefs(db: Session, ticker: str) -> list[NewsBrief]:
    """Stored deep-dive briefs for a ticker, newest first, bounded."""
    return list(
        db.scalars(
            select(NewsBrief)
            .where(NewsBrief.ticker == ticker)
            .order_by(NewsBrief.id.desc())
            .limit(DEEP_DIVE_BRIEF_HISTORY)
        ).all()
    )


def deep_dive(db: Session, ticker: str) -> NewsBrief:
    """Write an "advisor brief": one deep reasoning pass across the stored
    articles, stored as a NewsBrief and returned.

    Raises ValueError when there is nothing to analyze, ProviderError when
    the integration is off/unconfigured, the call fails, or the model
    returns an empty answer twice — the first empty answer or timeout earns
    one retry at think="low" (nothing is stored on failure).
    """
    llm_providers.require_llm(db)  # gate up front with the friendly error
    model, think = llm_config(db)

    articles = list_articles(db, ticker)[:DEEP_DIVE_MAX_ARTICLES]
    if not articles:
        raise ValueError(
            "No stored articles for this ticker — search for news first."
        )

    blocks = []
    for i, a in enumerate(articles, 1):
        date = a.published_at or a.fetched_at
        lines = [
            f"### Article [{i}]",
            f"Title: {a.title or a.url}",
            f"Source: {a.source or 'unknown'} | Date: {date:%Y-%m-%d}",
        ]
        if a.sentiment:
            score = (
                f" ({a.sentiment_score:+.2f})" if a.sentiment_score is not None else ""
            )
            rationale = f" — {a.sentiment_rationale}" if a.sentiment_rationale else ""
            lines.append(
                f"Earlier single-article rating: {a.sentiment}{score}{rationale}"
            )
        lines.append(f"Content:\n{a.content}")
        blocks.append("\n".join(lines))

    # MARKET is a sentinel, not a position — asking yfinance to resolve it as a
    # company 404s on every sweep. aggregate() and analyze() already guard this
    # (see the `is_market` checks above); deep_dive lost its guard when the
    # sweep's MARKET early-exit was removed, so it needs the same one here.
    name = "" if ticker == MARKET_TICKER else _company_name(ticker)
    prompt = (
        f"Ticker: {ticker}" + (f" ({name})" if name else "") + "\n"
        "Stored news articles, newest first:\n\n" + "\n\n".join(blocks)
    )

    # One degraded retry (think="low") on a timeout or an empty answer — the
    # advisor's pattern: a shallower brief beats a lost sweep slot, and an
    # identical call dies on the same wall. Quota/key errors propagate.
    answer = llm_providers.chat_degrading(
        db,
        model,
        think,
        DEEP_DIVE_SYSTEM,
        prompt,
        max_tokens=DEEP_DIVE_MAX_TOKENS,
        timeout=DEEP_DIVE_TIMEOUT_SECONDS,
        usable=lambda a: bool(strip_think(a).strip()),
        label=f"deep dive {ticker}",
    )
    content = strip_think(answer).strip() if answer else ""
    if not content:
        raise llm_providers.ProviderError(
            "The model returned an empty brief twice in a row — try again."
        )

    brief = NewsBrief(
        ticker=ticker,
        created_at=datetime.now(timezone.utc),
        model=model,
        article_count=len(articles),
        content=content,
    )
    db.add(brief)
    db.commit()
    db.refresh(brief)
    return brief


# The rollup is a MOOD gauge, so only recent articles count toward it. An
# all-time average goes sticky as coverage accumulates: a name with 130
# rated articles needs a flood of fresh signal to move, while a thin one
# flips on two — and months-old opinions prop up labels long after the
# story moved on. Stale-only tickers read as unrated, not as their old
# opinion. (Every consumer — News page, snapshots/flips, watchlist,
# digests, mood — goes through here, so the story stays consistent.)
ROLLUP_WINDOW_DAYS = 30

# A label change only counts as a FLIP when the average also moved
# decisively since the previous label was ESTABLISHED (hysteresis). A name
# hugging a band edge (ALV.DE flipped neutral<->bullish three times in four
# days on ±0.03 wobbles around +0.15) otherwise sprays ⚡ noise into the
# watchlist, the digests and the run-when-changed signal. 0.10 = two thirds
# of the neutral band: chatter stays under it, real swings clear it, and a
# slow genuine drift still registers once — the anchor is where the label
# last changed, not the previous day's reading. Bullish<->bearish crossings
# span the whole band (>0.30) and always register.
MIN_FLIP_DELTA = 0.10


def _fold_flips(trail):
    """Fold one ticker's (date, label, avg_score) snapshot trail, in date
    order, through the hysteresis rule. Returns (accepted_state,
    transitions): the state is (label, avg-at-establishment, date) and each
    transition is (date, from_label, to_label). A differing label takes over
    only when its average sits MIN_FLIP_DELTA from the anchor (missing
    scores on legacy rows let the change through rather than suppressing on
    unknowns); a suppressed wobble leaves the anchor untouched, so a slow
    genuine drift still registers once it strays far enough from where the
    old label was established."""
    state: tuple[str, float | None, date] | None = None
    transitions: list[tuple[date, str, str]] = []
    for when, label, avg in trail:
        if state is None:
            state = (label, avg, when)
            continue
        s_label, s_avg, _ = state
        if label == s_label:
            continue  # same stance — the anchor stays where it was established
        if s_avg is None or avg is None or abs(avg - s_avg) >= MIN_FLIP_DELTA:
            transitions.append((when, s_label, label))
            state = (label, avg, when)
    return state, transitions


def _naive_utc(dt: datetime) -> datetime:
    """SQLite hands back naive or aware datetimes depending on the writer;
    normalize before comparing or the window filter TypeErrors."""
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


_LABEL_SCORE = {"bullish": 0.5, "bearish": -0.5, "neutral": 0.0}


def sentiment_summary(articles: list[NewsArticle]) -> dict | None:
    """Aggregate view over the last ROLLUP_WINDOW_DAYS of analyzed articles
    (by published date, falling back to fetched): counts, average score and
    an overall label. None when nothing recent has been analyzed."""
    cutoff = _naive_utc(datetime.now(timezone.utc)) - timedelta(days=ROLLUP_WINDOW_DAYS)
    rated = [
        a
        for a in articles
        if a.sentiment is not None
        and (when := a.published_at or a.fetched_at) is not None
        and _naive_utc(when) >= cutoff
    ]
    if not rated:
        return None
    counts = {"bullish": 0, "bearish": 0, "neutral": 0}
    for a in rated:
        counts[a.sentiment] += 1
    # A rating the model returned without a score still carries a verdict;
    # left out of the average, two label-only bullish ratings read "neutral".
    scores = [
        a.sentiment_score if a.sentiment_score is not None else _LABEL_SCORE[a.sentiment]
        for a in rated
    ]
    avg = sum(scores) / len(scores) if scores else 0.0
    label = "bullish" if avg > 0.15 else "bearish" if avg < -0.15 else "neutral"
    return {"analyzed": len(rated), **counts, "avg_score": avg, "label": label}


def material(db: Session, tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Batch per-ticker rollup of everything the news sweeps have stored:
    sentiment rollup, freshness, flip vs the previous snapshot, latest-brief
    stamp. Single source of truth for the watchlist table and the moves
    digest. All lightweight column-only queries — no article content, no
    LLM calls."""
    week_ago = date.today() - timedelta(days=7)
    out: dict[str, dict[str, Any]] = {
        t: {
            "rollup": None,
            "latest_news_at": None,
            "articles_7d": 0,
            "prev_label": None,
            "prev_date": None,
            "flipped": False,
            "latest_brief_at": None,
        }
        for t in tickers
    }

    rows = db.execute(
        select(
            NewsArticle.ticker,
            NewsArticle.sentiment,
            NewsArticle.sentiment_score,
            NewsArticle.published_at,
            NewsArticle.fetched_at,
        ).where(NewsArticle.ticker.in_(tickers))
    ).all()
    by_ticker: dict[str, list] = {}
    for r in rows:
        by_ticker.setdefault(r.ticker, []).append(r)
    for ticker, articles in by_ticker.items():
        m = out[ticker]
        m["rollup"] = sentiment_summary(articles)
        stamps = [a.published_at or a.fetched_at for a in articles]
        m["latest_news_at"] = max(stamps)
        m["articles_7d"] = sum(1 for s in stamps if s and s.date() >= week_ago)

    snaps = db.execute(
        select(
            SentimentSnapshot.ticker,
            SentimentSnapshot.date,
            SentimentSnapshot.label,
            SentimentSnapshot.avg_score,
        )
        .where(SentimentSnapshot.ticker.in_(tickers))
        .order_by(SentimentSnapshot.ticker, SentimentSnapshot.date)
    ).all()
    trails: dict[str, list] = {}
    for s in snaps:
        trails.setdefault(s.ticker, []).append((s.date, s.label, s.avg_score))
    for ticker, trail in trails.items():
        # The most recent snapshot is (usually) today's own rollup — the flip
        # question is "does the live read differ from what STOOD before it",
        # so fold the trail up to (not including) the latest snapshot.
        state, _ = _fold_flips(trail[:-1])
        if state is None:
            continue
        label, avg, when = state
        m = out[ticker]
        m["prev_label"] = label
        m["prev_date"] = when
        rollup = m["rollup"]
        m["flipped"] = (
            rollup is not None
            and rollup["label"] != label
            and (
                avg is None
                or rollup["avg_score"] is None
                or abs(rollup["avg_score"] - avg) >= MIN_FLIP_DELTA
            )
        )

    briefs = db.execute(
        select(NewsBrief.ticker, func.max(NewsBrief.created_at))
        .where(NewsBrief.ticker.in_(tickers))
        .group_by(NewsBrief.ticker)
    ).all()
    for ticker, created_at in briefs:
        out[ticker]["latest_brief_at"] = created_at
    return out


def ticker_sentiment(db: Session, ticker: str) -> dict[str, Any]:
    """One ticker's rollup/flip/freshness plus its full snapshot trail —
    what the Research page shows."""
    m = material(db, [ticker])[ticker]
    trail = [
        {"date": s.date, "label": s.label, "avg_score": s.avg_score}
        for s in db.scalars(
            select(SentimentSnapshot)
            .where(SentimentSnapshot.ticker == ticker)
            .order_by(SentimentSnapshot.date)
        )
    ]
    return {
        "rollup": m["rollup"],
        "flipped": m["flipped"],
        "prev_label": m["prev_label"],
        "latest_news_at": m["latest_news_at"],
        "articles_7d": m["articles_7d"],
        "trail": trail,
    }


def _universe(db: Session) -> tuple[list[str], list[str]]:
    """(open holdings, holdings + watchlist) — the swept ticker set."""
    from app.services import portfolio as engine  # local: keep import edges thin

    state = engine.replay(list(db.scalars(select(Transaction)).all()))
    held = sorted(engine.open_positions(state))
    watch = sorted(w.ticker for w in db.scalars(select(WatchlistItem)).all())
    return held, held + [t for t in watch if t not in set(held)]


def snapshot_flips(db: Session, tickers: list[str], days: int = 14) -> list[dict]:
    """Accepted label changes per ticker within the window, newest first.
    All snapshots are scanned so a flip at the window edge still compares
    against the prior state, and the hysteresis rule (MIN_FLIP_DELTA vs
    where the previous label was established) keeps boundary chatter out."""
    start = date.today() - timedelta(days=days)
    rows = db.execute(
        select(
            SentimentSnapshot.ticker,
            SentimentSnapshot.date,
            SentimentSnapshot.label,
            SentimentSnapshot.avg_score,
        )
        .where(SentimentSnapshot.ticker.in_(tickers))
        .order_by(SentimentSnapshot.ticker, SentimentSnapshot.date)
    ).all()
    trails: dict[str, list] = {}
    for r in rows:
        trails.setdefault(r.ticker, []).append((r.date, r.label, r.avg_score))
    flips: list[dict] = []
    for ticker, trail in trails.items():
        _, transitions = _fold_flips(trail)
        flips += [
            {"ticker": ticker, "date": when, "from_label": before, "to_label": after}
            for when, before, after in transitions
            if when >= start
        ]
    flips.sort(key=lambda f: f["date"], reverse=True)
    return flips


def mood_history(db: Session, tickers: list[str], days: int = 90) -> list[dict]:
    """Daily breadth counts + average score across the universe, with the
    MARKET pseudo-ticker's score as its own series."""
    start = date.today() - timedelta(days=days)
    snaps = list(
        db.scalars(
            select(SentimentSnapshot)
            .where(
                SentimentSnapshot.date >= start,
                SentimentSnapshot.ticker.in_(tickers + [MARKET_TICKER]),
            )
            .order_by(SentimentSnapshot.date)
        )
    )
    by_date: dict[date, dict] = {}
    for s in snaps:
        d = by_date.setdefault(
            s.date,
            {"bullish": 0, "neutral": 0, "bearish": 0, "scores": [], "market": None},
        )
        if s.ticker == MARKET_TICKER:
            d["market"] = s.avg_score
        else:
            d[s.label] += 1
            d["scores"].append(s.avg_score)
    return [
        {
            "date": d,
            "bullish": v["bullish"],
            "neutral": v["neutral"],
            "bearish": v["bearish"],
            "avg_score": round(sum(v["scores"]) / len(v["scores"]), 3)
            if v["scores"]
            else None,
            "market_score": round(v["market"], 3) if v["market"] is not None else None,
        }
        for d, v in sorted(by_date.items())
    ]


# The mood shown to the reader counts articles, it does not average them
# (2026-12-29). Averaged per name over 30 days and then over the names, the
# news on a long list of companies reads "bullish" nearly every day: a few bad
# pieces drown among the many mildly good ones of the same name. The rollups
# above stay what they are; one name's rating is a different question.
MOOD_DAYS = 7
MOOD_MIN_ARTICLES = 5
# The share of good articles minus the share of bad ones, in points, from
# which a word applies.
MOOD_TONES = ((40, "good"), (10, "fairly good"), (-9, "mixed"), (-39, "fairly bad"))


def mood_tally(good: int, neutral: int, bad: int) -> dict[str, Any] | None:
    """The mood of a pile of rated articles in one word, with its counts.
    None when there are too few to say anything."""
    n = good + neutral + bad
    if n < MOOD_MIN_ARTICLES:
        return None
    net = round(100 * (good - bad) / n)
    tone = next((word for least, word in MOOD_TONES if net >= least), "bad")
    return {"articles": n, "good": good, "neutral": neutral, "bad": bad, "net": net, "tone": tone}


def mood_trend(db: Session, tickers: list[str], days: int = 90) -> list[dict]:
    """The mood of the MOOD_DAYS up to and including each day, oldest first:
    `yours` over the given tickers, `market` over the MARKET feed. The last
    point is today's. Days with too little news on both sides are left out."""
    today = _naive_utc(datetime.now(timezone.utc)).date()
    first = today - timedelta(days=days - 1)
    since = datetime.combine(first - timedelta(days=MOOD_DAYS - 1), datetime.min.time())
    when = func.coalesce(NewsArticle.published_at, NewsArticle.fetched_at)
    rows = db.execute(
        select(NewsArticle.ticker, NewsArticle.sentiment, when).where(
            NewsArticle.ticker.in_([*tickers, MARKET_TICKER]),
            NewsArticle.sentiment.is_not(None),
            when >= since,
        )
    ).all()
    per_day: dict[tuple[str, date], dict[str, int]] = {}
    for ticker, sentiment, stamp in rows:
        side = "market" if ticker == MARKET_TICKER else "yours"
        counts = per_day.setdefault((side, stamp.date()), {})
        counts[sentiment] = counts.get(sentiment, 0) + 1

    def week(side: str, end: date) -> dict[str, Any] | None:
        got = [per_day.get((side, end - timedelta(days=i)), {}) for i in range(MOOD_DAYS)]
        return mood_tally(*(sum(d.get(s, 0) for d in got) for s in ("bullish", "neutral", "bearish")))

    points = [
        {"date": d, "yours": week("yours", d), "market": week("market", d)}
        for d in (first + timedelta(days=i) for i in range(days))
    ]
    return [p for p in points if p["yours"] or p["market"] or p["date"] == today]


def build_mood(db: Session) -> dict[str, Any]:
    """Cross-universe sentiment gauge: the week's mood for the reader's names
    and for the market, breadth over holdings + watchlist, a position-weighted
    score for what's actually owned, the recent flip feed, the MARKET
    pseudo-ticker's state, and the daily series. Column-only queries plus one
    holdings build for the weights."""
    from app.routers.settings import get_setting  # local: avoid an import cycle
    from app.services import portfolio as engine

    held, universe = _universe(db)
    m = material(db, universe)

    counts = {"bullish": 0, "neutral": 0, "bearish": 0}
    scores: list[float] = []
    for t in universe:
        rollup = m[t]["rollup"]
        if rollup:
            counts[rollup["label"]] += 1
            scores.append(rollup["avg_score"])
    avg = sum(scores) / len(scores) if scores else None
    label = None
    if avg is not None:
        label = "bullish" if avg > 0.15 else "bearish" if avg < -0.15 else "neutral"

    # Weighted mood: each held position's sentiment weighted by market value,
    # normalized over the holdings that have sentiment at all.
    weighted = None
    if held:
        txs = list(db.scalars(select(Transaction)).all())
        base = get_setting(db, "base_currency").strip().upper() or "USD"
        pairs = [
            (h.market_value, m[h.ticker]["rollup"]["avg_score"])
            for h in engine.build_holdings(txs, base)
            if h.market_value is not None and m.get(h.ticker, {}).get("rollup")
        ]
        total = sum(v for v, _ in pairs)
        if total > 1e-9:
            weighted = round(sum(v * s for v, s in pairs) / total, 3)

    mm = material(db, [MARKET_TICKER])[MARKET_TICKER]
    market = None
    if mm["rollup"] is not None or mm["latest_news_at"] is not None:
        rollup = mm["rollup"]
        market = {
            "label": rollup["label"] if rollup else None,
            "avg_score": round(rollup["avg_score"], 3) if rollup else None,
            "analyzed": rollup["analyzed"] if rollup else 0,
            "flipped": mm["flipped"],
            "prev_label": mm["prev_label"],
            "latest_news_at": mm["latest_news_at"],
        }

    trend = mood_trend(db, universe)
    return {
        "as_of": date.today(),
        "yours_week": trend[-1]["yours"],
        "market_week": trend[-1]["market"],
        "trend": [
            {
                "date": p["date"],
                "yours": p["yours"] and p["yours"]["net"],
                "market": p["market"] and p["market"]["net"],
            }
            for p in trend
        ],
        "tickers": len(universe),
        **counts,
        "unrated": len(universe) - sum(counts.values()),
        "avg_score": round(avg, 3) if avg is not None else None,
        "weighted_score": weighted,
        "label": label,
        "flips": snapshot_flips(db, universe + [MARKET_TICKER]),
        "market": market,
        "history": mood_history(db, universe),
        "names": [
            {
                "ticker": t,
                "held": t in set(held),
                "label": m[t]["rollup"]["label"] if m[t]["rollup"] else None,
                "avg_score": round(m[t]["rollup"]["avg_score"], 3) if m[t]["rollup"] else None,
                "flipped": m[t]["flipped"],
                "articles_7d": m[t]["articles_7d"],
                "latest_news_at": m[t]["latest_news_at"],
            }
            for t in universe
        ],
    }


# Retention (2026-09-03). Briefs and articles accumulated without bound
# (2,900 briefs / 6,000 articles, ~80 MB, in two months of daily sweeps).
# Reports are the journal and are never pruned; transcripts are kept.
BRIEFS_KEEP_PER_TICKER = 30
ARTICLE_KEEP_DAYS = 365
SNAPSHOT_KEEP_DAYS = 400
# Past the fetch TTL a failure row is inert; keep it a while as a diagnostic
# (which domains refuse us), then let the URL start clean.
FETCH_FAILURE_KEEP_DAYS = 30
TRANSCRIPT_URL_PREFIX = "av-transcript://"


def prune(db: Session) -> dict[str, int]:
    """Drop what the sweeps no longer read: deep-dive briefs beyond the newest
    BRIEFS_KEEP_PER_TICKER per ticker, articles older than ARTICLE_KEEP_DAYS
    (transcripts excepted), sentiment snapshots older than SNAPSHOT_KEEP_DAYS,
    fetch failures older than FETCH_FAILURE_KEEP_DAYS.
    Returns the counts removed; commits."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    removed = {"briefs": 0, "articles": 0, "snapshots": 0, "fetch_failures": 0}
    for ticker in db.scalars(select(NewsBrief.ticker).distinct()).all():
        old = db.scalars(
            select(NewsBrief.id)
            .where(NewsBrief.ticker == ticker)
            .order_by(NewsBrief.created_at.desc(), NewsBrief.id.desc())
            .offset(BRIEFS_KEEP_PER_TICKER)
        ).all()
        if old:
            db.execute(delete(NewsBrief).where(NewsBrief.id.in_(old)))
            removed["briefs"] += len(old)
    article_cutoff = now - timedelta(days=ARTICLE_KEEP_DAYS)
    stale = db.scalars(
        select(NewsArticle.id).where(
            NewsArticle.fetched_at < article_cutoff,
            NewsArticle.url.not_like(f"{TRANSCRIPT_URL_PREFIX}%"),
        )
    ).all()
    if stale:
        db.execute(delete(NewsArticle).where(NewsArticle.id.in_(stale)))
        removed["articles"] = len(stale)
    snap_cutoff = (now - timedelta(days=SNAPSHOT_KEEP_DAYS)).date()
    result = db.execute(delete(SentimentSnapshot).where(SentimentSnapshot.date < snap_cutoff))
    removed["snapshots"] = result.rowcount or 0
    failure_cutoff = now - timedelta(days=FETCH_FAILURE_KEEP_DAYS)
    result = db.execute(
        delete(NewsFetchFailure).where(NewsFetchFailure.failed_at < failure_cutoff)
    )
    removed["fetch_failures"] = result.rowcount or 0
    db.commit()
    if any(removed.values()):
        log.info("news retention: removed %s", removed)
    return removed
