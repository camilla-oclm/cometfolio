"""The broker's free-trade allowance as a counter (2026-09-06 review, U6).

Some brokers give a number of commission-free trades per month. A mandate that
says so in words leaves the lenses reasoning about a budget that nothing
counts. Two settings
define the allowance — how many free trades a period holds and the day of
the month it renews on — and this module turns the trade log and the order
book into one line: used, resting, free, renews on. DB-local and instant;
absent entirely when no budget is set (the INVESTOR POLICY idiom: never hand
the model an empty section).
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import OpenOrder, Transaction, TxType
from app.routers.settings import get_setting
from app.schemas import TradeSlots

BUDGET_KEY = "trade_slots_per_month"
RESET_DAY_KEY = "trade_slots_reset_day"
DEFAULT_RESET_DAY = 1
MAX_RESET_DAY = 28  # every month has one


def budget(db: Session) -> int:
    """The free trades per period, 0 = no budget set (feature off)."""
    raw = get_setting(db, BUDGET_KEY).strip()
    try:
        return max(int(raw), 0) if raw else 0
    except ValueError:
        return 0


def reset_day(db: Session) -> int:
    raw = get_setting(db, RESET_DAY_KEY).strip()
    try:
        day = int(raw) if raw else DEFAULT_RESET_DAY
    except ValueError:
        day = DEFAULT_RESET_DAY
    return min(max(day, 1), MAX_RESET_DAY)


def period(today: date, day: int) -> tuple[date, date]:
    """[start, renews_on) — the allowance period containing ``today`` when
    the allowance renews on the ``day``-th of each month (1..28)."""
    day = min(max(day, 1), MAX_RESET_DAY)
    start = today.replace(day=day)
    if today < start:
        first = start.replace(day=1) - timedelta(days=1)  # last day of the previous month
        start = first.replace(day=day)
    nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=day)  # next month, same day
    return start, nxt


def usage(db: Session, today: date | None = None) -> TradeSlots | None:
    """The counter, or None when no budget is set."""
    total = budget(db)
    if total <= 0:
        return None
    today = today or date.today()
    start, renews = period(today, reset_day(db))
    used = db.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(
            Transaction.type.in_((TxType.BUY, TxType.SELL)),
            Transaction.date >= start,
            Transaction.date < renews,
        )
    ) or 0
    resting = db.scalar(
        select(func.count()).select_from(OpenOrder).where(OpenOrder.status == "open")
    ) or 0
    return TradeSlots(
        budget=total,
        used=used,
        resting=resting,
        remaining=max(total - used - resting, 0),
        period_start=start,
        renews_on=renews,
    )


def digest_lines(db: Session) -> list[str]:
    """The TRADE SLOTS digest section body — [] when no budget is set."""
    slots = usage(db)
    if slots is None:
        return []
    line = (
        f"{slots.used} of {slots.budget} free trades used this period "
        f"(since {slots.period_start.isoformat()}; the allowance renews "
        f"{slots.renews_on.isoformat()})"
    )
    if slots.resting:
        line += (
            f"; {slots.resting} resting order{'s' if slots.resting != 1 else ''} "
            f"would use {'one' if slots.resting == 1 else 'as many'} more on filling"
        )
    line += f" -> {slots.remaining} free slot{'s' if slots.remaining != 1 else ''} left"
    if slots.remaining == 0:
        line += " (every further trade this period costs commission)"
    return [
        "",
        "TRADE SLOTS (the broker's commission-free allowance, counted by the tracker)",
        line,
    ]
