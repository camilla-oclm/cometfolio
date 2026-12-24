"""Earnings-call transcripts, calendar-driven.

The earnings cache knows when a tracked name reported; the day after a
print this fetches the actual call transcript from Alpha Vantage and
stores it AS A NEWS ARTICLE — the deep-dive already embeds stored
articles wholesale, so the next deep dive on that ticker reasons from the
primary source instead of news about it. No deep-dive code changes.

Mechanics: one pass per calendar day (own stamp), rides the maintenance
loop right after the calendar refresh. Due = tracked names whose report
date sits inside the trailing window and whose (ticker, quarter) isn't
stored yet; each attempt spends one gated AV call. A print whose
transcript isn't up yet (the call happened hours ago) simply retries on
the following days while the window lasts. Budget refusals skip silently.

summarize_due() is the second half: every stored transcript gets ONE
small LLM brief (the Calendar tab's tap-open card), written on the
15-minute maintenance tick under the single-flight LLM gate — busy gate
or empty answer just means the row stays due for the next tick.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NewsArticle
from app.services import alphavantage, earnings
from app.services.clock import local_date_of_utc

log = logging.getLogger(__name__)

STAMP_KEY = "transcripts_last_run"
WINDOW_DAYS = 5          # how long after a print we keep trying
MAX_FETCHES_PER_DAY = 4  # budget kindness; the window absorbs the overflow
MAX_CHARS = 15_000       # under news.MAX_CONTENT_CHARS; one article of ~15
URL_PREFIX = "av-transcript://"
# A summary that keeps coming back empty, or running out of time, spends the
# plan on every 15-minute tick. After this many such tries this process stops
# asking (the news analyzer's idea); a restart tries again. {article url: n}
MAX_SUMMARY_FAILURES = 3
_summary_failures: dict[str, int] = {}


def quarter_of(fiscal_end: str) -> str | None:
    """AV wants fiscal quarters ('2026Q2'), derived from fiscalDateEnding.
    Shared with the Calendar tab's earnings_detail lookup."""
    try:
        d = date.fromisoformat(fiscal_end)
    except ValueError:
        return None
    return f"{d.year}Q{(d.month + 2) // 3}"


def _due(db: Session) -> list[tuple[str, str, str]]:
    """[(ticker, quarter, report_date)] for prints inside the window whose
    transcript isn't stored yet. Quarter comes from the cache's fiscal
    ends; a date without one is skipped (tomorrow's refresh fills it)."""
    cached = earnings.cache(db)
    events = cached.get("events") or {}
    fiscal_ends = cached.get("fiscal_ends") or {}
    today = date.today()
    out: list[tuple[str, str, str]] = []
    for ticker, dates in events.items():
        if not isinstance(dates, list):
            continue
        for raw in dates:
            try:
                day = date.fromisoformat(str(raw))
            except ValueError:
                continue
            if not (today - timedelta(days=WINDOW_DAYS) <= day <= today):
                continue
            fiscal = (fiscal_ends.get(ticker) or {}).get(str(raw))
            quarter = quarter_of(fiscal) if fiscal else None
            if quarter is None:
                log.info("transcripts: no fiscal quarter for %s %s yet", ticker, raw)
                continue
            url = f"{URL_PREFIX}{ticker}/{quarter}"
            if any(t == ticker and q == quarter for t, q, _ in out):
                # Two report dates in the window can map to one fiscal
                # quarter (a corrected date); a second row would violate the
                # (ticker, url) uniqueness and crash the whole daily tick.
                continue
            exists = db.scalars(
                select(NewsArticle.id).where(
                    NewsArticle.ticker == ticker, NewsArticle.url == url
                )
            ).first()
            if exists is None:
                out.append((ticker, quarter, str(raw)))
    return sorted(out)


def _render(payload: dict) -> str:
    parts: list[str] = []
    for turn in payload.get("transcript") or []:
        if not isinstance(turn, dict):
            continue
        speaker = str(turn.get("speaker") or "").strip()
        title = str(turn.get("title") or "").strip()
        content = str(turn.get("content") or "").strip()
        if not content:
            continue
        head = speaker + (f" ({title})" if title else "")
        parts.append(f"{head}: {content}" if head else content)
    return "\n\n".join(parts)


def fetch_due(db: Session) -> None:
    """One daily pass; a no-op without a key or when already run today."""
    from app.routers.settings import _set_setting, get_setting

    if not alphavantage.api_key(db):
        return
    if local_date_of_utc(get_setting(db, STAMP_KEY)) == date.today():
        return  # already ran this (local) day — the stamp itself is UTC
    _set_setting(
        db, STAMP_KEY, datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    )
    db.commit()

    for ticker, quarter, report_day in _due(db)[:MAX_FETCHES_PER_DAY]:
        body = alphavantage.get(
            db,
            {
                "function": "EARNINGS_CALL_TRANSCRIPT",
                "symbol": ticker,
                "quarter": quarter,
            },
            purpose=f"transcript {ticker} {quarter}",
        )
        if body is None:  # no budget / transport / AV notice — retry in window
            continue
        try:
            payload = json.loads(body)
        except ValueError:
            log.warning("transcripts: unparseable payload for %s %s", ticker, quarter)
            continue
        text = _render(payload if isinstance(payload, dict) else {})
        if not text:
            # The call likely hasn't been transcribed yet — normal on the
            # print's own day; the window retries tomorrow.
            log.info("transcripts: %s %s not available yet", ticker, quarter)
            continue
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS].rstrip() + "\n\n[transcript truncated]"
        db.add(
            NewsArticle(
                ticker=ticker,
                url=f"{URL_PREFIX}{ticker}/{quarter}",
                title=f"{ticker} earnings call transcript — {quarter}",
                source="Alpha Vantage — earnings call transcript",
                published_at=datetime.fromisoformat(report_day),
                content=text,
            )
        )
        db.commit()
        log.info(
            "transcripts: stored %s %s (%d chars, print %s)",
            ticker,
            quarter,
            len(text),
            report_day,
        )


# The card has to survive a phone glance: a handful of plain lines, only
# numbers the call itself stated. Output budget mirrors the news analyzer's
# (it includes the thinking trace on reasoning models).
SUMMARY_MAX_TOKENS = 6_000
SUMMARY_MAX_CHARS = 2_000
SUMMARY_SYSTEM = (
    "You summarize an earnings-call transcript for a private investor's "
    "calendar card. Write 4-6 short plain-text lines, each starting with "
    "'- ': reported results and guidance (ONLY figures the transcript "
    "actually states — never estimate or invent numbers), the drivers or "
    "risks management stressed, overall tone, and one notable Q&A moment "
    "if there is one. No preamble, no headers, under 130 words total. The "
    "transcript may be truncated mid-call."
)


def _count_failure(art: NewsArticle) -> None:
    tries = _summary_failures[art.url] = _summary_failures.get(art.url, 0) + 1
    if tries >= MAX_SUMMARY_FAILURES:
        log.warning("transcripts: giving up on a summary for %s after %d tries", art.url, tries)


def summarize_due(db: Session) -> None:
    """Write the one-time summary for every stored transcript that lacks
    one. Rides the 15-minute maintenance tick: skips silently when the LLM
    integration is unconfigured or the single-flight gate is busy, and an
    empty/failed answer stores nothing — the row stays due, until
    MAX_SUMMARY_FAILURES answers that cost the plan and gave nothing."""
    from app.services import llm_gate, llm_providers, news

    due = [
        a for a in db.scalars(
            select(NewsArticle)
            .where(
                NewsArticle.url.like(f"{URL_PREFIX}%"),
                NewsArticle.summary.is_(None),
            )
            .order_by(NewsArticle.id)
        ).all()
        if _summary_failures.get(a.url, 0) < MAX_SUMMARY_FAILURES
    ]
    if not due:
        return
    try:
        llm_providers.require_llm(db)
    except llm_providers.ProviderError:
        return
    model, think = news.llm_config(db)
    try:
        with llm_gate.busy("a transcript summary"):
            for art in due:
                try:
                    answer = llm_providers.chat(
                        db,
                        model,
                        system=SUMMARY_SYSTEM,
                        user=f"{art.title}\n\n{art.content}",
                        max_tokens=SUMMARY_MAX_TOKENS,
                        think=think,
                    )
                except llm_providers.ProviderError as exc:
                    log.warning("transcripts: summary failed for %s: %s", art.url, exc)
                    # A timeout spent the call. A plan limit, or a CLI that is
                    # signed out or missing, says nothing about this transcript.
                    if isinstance(exc, llm_providers.TransportError):
                        _count_failure(art)
                    continue
                summary = news.strip_think(answer).strip()
                if not summary:
                    _count_failure(art)
                    continue
                _summary_failures.pop(art.url, None)
                art.summary = summary[:SUMMARY_MAX_CHARS]
                db.commit()
                log.info(
                    "transcripts: summarized %s (%d chars)", art.url, len(art.summary)
                )
    except llm_gate.GateBusy:
        return
