"""1-week, 1-month and year-to-date price moves for the Holdings table (F4).

Read-only over the stored closes (table price_history): this module imports
no market-data code and never reaches the network, so /api/portfolio/holdings
stays quick on a Raspberry Pi. Both ends of a move come from the store, so units and
the adjustment basis always match (a London close stored in pence is compared
with another stored in pence, never with a pound-normalised quote).

It is the *share's* price change, not the owner's return: a name bought last
week still shows its year-to-date move. The stored closes are Yahoo's adjusted
closes (splits, and usually dividends), so a dividend paid inside the window is
part of the figure. No currency effect.

A figure is None (the table shows a dash) when it would mislead:
- the latest stored close is more than MAX_GAP_DAYS calendar days old;
- no stored close lies within MAX_GAP_DAYS before the base date (a new
  listing, a short history);
- the base close is zero or missing.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import PriceBar

MAX_GAP_DAYS = 5
PERIODS = ("1w", "1m", "ytd")


def _month_earlier(d: date) -> date:
    """The same day one month earlier (the last day of that month if it is shorter)."""
    year, month = (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def base_dates(end: date) -> dict[str, date]:
    """The calendar day each move starts from, given the day of the latest close."""
    return {
        "1w": end - timedelta(days=7),
        "1m": _month_earlier(end),
        "ytd": date(end.year - 1, 12, 31),
    }


def store_floor(today: date) -> date:
    """How far back the price store must reach for the year-to-date move to
    have its base: 20 December of the year before, well ahead of the
    MAX_GAP_DAYS the base close (31 December) may be looked up behind. The
    15-minute refresh asks for closes from here even when the book started
    later (maintenance._tracked_tickers)."""
    return date(today.year - 1, 12, 20)


def _close_on_or_before(db: Session, ticker: str, day: date) -> float | None:
    """The last stored close on or before `day`, no more than MAX_GAP_DAYS earlier."""
    row = db.execute(
        select(PriceBar.close)
        .where(
            PriceBar.ticker == ticker,
            PriceBar.date <= day,
            PriceBar.date >= day - timedelta(days=MAX_GAP_DAYS),
        )
        .order_by(PriceBar.date.desc())
        .limit(1)
    ).first()
    return row[0] if row else None


def period_moves(
    db: Session, tickers: list[str], today: date | None = None
) -> dict[str, dict[str, float | None]]:
    """{ticker: {"1w": pct, "1m": pct, "ytd": pct}} in percent, None where
    the figure would mislead. A handful of indexed queries per ticker."""
    today = today or date.today()
    wanted = sorted({t.upper() for t in tickers if t})
    out: dict[str, dict[str, float | None]] = {t: dict.fromkeys(PERIODS) for t in wanted}
    if not wanted:
        return out
    latest = dict(
        db.execute(
            select(PriceBar.ticker, func.max(PriceBar.date))
            .where(PriceBar.ticker.in_(wanted))
            .group_by(PriceBar.ticker)
        ).all()
    )
    for ticker, end_day in latest.items():
        if (today - end_day).days > MAX_GAP_DAYS:
            continue  # stale store: a move to a week-old close misleads
        end_close = db.execute(
            select(PriceBar.close).where(PriceBar.ticker == ticker, PriceBar.date == end_day)
        ).scalar_one_or_none()
        if end_close is None:
            continue
        for period, day in base_dates(end_day).items():
            base = _close_on_or_before(db, ticker, day)
            if base is None or base <= 0:
                continue
            out[ticker][period] = round((end_close / base - 1) * 100, 2)
    return out
