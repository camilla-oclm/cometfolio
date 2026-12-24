from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import NewsArticle
from app.schemas import (
    LlmRunRequest,
    MoodReport,
    NewsAnalyzeResult,
    NewsArticleOut,
    NewsBriefOut,
    NewsRefreshResult,
    NewsResponse,
    NewsSweepStatus,
    TickerSentimentDetail,
)
from app.services import llm_gate, llm_providers, news, news_sweep

router = APIRouter(prefix="/api/news", tags=["news"])


# These static /sweep routes must precede the dynamic /{ticker} routes below,
# or "sweep" would be captured as a ticker.
@router.post("/sweep", response_model=NewsSweepStatus)
def start_sweep(body: LlmRunRequest | None = None):
    """Start the cross-ticker sweep (fetch -> analyze -> deep-dive for every
    holding + watchlist ticker) as a background job, and return its status.
    The optional body's ``workers`` (1..8) sets the internal width; without
    it the sweep runs at the full width (``news_sweep.WORKERS_MAX``)."""
    workers = body.workers if body else news_sweep.WORKERS_MAX
    try:
        return news_sweep.start(workers=workers)
    except llm_gate.GateBusy as exc:  # already running
        raise HTTPException(409, str(exc))
    except ValueError as exc:  # defensive only — start() has no live ValueError path
        raise HTTPException(422, str(exc))
    except llm_providers.ProviderError as exc:  # integrations not ready
        raise HTTPException(503, str(exc))


@router.get("/sweep", response_model=NewsSweepStatus)
def sweep_status(db: Session = Depends(get_db)):
    """Current sweep progress — poll this while a sweep runs. The snapshot
    is in-memory; ``articles_fresh_at`` rides along from the DB so 'when did
    the news last refresh' survives restarts and counts every path (sweep,
    One Button, per-ticker refresh)."""
    snap = news_sweep.snapshot()
    snap["articles_fresh_at"] = db.scalar(select(func.max(NewsArticle.fetched_at)))
    return snap


@router.post("/sweep/stop", response_model=NewsSweepStatus)
def stop_sweep():
    """Ask a running sweep to stop after the current step."""
    news_sweep.request_stop()
    return news_sweep.snapshot()


# Static like /sweep: must precede /{ticker} or "mood" is read as a ticker.
@router.get("/mood", response_model=MoodReport)
def mood(db: Session = Depends(get_db)):
    """Cross-universe sentiment gauge: breadth, weighted mood, flips, the
    MARKET pseudo-ticker's state, and the daily history series."""
    return news.build_mood(db)


@router.get("/{ticker}/sentiment", response_model=TickerSentimentDetail)
def ticker_sentiment(ticker: str, db: Session = Depends(get_db)):
    """One ticker's rollup/flip/freshness plus its snapshot trail — the
    Research page's sentiment block."""
    return news.ticker_sentiment(db, ticker.strip().upper())


@router.get("/{ticker}", response_model=NewsResponse)
def get_news(
    ticker: str,
    db: Session = Depends(get_db),
    limit: Annotated[int, Query(ge=1, le=500)] = 40,
):
    """The newest `limit` stored articles (an excerpt of each, never the
    whole page text) with the counts and the sentiment rollup over ALL of
    them — works even when the integrations are off, so the page always
    shows what's already saved."""
    ticker = ticker.strip().upper()
    llm_enabled, llm_ready = llm_providers.llm_status(db)
    heads = news.article_heads(db, ticker)
    return NewsResponse(
        articles=[
            NewsArticleOut.model_validate(a)
            for a in news.list_articles(db, ticker, limit=limit)
        ],
        total=len(heads),
        unanalyzed=sum(1 for a in heads if a.analyzed_at is None),
        sentiment=news.sentiment_summary(heads),
        briefs=[NewsBriefOut.model_validate(b) for b in news.list_briefs(db, ticker)],
        web_enabled=llm_providers.web_enabled(db),
        llm_enabled=llm_enabled,
        llm_ready=llm_ready,
    )


@router.get("/{ticker}/brief/latest", response_model=NewsBriefOut)
def latest_brief(ticker: str, db: Session = Depends(get_db)):
    """Newest stored deep-dive brief alone (powers the watchlist row peek
    without hauling every article). 404 while the ticker has none."""
    briefs = news.list_briefs(db, ticker.strip().upper())
    if not briefs:
        raise HTTPException(404, "No deep-dive brief stored for this ticker yet")
    return NewsBriefOut.model_validate(briefs[0])


@router.post("/{ticker}/refresh", response_model=NewsRefreshResult)
def refresh_news(ticker: str, db: Session = Depends(get_db)):
    """Search the web and store new articles (on-demand only — free-tier
    quotas are too small for the background loop)."""
    ticker = ticker.strip().upper()
    if not ticker:
        raise HTTPException(422, "ticker is required")
    try:
        with llm_gate.busy("a news fetch"):
            counts = news.aggregate(db, ticker)
    except llm_gate.GateBusy as exc:  # another LLM task holds the gate
        raise HTTPException(409, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
    return NewsRefreshResult(**counts)


@router.post("/{ticker}/analyze", response_model=NewsAnalyzeResult)
def analyze_news(ticker: str, db: Session = Depends(get_db)):
    """Rate stored unanalyzed articles with the configured News model
    (on-demand only, capped per run)."""
    ticker = ticker.strip().upper()
    try:
        with llm_gate.busy("a news analysis"):
            counts = news.analyze(db, ticker)
    except llm_gate.GateBusy as exc:  # another LLM task holds the gate
        raise HTTPException(409, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
    return NewsAnalyzeResult(**counts)


@router.post("/{ticker}/deep-dive", response_model=NewsBriefOut)
def deep_dive_news(ticker: str, db: Session = Depends(get_db)):
    """One deep reasoning pass across all stored articles for the ticker,
    written up as a narrative brief (on-demand only — this is the slowest,
    heaviest LLM call in the app)."""
    ticker = ticker.strip().upper()
    try:
        with llm_gate.busy("a deep dive"):
            brief = news.deep_dive(db, ticker)
    except llm_gate.GateBusy as exc:  # another LLM task holds the gate
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
    return NewsBriefOut.model_validate(brief)


@router.delete("/{ticker}/{article_id}", status_code=204)
def delete_article(ticker: str, article_id: int, db: Session = Depends(get_db)):
    article = db.get(NewsArticle, article_id)
    if article is None or article.ticker != ticker.strip().upper():
        raise HTTPException(404, "Article not found")
    db.delete(article)
    db.commit()
