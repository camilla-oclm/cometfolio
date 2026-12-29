"""The per-holding playbook (2026-09-06 review M6, WP6).

Thesis, level, catalyst and planned action lived scattered across reports,
watchlist notes and briefs. This is one line per holding, read from what
the app already stores: the adviser's current STANCE on the name (the
action word of the latest Moves bottom line's line on it, with the line),
the LEVEL that would change it (the open call's anchor, else the watchlist
row's invalidation or zone when the name is also watched), the NEXT EVENT
(the earnings cache, or the watchlist's own dated event), when the name was
LAST REVIEWED (the newest report of any lens whose bottom line names it),
and the open call's act-by. Computed on read, no LLM, no network beyond
the quote cache the holdings already read.
"""
from __future__ import annotations

import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Transaction, WatchlistItem
from app.schemas import PlaybookResponse, PlaybookRow
from app.services import advice, advisor, earnings, watchlist_zones
from app.services import portfolio as engine
from app.services.clock import local_date_of_utc

STANCES = {"buy": "add", "trim": "trim", "exit": "exit", "hold": "hold", "watch": "watch"}


def _mentions(text: str, ticker: str) -> str | None:
    """The first line of ``text`` that names ``ticker`` as a whole token."""
    pattern = re.compile(r"(?<![A-Z0-9.\-])" + re.escape(ticker) + r"(?![A-Z0-9.\-])")
    for raw in text.splitlines():
        if not pattern.search(raw):
            continue
        if raw.lstrip().startswith("|"):
            # A row of a table: its other cells, without the bars.
            cells = [c.replace("**", "").strip() for c in raw.strip().strip("|").split("|")]
            return " · ".join(c for c in cells if c and c != ticker) or ticker
        return " ".join(raw.replace("**", "").strip().lstrip("-*• ").split())
    return None


def build(db: Session, base: str, holdings: list | None = None) -> PlaybookResponse:
    txs = list(db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all())
    if holdings is None:
        holdings = engine.build_holdings(txs, base) if txs else []
    if not holdings:
        return PlaybookResponse(rows=[])
    tickers = [h.ticker for h in holdings]

    moves = advisor.last_report(db, "moves")
    stance_by: dict[str, dict] = {}
    moves_bottom = advisor._bottom_line(moves.content) if moves is not None else ""
    if moves is not None and moves_bottom:
        calls, _ = advice.parse_bottom_line(
            moves_bottom, local_date_of_utc(moves.created_at) or moves.created_at.date()
        )
        for c in calls:
            stance_by.setdefault(c["ticker"], c)

    rows_open = {
        r.ticker: r
        for r in sorted(advice.scorecard(db)[0], key=lambda r: r.created_at)
        if r.status == "open"
    }
    watched = {w.ticker: w for w in db.scalars(select(WatchlistItem)).all()}
    edates = earnings.next_earnings(db, tickers)
    reports = advisor.list_reports(db)  # newest first
    bottoms = [(r, advisor._bottom_line(r.content)) for r in reports]

    out: list[PlaybookRow] = []
    for h in holdings:
        t = h.ticker
        stance = stance_by.get(t)
        line = _mentions(moves_bottom, t) if moves_bottom else None
        call = rows_open.get(t)
        w = watched.get(t)
        level_kind = level_value = None
        if call is not None and call.level is not None:
            level_kind, level_value = "anchor", call.level
        elif w is not None and w.invalidation is not None:
            level_kind, level_value = "invalidation", w.invalidation
        elif w is not None and w.zone_low is not None and w.zone_high is not None:
            level_kind, level_value = "zone", w.zone_low
        event = event_date = None
        if (
            w is not None
            and (w.next_event or w.next_event_date)
            and not watchlist_zones.is_past(w.next_event_date)
        ):
            event, event_date = (w.next_event or "event"), w.next_event_date
        elif edates.get(t):
            event, event_date = "earnings", date.fromisoformat(edates[t])
        last_kind = last_at = None
        for r, bottom in bottoms:
            if bottom and _mentions(bottom, t):
                last_kind, last_at = r.kind, r.created_at
                break
        out.append(
            PlaybookRow(
                ticker=t,
                name=h.name or "",
                weight_pct=h.weight_pct,
                stance=STANCES.get(stance["action"]) if stance else None,
                stance_text=line or "",
                stance_report_id=moves.id if (moves is not None and (stance or line)) else None,
                stance_at=moves.created_at if (moves is not None and (stance or line)) else None,
                level_kind=level_kind,
                level=level_value,
                zone_high=w.zone_high if (w is not None and level_kind == "zone") else None,
                next_event=event,
                next_event_date=event_date,
                last_review_kind=last_kind,
                last_review_at=last_at,
                open_call_id=call.id if call is not None else None,
                open_call_action=call.action if call is not None else None,
                act_by=call.act_by if call is not None else None,
                waits_for=call.waits_for if call is not None else None,
                act_from=call.act_from if call is not None else None,
            )
        )
    return PlaybookResponse(
        rows=out,
        moves_report_id=moves.id if moves is not None else None,
        moves_at=moves.created_at if moves is not None else None,
    )
