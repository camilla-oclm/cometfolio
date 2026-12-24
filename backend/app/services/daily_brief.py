"""The daily brief: one short LLM-written digest for the Dashboard — the
broad market tape plus the sectors the investor owns, in plain prose and
deliberately NOT ticker-by-ticker (the per-ticker story lives in News and
the advisor lenses). The framing follows the local clock (morning digest /
midday update / evening wrap), so a rewrite at 19:46 doesn't call itself
"morning" — and the local calendar: on a Saturday or Sunday there is no
session to narrate, so the brief becomes a weekend wrap of the week's tape.

The composer is deterministic and DB-local: the stored MARKET narrative
(mood + macro headlines, shared with discovery's planner), the day's
value-weighted sector moves from the cached quotes (sector-level only —
the same holdings pass the sector grouping already makes), the last-48h
stored headlines of held tickers grouped by their sector with the
portfolio's sector weights, and one line quoting the latest advisor
report's bottom line — the connective tissue between the app's features.
One cheap chat call (news-scope model at think="low") writes ~250 words
from that pack. One brief per calendar day: regenerating replaces today's
row, history is kept. Explicit spend only — the One Button's brief step
skips when today's brief exists, and background maintenance never writes
one.
"""
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DailyBrief, NewsArticle, Transaction
from app.routers.settings import get_setting
from app.services import advisor, discovery, llm_providers, market_data, news
from app.services import portfolio as engine
from app.services import risk as risk_service
from app.services.clock import local_date_of_utc
from app.services.quotes import day_reference_price, session_asof

log = logging.getLogger(__name__)

BRIEF_MAX_TOKENS = 2_500
BRIEF_WINDOW_HOURS = 48
BRIEF_HEADLINES_PER_SECTOR = 5

BRIEF_SYSTEM = (
    "You write a private investor's short {daypart} digest from stored "
    "market material. Begin with the exact heading '## {heading}'. Open "
    "with the broad tape — the market mood and macro narrative, and when a "
    "TODAY'S TAPE or LAST SESSION'S TAPE block is present weave its sector "
    "moves into that opening, each under the day its line names (a move of an "
    "earlier date is never today's) — then what matters right now for each sector the "
    "investor owns, weighted by their exposure, in plain language. The "
    "story is told at SECTOR level: never structure anything around "
    "individual stocks or tickers; a company name may appear only as "
    "incidental color inside a sector's story. Quote figures as given, "
    "never recompute them. Where a sector's material is thin or stale, say "
    "so in passing rather than padding. Roughly 250 words of flowing "
    "markdown prose, at most a couple of short ## headings, and end with a "
    "single line beginning 'Watch today:' naming the one thing most worth "
    "watching. No disclaimers."
)

# The digest's framing follows the local clock — the heading is handed to
# the model verbatim so the title can't drift from the actual time of day.
_DAYPART_HEADINGS = {
    "morning": "Morning digest",
    "midday": "Midday update",
    "evening": "Evening wrap",
    "weekend": "Weekend wrap",
}

# Appended to the system prompt on Saturday/Sunday: the tape block still
# carries day moves (the last session's official ones, per the quote layer's
# closed-session rule), and without this the model narrated Friday's moves
# as "today's" and told the reader what to watch in a session that isn't
# happening.
_WEEKEND_NOTE = (
    " It is the weekend: there is no market session today, and the day-move "
    "figures in the tape block are the LAST session's (Friday's) — say so, and "
    "never present them as today's trading. Write a wrap of the week's tape "
    "instead — how the week went for the broad market and for each sector "
    "the investor owns, and what it sets up for the sectors held — and make "
    "the closing line begin 'Watch next week:' rather than 'Watch today:'."
)


def _daypart(hour: int) -> str:
    if hour < 12:
        return "morning"
    if hour < 17:
        return "midday"
    return "evening"


def _framing(now: datetime) -> str:
    """The brief's framing key for the local moment: the clock's daypart on
    a weekday, "weekend" on Saturday/Sunday (no session to narrate)."""
    if now.weekday() >= 5:
        return "weekend"
    return _daypart(now.hour)


def today_exists(db: Session) -> bool:
    """Whether a brief has already been written for today. (The One Button
    skips by AGE, not mere existence — see orchestrator.BRIEF_REFRESH_HOURS;
    the Dashboard button always regenerates.)"""
    return (
        db.scalars(
            select(DailyBrief.id).where(DailyBrief.date == date.today()).limit(1)
        ).first()
        is not None
    )


def latest(db: Session) -> DailyBrief | None:
    return db.scalars(
        select(DailyBrief).order_by(DailyBrief.date.desc()).limit(1)
    ).first()


def by_date(db: Session, day: date) -> DailyBrief | None:
    return db.scalars(select(DailyBrief).where(DailyBrief.date == day)).first()


def dates(db: Session) -> list[date]:
    """Days with a stored brief, newest first — the history the card offers."""
    return list(db.scalars(select(DailyBrief.date).order_by(DailyBrief.date.desc())))


def _tape_when(days: set[date], today: date) -> str:
    """Which day a tape line's move belongs to: "today", "on 2026-12-21", or
    both when a line mixes a market that is trading with one that has not
    opened yet."""
    earlier = " and ".join(d.isoformat() for d in sorted(days) if d < today)
    if not earlier:
        return "today"
    if any(d >= today for d in days):
        return f"(today for some names, {earlier} for the rest)"
    return f"on {earlier}"


def compose(db: Session) -> str:
    """The deterministic input pack for the brief. DB + cached market data
    only (the day's sector moves read the same quote cache the holdings
    pass already uses — no extra fetch); raises ProviderError when there is
    no stored news at all to write from (the brief interprets stored
    material, it never searches)."""
    today = date.today()
    lines: list[str] = [f"DAILY BRIEF INPUT — {today.isoformat()}", ""]

    narrative = discovery.market_narrative(db)
    market_articles = news.list_articles(db, news.MARKET_TICKER)
    lines += narrative

    base = get_setting(db, "base_currency").strip().upper() or "USD"
    txs = list(
        db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all()
    )
    sector_lines: list[str] = []
    tape_lines: list[str] = []
    tape_head = "TODAY'S TAPE ("
    tape_session_note = ""
    any_sector_news = False
    if txs:
        holdings = engine.build_holdings(txs, base)
        risk = risk_service.build_risk(txs, base)
        by_sector: dict[str, list] = {}
        for h in holdings:
            by_sector.setdefault(h.sector or "Other", []).append(h.ticker)
        weights = {s["label"]: s["pct"] for s in risk["sectors"]}

        # The day's tape, value-weighted and sector-level like everything
        # else here — so an evening rewrite on a big day can acknowledge
        # what actually moved instead of narrating stale calm. Weighted as
        # build_summary weighs the Dashboard's day change: by the value
        # before the move (+20% and -20% on equal positions is flat, not
        # +4%). Before the open and on a holiday the quotes still carry the
        # last session's move, so each line names the day it belongs to.
        quotes = market_data.get_quotes([h.ticker for h in holdings])
        sector_move: dict[str, list[float]] = {}
        sector_days: dict[str, set[date]] = {}
        for h in holdings:
            if not h.market_value or not h.last_price or h.day_change_pct is None:
                continue
            if h.day_change_pct <= -100:
                continue
            ref = day_reference_price(h.session, h.last_close, h.last_price)
            value = h.market_value * ref / h.last_price
            label = h.sector or "Other"
            acc = sector_move.setdefault(label, [0.0, 0.0])
            acc[0] += value * 100 / (100 + h.day_change_pct)
            acc[1] += value * h.day_change_pct / (100 + h.day_change_pct)
            sector_days.setdefault(label, set()).add(
                session_asof(quotes.get(h.ticker) or {}) or today
            )
        # An early-morning or late-evening tape includes extended-hours
        # prints (the quote layer labels them) — say so, or the model
        # narrates a pre-market move as a regular session.
        sessions = {h.session for h in holdings}
        if "pre" in sessions:
            tape_session_note = " — some moves are live pre-market prints"
        elif "post" in sessions:
            tape_session_note = " — some moves include after-hours prints"
        if sector_move:
            days = set().union(*sector_days.values())
            if max(days) < today:
                named = f"{max(days):%A} {max(days).isoformat()}" if len(days) == 1 else "earlier days"
                tape_head = f"LAST SESSION'S TAPE ({named}, not today: "
            # The Dashboard's own figure, so the two cannot disagree.
            book = engine.build_summary(txs, base).day_change_pct
            tape_lines.append(f"- Whole book: {book:+.1f}% {_tape_when(days, today)}")
            for label, (prev, change) in sorted(
                sector_move.items(), key=lambda kv: kv[1][0], reverse=True
            ):
                pct = weights.get(label)
                tape_lines.append(
                    f"- {label}"
                    + (f" ({pct:.1f}%)" if pct else "")
                    + f": {change / prev * 100:+.1f}% {_tape_when(sector_days[label], today)}"
                )

        cutoff = datetime.now(timezone.utc) - timedelta(hours=BRIEF_WINDOW_HOURS)
        for label in sorted(by_sector, key=lambda s: weights.get(s) or 0, reverse=True):
            pct = weights.get(label)
            head = f"- {label}" + (f" ({pct:.1f}% of holdings)" if pct else "")
            fresh: list[NewsArticle] = []
            for ticker in by_sector[label]:
                fresh += [
                    a
                    for a in news.list_articles(db, ticker)
                    if a.fetched_at
                    and advisor._naive_utc(a.fetched_at)
                    >= advisor._naive_utc(cutoff)
                ]
            fresh.sort(key=lambda a: a.fetched_at, reverse=True)
            seen_titles: set[str] = set()
            subs: list[str] = []
            for a in fresh:
                title = (a.title or a.url).strip()
                if title in seen_titles:
                    continue
                seen_titles.add(title)
                subs.append(f"  * {title}" + (f" [{a.sentiment}]" if a.sentiment else ""))
                if len(subs) >= BRIEF_HEADLINES_PER_SECTOR:
                    break
            if subs:
                any_sector_news = True
                sector_lines += [head] + subs
            else:
                sector_lines.append(
                    head + ": no stored news in the last "
                    f"{BRIEF_WINDOW_HOURS}h"
                )
    if tape_lines:
        lines += [
            "",
            f"{tape_head}value-weighted day moves of the owned sectors, "
            f"from cached quotes — quote as given{tape_session_note}):",
        ] + tape_lines
    if sector_lines:
        lines += [
            "",
            "OWNED SECTORS (by portfolio weight; last "
            f"{BRIEF_WINDOW_HOURS}h of stored headlines per sector)",
        ] + sector_lines

    if not market_articles and not any_sector_news:
        raise llm_providers.ProviderError(
            "No stored market or holdings news to write from — run a news "
            "sweep first."
        )

    prev = db.scalars(
        select(advisor.AdvisorReport).order_by(advisor.AdvisorReport.id.desc()).limit(1)
    ).first()
    if prev is not None:
        bottom = advisor._bottom_line(prev.content)
        if bottom:
            lines += [
                "",
                "THE ADVISER'S LATEST STANDING VIEW "
                f"({prev.kind}, {local_date_of_utc(prev.created_at).isoformat()}):",
                bottom[:600],
            ]
    return "\n".join(lines)


def generate(db: Session) -> DailyBrief:
    """Write (or rewrite) today's brief: compose the pack, one cheap chat
    call, store one row per day. Raises ProviderError when the integration
    is off, there is nothing to write from, or the model answers empty
    twice."""
    llm_providers.require_llm(db)
    model, _think = news.llm_config(db)
    prompt = compose(db)
    part = _framing(datetime.now())  # local clock: the server's own time zone
    heading = f"{_DAYPART_HEADINGS[part]} — {date.today():%-d %B %Y}"
    system = BRIEF_SYSTEM.format(daypart=part, heading=heading)
    if part == "weekend":
        system += _WEEKEND_NOTE

    # think="low" on purpose: this is a summary of pre-digested material,
    # not analysis — the depth lives in the deep dives it quotes. The retry
    # drops thinking entirely (the diagnosed trace-eats-budget failure).
    content = ""
    for think in ("low", False):
        answer = llm_providers.chat(
            db,
            model,
            system,
            prompt,
            max_tokens=BRIEF_MAX_TOKENS,
            think=think,
            timeout=180.0,
        )
        content = news.strip_think(answer).strip()
        if content:
            break
        log.warning("daily brief: empty answer from %s (think=%r)", model, think)
    if not content:
        raise llm_providers.ProviderError(
            "The model returned an empty brief twice in a row — try again."
        )

    today = date.today()
    row = by_date(db, today)
    if row is None:
        row = DailyBrief(date=today, model=model, content=content)
        db.add(row)
    else:  # same-day regenerate replaces — one brief per day
        row.model = model
        row.content = content
        row.created_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(row)
    return row
