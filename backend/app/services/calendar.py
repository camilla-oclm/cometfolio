"""The Calendar tab's event feed — four kinds, none costing a new API call.

earnings   from the Alpha Vantage cache (every date in its 3-month window,
           not just the next one per name)
dividend   ex-div / payment dates captured into the same cache by the daily
           refresh, from Yahoo's per-ticker info fields — best-effort, so
           every dividend event is est-flagged
macro      a static table of official release dates (BLS CPI + Employment
           Situation schedules, Fed FOMC calendar — fetched from the source
           pages 2026-08-13, 2027 added 2026-11-14; MAINTAIN YEARLY: extend
           when the agencies publish the next year's schedules. /api/status
           reports macro_calendar_ends and the Calendar page warns when it is
           under 60 days away)
advisor    the scorecard's calls, one row each, in the very states the
           scorecard shows (advice.judged_offline — trade log, order book
           and report stream, no prices): an open call sits on its act-by
           day worded as the action to take, a resolved one on the day it
           resolved with the outcome; a weekend date is shown on the
           preceding Friday, its label saying which day was stated (the
           stored call is untouched)

The window reaches PAST_DAYS back as well as WINDOW_DAYS forward: the
earnings cache stops dropping old report dates (earnings.KEEP_PAST_DAYS),
so history accumulates organically, and a past print opens into a small
summary card via earnings_detail() — the stored call transcript's
once-written LLM brief.

Reads are DB + cache only — the endpoint must render instantly.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NewsArticle, Transaction, WatchlistItem
from app.services import earnings
from app.services.clock import local_date_of_utc
from app.services import portfolio as engine

log = logging.getLogger(__name__)

WINDOW_DAYS = 60
PAST_DAYS = 60

# (ISO date, label) — decision/release days only, from the official
# schedules. CPI and the jobs report land 08:30 ET; FOMC statements 14:00 ET.
MACRO_EVENTS = [
    ("2026-08-12", "CPI — July release"),
    ("2026-09-04", "Jobs report — August"),
    ("2026-09-11", "CPI — August release"),
    ("2026-09-16", "FOMC rate decision"),
    ("2026-10-02", "Jobs report — September"),
    ("2026-10-14", "CPI — September release"),
    ("2026-10-28", "FOMC rate decision"),
    ("2026-11-06", "Jobs report — October"),
    ("2026-11-10", "CPI — October release"),
    ("2026-12-04", "Jobs report — November"),
    ("2026-12-09", "FOMC rate decision"),
    ("2026-12-10", "CPI — November release"),
    ("2027-01-08", "Jobs report — December"),
    ("2027-01-13", "CPI — December release"),
    ("2027-01-27", "FOMC rate decision"),
    ("2027-02-05", "Jobs report — January"),
    ("2027-02-11", "CPI — January release"),
    ("2027-03-05", "Jobs report — February"),
    ("2027-03-10", "CPI — February release"),
    ("2027-03-17", "FOMC rate decision"),
    ("2027-04-02", "Jobs report — March"),
    ("2027-04-13", "CPI — March release"),
    ("2027-04-28", "FOMC rate decision"),
    ("2027-05-07", "Jobs report — April"),
    ("2027-05-12", "CPI — April release"),
    ("2027-06-04", "Jobs report — May"),
    ("2027-06-09", "FOMC rate decision"),
    ("2027-06-10", "CPI — May release"),
    ("2027-07-02", "Jobs report — June"),
    ("2027-07-14", "CPI — June release"),
    ("2027-07-28", "FOMC rate decision"),
    ("2027-08-06", "Jobs report — July"),
    ("2027-08-11", "CPI — July release"),
    ("2027-09-03", "Jobs report — August"),
    ("2027-09-14", "CPI — August release"),
    ("2027-09-15", "FOMC rate decision"),
    ("2027-10-08", "Jobs report — September"),
    ("2027-10-14", "CPI — September release"),
    ("2027-10-27", "FOMC rate decision"),
    ("2027-11-05", "Jobs report — October"),
    ("2027-11-10", "CPI — October release"),
    ("2027-11-17", "FOMC rate decision"),
    ("2027-12-03", "Jobs report — November"),
    ("2027-12-10", "CPI — November release"),
]


def macro_calendar_ends() -> str:
    """The last date in the macro table (ISO), so the app can say when the
    yearly update is due."""
    return max(d for d, _ in MACRO_EVENTS)


def _trading_day(day: date) -> tuple[date, str]:
    """(the day an advisor deadline is shown on, label suffix). A Saturday
    or Sunday rolls back to the preceding Friday: the lenses write windows
    like "to 2026-09-12" (a Saturday) and the scorecard keeps them as
    stated, but the last session the deadline can act in is the Friday —
    so that is where the calendar puts it, saying so in the label. Display
    only; the stored call data is never rewritten."""
    if day.weekday() < 5:
        return day, ""
    friday = day - timedelta(days=day.weekday() - 4)
    return friday, f" (stated {day:%a %-d %b})"


def _call_row(call, judgment, today: date) -> tuple[date, str, str] | None:
    """Where a call sits on the calendar and how its row reads: (day, status
    key, outcome wording), or None for a call with nothing to show — a
    followed call whose act-by day is still ahead has no deadline left.
    Open calls sit on their act-by day (the user's own deadline, E5);
    resolved ones on the day they resolved."""
    from app.services import advice  # late import: advice -> advisor -> here

    status = judgment.status
    if status == "open":
        if judgment.act_by < today:
            return judgment.act_by, "missed", "follow window closed unacted"
        if judgment.followed == "order":
            return judgment.act_by, "order", "order resting — last day to act"
        return judgment.act_by, "open", "last day to act"
    if status == "followed":
        if judgment.act_by > today:
            return None
        done = "followed ✓" if judgment.followed == "yes" else "followed in part"
        return judgment.act_by, "followed", done
    if status == "declined" and call.declined_at is not None:
        reason = f" — “{call.declined_reason}”" if call.declined_reason else ""
        return local_date_of_utc(call.declined_at), "declined", f"declined{reason}"
    if status == "lapsed" and judgment.lapsed_on is not None:
        return judgment.lapsed_on, "lapsed", "lapsed — its lens stopped restating it"
    if status == "superseded" and call.superseded_at is not None:
        return call.superseded_at.date(), "superseded", "stood down"
    if status == "reversed" and call.reversed_at is not None:
        return call.reversed_at.date(), "reversed", "withdrawn — the adviser called the other way"
    if status == "expired":
        return advice._window_end(call), "expired", "judging window closed"
    return None


def _parse_day(raw) -> date | None:
    """Yahoo info date fields arrive as epoch seconds or ISO strings —
    parse defensively, reject nonsense far outside the calendar's reach."""
    day = None
    if isinstance(raw, (int, float)) and raw > 0:
        try:
            day = datetime.fromtimestamp(float(raw), tz=timezone.utc).date()
        except (ValueError, OSError, OverflowError):
            return None
    elif isinstance(raw, str) and raw.strip():
        try:
            day = date.fromisoformat(raw.strip()[:10])
        except ValueError:
            return None
    if day is None:
        return None
    today = date.today()
    if not (today - timedelta(days=31) <= day <= today + timedelta(days=400)):
        return None
    return day


def capture_dividends(db: Session, held: set[str]) -> dict[str, dict]:
    """{TICKER: {"ex": iso|None, "pay": iso|None}} from Yahoo info fields,
    for held names only. Called by the daily calendar refresh (network via
    the cached info fetch is fine there — never on a page read)."""
    from app.services import market_data  # late import, mirrors the app idiom

    out: dict[str, dict] = {}
    for t in sorted(held):
        try:
            info = market_data.get_info(t) or {}
        except Exception:
            continue
        ex = _parse_day(info.get("exDividendDate"))
        pay = _parse_day(info.get("dividendDate"))
        if ex or pay:
            out[t] = {
                "ex": ex.isoformat() if ex else None,
                "pay": pay.isoformat() if pay else None,
            }
    return out


def whole_months(start: date, end: date) -> tuple[date, date]:
    """The first day of ``start``'s month and the last of ``end``'s: the page
    shows months, and one cut off in the middle would read as a quiet one."""
    return start.replace(day=1), (
        end.replace(day=1) + timedelta(days=32)
    ).replace(day=1) - timedelta(days=1)


def build_calendar(
    db: Session, days: int = WINDOW_DAYS, past_days: int = PAST_DAYS, months: bool = False
) -> dict:
    """The feed from ``past_days`` back to ``days`` ahead; ``months`` widens
    it to whole calendar months at both ends."""
    today = date.today()
    start = today - timedelta(days=past_days)
    end = today + timedelta(days=days)
    if months:
        start, end = whole_months(start, end)
    txs = list(db.scalars(select(Transaction)).all())
    held = {t.upper() for t in engine.open_positions(engine.replay(txs))}
    watched = {t.upper() for t in db.scalars(select(WatchlistItem.ticker))}

    events: list[dict] = []

    def _in_window(day: date) -> bool:
        return start <= day <= end

    cached = earnings.cache(db)
    for ticker, dates in (cached.get("events") or {}).items():
        if not isinstance(dates, list):
            continue
        for raw in dates:
            try:
                day = date.fromisoformat(str(raw))
            except ValueError:
                continue
            if _in_window(day) and (ticker in held or ticker in watched):
                events.append({
                    "date": day.isoformat(),
                    "kind": "earnings",
                    "ticker": ticker,
                    "label": f"{ticker} reports",
                    "held": ticker in held,
                    "est": False,
                })

    for ticker, div in (cached.get("dividends") or {}).items():
        if not isinstance(div, dict) or ticker not in held:
            continue
        for key, label in (("ex", "ex-dividend"), ("pay", "dividend payment")):
            raw = div.get(key)
            if not raw:
                continue
            try:
                day = date.fromisoformat(str(raw))
            except ValueError:
                continue
            if _in_window(day):
                events.append({
                    "date": day.isoformat(),
                    "kind": "dividend",
                    "ticker": ticker,
                    "label": f"{ticker} {label}",
                    "held": True,
                    "est": True,  # Yahoo's fields are best-effort
                })

    for raw, label in MACRO_EVENTS:
        day = date.fromisoformat(raw)
        if _in_window(day):
            events.append({
                "date": raw,
                "kind": "macro",
                "ticker": None,
                "label": label,
                "held": False,
                "est": False,
            })

    # The advisor's own deadlines — one row per call, in the very lifecycle
    # states the scorecard shows (advice.judged_offline: trade log, order
    # book and report stream, no prices — the feed must stay instant). An
    # OPEN call sits on its act-by day worded as the action to take; a
    # resolved one sits on the day it resolved, with the outcome. Weekend
    # dates roll back to the Friday as before (2026-09-06 review, U8/E5).
    from app.services import advice  # late import: advice -> advisor -> here

    for call, judgment in advice.judged_offline(db):
        placed = _call_row(call, judgment, today)
        if placed is None:
            continue
        day, status, outcome = placed
        shown, stated = _trading_day(day)
        if not _in_window(shown):
            continue
        size = f" {call.size_hint}" if call.size_hint else ""
        level = advice.shown_level(call)  # pounds for a name quoted in pence
        anchor = f" ⚓ {level:,.2f}" if level is not None else ""
        events.append({
            "date": shown.isoformat(),
            "kind": "advisor",
            "ticker": call.ticker,
            "label": f"{call.ticker} {call.action}{size}{anchor} — {outcome}{stated}",
            "held": call.ticker in held,
            "est": False,
            # The registry fields behind the row (UI colour + link).
            "call_id": call.id,
            "action": call.action,
            "size": call.size_hint,
            "level": level,
            "status": status,
            "act_by": judgment.act_by.isoformat(),
        })

    events.sort(key=lambda e: (e["date"], e["kind"], e["ticker"] or ""))
    return {
        "window_days": days,
        "past_days": past_days,
        # The split point for past/upcoming — the SERVER's calendar day, so
        # the page never disagrees with the feed around midnight UTC.
        "today": today.isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "events": events,
    }


def earnings_detail(db: Session, ticker: str, day: str) -> dict:
    """The tap-open card for a past earnings event: whether the call
    transcript is stored and its once-written summary. DB + cache reads
    only — never spends an API call.

    The (ticker, report day) pair maps to a fiscal quarter through the
    cache's fiscal_ends; when the cache no longer knows the pair (pruned,
    or predates it), fall back to a stored transcript published on that
    day. No transcript ⇒ has_transcript False — the card says so instead
    of pretending."""
    from app.services import transcripts

    ticker = ticker.upper()
    fiscal = (earnings.cache(db).get("fiscal_ends") or {}).get(ticker, {}).get(day)
    quarter = transcripts.quarter_of(fiscal) if fiscal else None

    art = None
    if quarter is not None:
        art = db.scalars(
            select(NewsArticle).where(
                NewsArticle.ticker == ticker,
                NewsArticle.url == f"{transcripts.URL_PREFIX}{ticker}/{quarter}",
            )
        ).first()
    if art is None:
        for cand in db.scalars(
            select(NewsArticle).where(
                NewsArticle.ticker == ticker,
                NewsArticle.url.like(f"{transcripts.URL_PREFIX}%"),
            )
        ).all():
            if cand.published_at is not None and cand.published_at.date().isoformat() == day:
                art = cand
                break

    if art is None:
        return {
            "ticker": ticker,
            "date": day,
            "quarter": quarter,
            "has_transcript": False,
            "summary": None,
            "article_id": None,
            "title": None,
        }
    return {
        "ticker": ticker,
        "date": day,
        # Trust the stored row over the cache lookup — its URL carries the
        # quarter the transcript was actually fetched for.
        "quarter": art.url.rsplit("/", 1)[-1],
        "has_transcript": True,
        "summary": art.summary,
        "article_id": art.id,
        "title": art.title,
    }
