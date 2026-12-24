"""Financial-independence goal tracking.

Deposits come from the cash_flows table (imported from broker statements or
entered manually) and are converted to the base currency at current rates.
Wealth here means holdings value PLUS derived uninvested cash, so the
deposits-vs-wealth P&L equals realized + unrealized + dividends instead of
penalizing money that sits as cash. Projections compound monthly from
today's total wealth under three return scenarios (expected ± 3pp).
"""
from __future__ import annotations

import json
import math
import re
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    OUTSIDE_MONEY_KINDS,
    CashFlow,
    GoalEtaLog,
    GoalPlan,
    Setting,
    Transaction,
    TxType,
    is_outside_money,
)
from app.routers.settings import get_setting
from app.services import cash as cash_service
from app.services import fx
from app.services import other_assets
from app.services import portfolio as engine
from app.services.clock import local_date_of_utc
from app.services.quotes import display_currency

SCENARIO_SPREAD_PCT = 3.0
DAYS_PER_MONTH = 365.25 / 12
# The plan path drawn past today on the track chart: as far as the plan has
# run, three months at least, a year at most — a fixed year squeezed a young
# plan's history into a corner.
TRACK_AHEAD_MIN = 3
TRACK_AHEAD_MAX = 12
MAX_MONTHS = 480  # 40 years
MIN_MONTHS = 12
# Completed calendar months the plan-vs-actual check looks back over.
PLAN_WINDOW_MONTHS = 3

DEFAULTS = {
    "goal_target_amount": "",
    "goal_target_date": "",
    "goal_plan_start": "",
    "goal_contribution_steps": "",
    "goal_contribution_later": "",
    "goal_monthly_contribution": "",
    "goal_schedule": "",
    "goal_expected_return_pct": "7",
}

MONTH_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")

# Round marks on the way to the target (base currency): the next one above
# today's wealth and short of the target is the bar that moves within a year
# when the target's own bar is a sliver (2026-09-14).
MILESTONES = [
    10_000, 25_000, 50_000, 100_000, 250_000, 500_000, 1_000_000, 2_500_000,
    5_000_000, 10_000_000, 25_000_000, 50_000_000, 100_000_000,
]


def _float_setting(db: Session, key: str) -> float | None:
    raw = get_setting(db, key) or DEFAULTS.get(key, "")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _month_setting(db: Session, key: str) -> str | None:
    """A stored "YYYY-MM" month, or None when unset or malformed."""
    raw = (get_setting(db, key) or "").strip()
    return raw if MONTH_RE.fullmatch(raw) else None


# The currency the goal's numbers (target, monthly plan) were typed in (A8).
# A goal has no unit of its own: its figures are read in whatever the base
# currency is. The base can be switched later, so the currency is kept here,
# in a setting (no table of its own).
GOAL_CURRENCY_KEY = "goal_currency"
_GOAL_FIGURE_KEYS = (
    "goal_target_amount", "goal_schedule", "goal_target_date",
    *("goal_plan_start", "goal_contribution_steps", "goal_monthly_contribution",
      "goal_contribution_later"),
)


def goal_is_set(db: Session) -> bool:
    """True once the goal has a target, a plan or a target date."""
    return any((get_setting(db, k) or "").strip() for k in _GOAL_FIGURE_KEYS)


def set_goal_currency(db: Session, currency: str | None) -> None:
    """Store (or clear, with None) the goal's currency. Commits nothing."""
    row = db.get(Setting, GOAL_CURRENCY_KEY)
    if not currency:
        if row:
            db.delete(row)
    elif row:
        row.value = currency
    else:
        db.add(Setting(key=GOAL_CURRENCY_KEY, value=currency))


def remember_goal_currency(db: Session, base_currency: str) -> None:
    """A goal that exists but has no remembered currency (one set before this
    existed) takes the base currency in force now: its figures were typed
    in that one. Called whenever the goal is read for the page and just before
    the base changes, so the old base is never lost. Commits."""
    if goal_is_set(db) and not (get_setting(db, GOAL_CURRENCY_KEY) or "").strip():
        set_goal_currency(db, base_currency)
        db.commit()


def goal_currency_info(db: Session, base_currency: str) -> dict[str, Any]:
    """The currency the goal was set in, and whether the base has moved off it."""
    goal_ccy = (get_setting(db, GOAL_CURRENCY_KEY) or "").strip().upper() or None
    return {
        "goal": goal_ccy,
        "mismatch": bool(goal_ccy and goal_ccy != base_currency.strip().upper()),
    }


def base_currency_impact(db: Session, base_currency: str) -> list[dict[str, Any]]:
    """What a change of base currency would NOT convert: the goal's target, the
    monthly plan in force and the conduct minimum are plain numbers, read in
    the new currency as they stand. Only the ones that are set are listed."""
    items: list[dict[str, Any]] = []
    target = _float_setting(db, "goal_target_amount")
    if target:
        items.append({"key": "goal_target", "label": "The goal's target amount",
                      "value": target})
    today = date.today()
    steps = typed_schedule(db, today)
    if steps:
        started = [s for s in steps if s["from"] <= today]
        monthly = (started[-1] if started else steps[0])["monthly"]
        if monthly:
            items.append({"key": "monthly_plan", "label": "The monthly plan",
                          "value": monthly})
    raw = (get_setting(db, "conduct_min_trade_amount") or "").strip()
    try:
        minimum = float(raw) if raw else None
    except ValueError:
        minimum = None
    if minimum:
        items.append({"key": "conduct_minimum", "label": "The conduct minimum per trade",
                      "value": minimum})
    return items


def _date_setting(db: Session, key: str) -> date | None:
    """A stored "YYYY-MM-DD" day, or None when unset or malformed."""
    raw = (get_setting(db, key) or "").strip()
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _benchmark(db: Session) -> str:
    return (get_setting(db, "benchmark") or "SPY").strip().upper() or "SPY"


def first_flow_date(db: Session) -> date | None:
    """The first deposit or withdrawal on record — the plan's default start."""
    return db.scalars(
        select(CashFlow.date)
        .where(CashFlow.kind.in_(OUTSIDE_MONEY_KINDS))
        .order_by(CashFlow.date)
        .limit(1)
    ).first()


def wealth_on(
    db: Session, base_currency: str, day: date, today: date, total_wealth_today: float,
    txs: list[Transaction],
) -> float:
    """Total wealth (holdings value + cash + outside assets) at the end of
    `day`: the live figure for today, else the last stored close on or before
    the day plus the cash ledger replayed to it plus what the outside assets
    were worth then — 0 before anything happened."""
    if day >= today:
        return total_wealth_today
    value = 0.0
    if txs and min(t.date for t in txs) <= day:
        history = engine.build_history(txs, benchmark=_benchmark(db), base_currency=base_currency)
        prior = [pt for pt in history if pt.date <= day]
        if prior:
            value = prior[-1].value
    cash = cash_series(db, base_currency, [day])[0]
    return value + (cash or 0.0) + other_assets.series(db, base_currency, [day])[0]


def _start_wealth(
    db: Session, base_currency: str, day: date, today: date, total_wealth_today: float,
    txs: list[Transaction],
) -> float | None:
    """wealth_on for a plan that is already stored: None while a currency the
    book had used by then has no rate. The value history keeps such a currency
    at 1:1, good enough for a line redrawn on every read, not for a figure
    that is stored once (the first read after a base switch is exactly when
    the pair may not have come in yet)."""
    used = {display_currency(t.ticker) for t in txs if t.date <= day}
    used |= set(db.scalars(select(CashFlow.currency).where(CashFlow.date <= day)).all())
    since = (day - timedelta(days=7)).isoformat()
    for ccy in {fx.normalize(c, None)[0] for c in used} - {base_currency}:
        if fx.get_rate_series(ccy, base_currency, since) is None:
            return None
    return wealth_on(db, base_currency, day, today, total_wealth_today, txs)


# ---------- the contribution schedule (2026-09-14 evening) ----------
#
# People raise their deposits over time. One contribution applied back over
# the whole history judged the early months against a cadence that did not
# exist yet. The plan's contribution
# is a schedule: the earlier cadences, each with the day it ended, then the
# current amount from the last one. The plan's path steps through it (one
# continuous path — a change carries the plan's value on, it does not
# re-anchor at the actual, which would hide the months that fell short), the
# deposits the plan assumed by now sum over it, and the Contribution plan's
# window judges each month at the cadence in force then.
#
# Since 2026-09-15 the schedule is typed as ONE list of steps (from_day,
# monthly) in goal_schedule: the first step's day is the plan's start, the
# step in force today the plan's amount, the steps ahead the planned
# increases. The three-part form it replaced (earlier cadences "until" a
# day, the current amount, planned increases "from" a day) let the current
# amount live for a single day between an "until today" and a "from
# tomorrow" — every number on the page then carried a phantom step — and
# could not roll: an increase whose day had come was still a "later" step
# the form refused to save. contribution_steps, later_steps and
# schedule_from stay as the readers of a plan stored the old way.

def contribution_steps(db: Session) -> list[dict[str, Any]]:
    """The plan's earlier cadences, oldest first: each `monthly` amount ran
    until its `until` day (exclusive) — from the plan's start or the previous
    step's end. Empty when the plan always had one amount. Stored as JSON
    in goal_contribution_steps; a malformed entry is skipped."""
    raw = (get_setting(db, "goal_contribution_steps") or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    for item in data if isinstance(data, list) else []:
        try:
            until = date.fromisoformat(str(item["until"]))
            monthly = float(item["monthly"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"monthly": max(monthly, 0.0), "until": until})
    out.sort(key=lambda s: s["until"])
    return out


def schedule_from(
    start: date, steps: list[dict[str, Any]], current: float,
    later: list[dict[str, Any]] | None = None,
) -> list[tuple[date, float]]:
    """The plan's schedule as (from_day, monthly) steps from its start: the
    earlier cadences in order, then the current contribution from the last
    one's end, then the planned later cadences from their days. A step that
    would end on or before its own start is empty (the start moved past it)
    and skipped; so is a later step dated on or before the current one."""
    out: list[tuple[date, float]] = []
    frm = start
    for s in steps:
        until: date = s["until"]
        if until <= frm:
            continue
        out.append((frm, float(s["monthly"])))
        frm = until
    out.append((frm, float(current)))
    for s in later or []:
        day: date = s["from"]
        if day <= out[-1][0]:
            continue
        out.append((day, float(s["monthly"])))
    return out


def later_steps(db: Session) -> list[dict[str, Any]]:
    """The plan's later cadences — the planned increases — soonest first: each `monthly`
    amount runs from its `from` day, the current contribution until the
    first. Stored as JSON in goal_contribution_later; a malformed entry is
    skipped."""
    raw = (get_setting(db, "goal_contribution_later") or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    for item in data if isinstance(data, list) else []:
        try:
            day = date.fromisoformat(str(item["from"]))
            monthly = float(item["monthly"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"monthly": max(monthly, 0.0), "from": day})
    out.sort(key=lambda s: s["from"])
    return out


def typed_schedule(db: Session, default_start: date) -> list[dict[str, Any]]:
    """The contribution schedule as typed (2026-09-15): steps of `from` (a
    day) and `monthly`, in date order, the first step's day the plan's
    start. Stored as JSON in goal_schedule; a malformed step is skipped.
    A plan stored the way the form split it until 2026-09-15 — the start,
    the earlier cadences, the monthly amount, the planned increases — reads
    as the same steps until its first save rewrites it; `default_start`
    stands in for a start it never named."""
    raw = (get_setting(db, "goal_schedule") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = []
        out: list[dict[str, Any]] = []
        for item in data if isinstance(data, list) else []:
            try:
                day = date.fromisoformat(str(item["from"]))
                monthly = float(item["monthly"])
            except (KeyError, TypeError, ValueError):
                continue
            out.append({"from": day, "monthly": max(monthly, 0.0)})
        out.sort(key=lambda s: s["from"])
        return out
    monthly = _float_setting(db, "goal_monthly_contribution")
    earlier = contribution_steps(db)
    later = later_steps(db)
    if monthly is None and not earlier and not later:
        return []
    return [
        {"from": d, "monthly": c}
        for d, c in schedule_from(default_start, earlier, monthly if monthly is not None else 0.0, later)
    ]


def _in_force_index(steps: list[tuple[date, float]], day: date) -> int:
    """The index of the step in force on `day`: the last that has begun
    (the first before the plan's start)."""
    k = 0
    for i, (frm, _) in enumerate(steps):
        if frm > day:
            break
        k = i
    return k


def amount_in_force(steps: list[tuple[date, float]], day: date) -> float:
    """The cadence in force on `day`: the last step that has begun (the
    first step before the plan's start)."""
    amount = steps[0][1]
    for frm, c in steps:
        if frm > day:
            break
        amount = c
    return amount


def _projection_amounts(steps: list[tuple[date, float]], today: date, n: int) -> list[float]:
    """The plan's amount for each of the next `n` calendar months — the
    projection's months, the first being next month — stepping through the
    schedule, so a planned increase lifts the curve from its month on."""
    out: list[float] = []
    for m in range(1, n + 1):
        idx = today.year * 12 + (today.month - 1) + m
        out.append(_planned_in_month(steps, idx // 12, idx % 12 + 1))
    return out


def _project_schedule(start: float, annual_pct: float, amounts: list[float]) -> list[float]:
    """Month-end wealth series compounding monthly from `start`, one
    contribution per month — _project with the schedule's amounts."""
    i = (1 + annual_pct / 100) ** (1 / 12) - 1
    values: list[float] = []
    v = start
    for c in amounts:
        v = v * (1 + i) + c
        values.append(v)
    return values


def _with_later_steps(
    start: float, annual_pct: float, months: int, today: date,
    later: list[dict[str, Any]],
) -> tuple[float, float]:
    """What `start` and the planned later cadences come to in `months`, and
    what one unit a month from now until the first later step adds to it. That
    is 0 when the first later step covers next month already: the projection's
    months begin with it, so no month is left to add to."""
    i = (1 + annual_pct / 100) ** (1 / 12) - 1
    unit = [(today, 1.0)] + [(s["from"], 0.0) for s in later]
    fixed = [(today, 0.0)] + [(s["from"], float(s["monthly"])) for s in later]
    value = start * (1 + i) ** months
    weight = 0.0
    for m in range(1, months + 1):
        idx = today.year * 12 + (today.month - 1) + m
        y, mo = idx // 12, idx % 12 + 1
        growth = (1 + i) ** (months - m)
        value += _planned_in_month(fixed, y, mo) * growth
        weight += _planned_in_month(unit, y, mo) * growth
    return value, weight


def required_monthly_schedule(
    start: float, target: float, annual_pct: float, months: int, today: date,
    later: list[dict[str, Any]],
) -> float:
    """required_monthly with the planned later cadences fixed: the level
    amount from now until the first later step that carries `start` to
    `target` in `months`, the later steps adding their own amounts. The
    value at the date is linear in that amount (growth first, then the
    contribution, month by month, like _project), so it solves in closed
    form; 0 when the balance and the later steps get there by themselves,
    and when no month is left to add to (schedule_shortfall then says
    whether they do)."""
    value, weight = _with_later_steps(start, annual_pct, months, today, later)
    if weight <= 0:
        return 0.0
    return max((target - value) / weight, 0.0)


def schedule_shortfall(
    start: float, target: float, annual_pct: float, months: int, today: date,
    later: list[dict[str, Any]],
) -> float | None:
    """What is missing at the date when the planned steps leave no month to
    add to and don't get there by themselves: no monthly amount answers the
    question then, and 0 would read as "nothing needed" (2026-12-22 review).
    None when an amount does, or none is needed."""
    if not later:
        return None
    value, weight = _with_later_steps(start, annual_pct, months, today, later)
    missing = round(target - value, 2)
    return missing if weight <= 0 and missing > 0 else None


def _schedule_json(steps: list[tuple[date, float]]) -> str:
    return json.dumps(
        [{"from": d.isoformat(), "monthly": round(c, 2)} for d, c in steps],
        separators=(",", ":"),
    )


def schedule_of(row: GoalPlan) -> list[tuple[date, float]]:
    """A plan row's schedule; a row from before schedules ran its one
    contribution from its start."""
    if row.schedule:
        try:
            steps = [
                (date.fromisoformat(s["from"]), float(s["monthly"]))
                for s in json.loads(row.schedule)
            ]
            if steps:
                return steps
        except (KeyError, TypeError, ValueError):
            pass
    return [(row.anchored_on, row.contribution)]


def _offsets(steps: list[tuple[date, float]], origin: datetime) -> list[tuple[float, float]]:
    """(months after `origin`, monthly) per step, the first at 0 — the
    fractional-month clock plan_track and the track chart count in."""
    out: list[tuple[float, float]] = []
    for k, (frm, c) in enumerate(steps):
        at = datetime.combine(frm, time(0, 0))
        m = 0.0 if k == 0 else max((at - origin).total_seconds(), 0.0) / (DAYS_PER_MONTH * 86_400)
        out.append((m, c))
    return out


def schedule_value(
    anchor_wealth: float, offsets: list[tuple[float, float]], expected: float, months: float
) -> float:
    """Where the plan expects wealth to be `months` after its start, the
    contribution stepping through the schedule — plan_value per segment,
    each carrying the previous one's value on."""
    v = anchor_wealth
    for k, (m0, c) in enumerate(offsets):
        m1 = offsets[k + 1][0] if k + 1 < len(offsets) else months
        end = min(m1, months)
        if end > m0:
            v = plan_value(v, c, expected, end - m0)
        if months <= m1:
            break
    return v


def schedule_eta(
    anchor_wealth: float, offsets: list[tuple[float, float]], expected: float, target: float
) -> float | None:
    """Months from the plan's start until its own path reaches the target —
    the ETA the plan implies (2026-09-14 evening: the row used to carry the
    forecast from today's wealth instead, three months off once the actual
    fell behind). None when the path never gets there within MAX_MONTHS."""
    i = (1 + expected / 100) ** (1 / 12) - 1
    v = anchor_wealth
    for k, (m0, c) in enumerate(offsets):
        if v >= target:
            return m0
        m1 = offsets[k + 1][0] if k + 1 < len(offsets) else float(MAX_MONTHS)
        span = m1 - m0
        if span <= 0:
            continue
        end_v = plan_value(v, c, expected, span)
        if end_v >= target:
            # The crossing lies in this segment: the closed form solved for
            # months (the path is monotone within a segment).
            if abs(i) < 1e-12:
                need = (target - v) / c if c > 0 else 0.0
            else:
                g = (target + c / i) / (v + c / i)
                need = math.log(g) / math.log(1 + i) if g > 0 else 0.0
            return m0 + max(need, 0.0)
        v = end_v
    return None


def _crossing_month(start: date, months: float) -> str:
    """The calendar month `months` (fractional) after `start`, as YYYY-MM."""
    day = start + timedelta(days=months * DAYS_PER_MONTH)
    return f"{day.year:04d}-{day.month:02d}"


def _planned_in_month(steps: list[tuple[date, float]], year: int, month: int) -> float:
    """The plan's amount for a calendar month: the cadence in force, a
    change mid-month pro-rated by days (judged at both rates). The plan's
    start month counts its whole amount — a cadence is one monthly
    transfer and the first is due within the month (the Today panel's next
    deposit reads this) — and the months before it count nothing."""
    days = monthrange(year, month)[1]
    first, last = date(year, month, 1), date(year, month, days)
    total = 0.0
    for k, (frm, c) in enumerate(steps):
        nxt = steps[k + 1][0] if k + 1 < len(steps) else None
        if k == 0:
            frm = date(frm.year, frm.month, 1)
        lo = max(frm, first)
        hi = min(nxt - timedelta(days=1), last) if nxt is not None else last
        if hi >= lo:
            total += c * ((hi - lo).days + 1) / days
    return total


def months_until(today: date, ym: str) -> int:
    """Whole months from today's month to a "YYYY-MM" month (0 = this month)."""
    return (int(ym[:4]) * 12 + int(ym[5:7])) - (today.year * 12 + today.month)


def required_monthly(start: float, target: float, annual_pct: float, months: int) -> float:
    """The level monthly contribution that carries `start` to `target` in
    `months` at the expected return, compounding monthly exactly like
    _project (growth first, then the contribution) — the inverse of the
    ETA question (2026-09-14). 0 when the balance gets there by itself."""
    i = (1 + annual_pct / 100) ** (1 / 12) - 1
    if abs(i) < 1e-12:
        need = (target - start) / months
    else:
        growth = (1 + i) ** months
        need = (target - start * growth) * i / (growth - 1)
    return max(need, 0.0)


# ---------- inflation (stage 11, E5) ----------
#
# A yearly rate in the setting `goal_inflation_pct`; empty = off (every figure
# as before), a typed 0 = on with no rise. The target is then in TODAY's money:
# the money needed `t` months from now is target x (1 + pct)^(t/12). The rate
# compounds the way the projection compounds its return (_project): a yearly
# rate turned into a monthly one as (1 + pct)^(1/12) - 1, so t months is
# exactly (1 + pct)^(t/12). The ETA is where wealth meets that RISING target
# (a fixed point: not today's target), the required contribution is solved
# against the target inflated to the date.
INFLATION_KEY = "goal_inflation_pct"
INFLATION_MIN, INFLATION_MAX = -5.0, 50.0


def inflation_rate(db: Session) -> float | None:
    """The yearly inflation assumption in percent, or None when off (empty or
    unreadable). A set 0 is a rate, not off."""
    raw = (get_setting(db, INFLATION_KEY) or "").strip()
    if not raw:
        return None
    try:
        pct = float(raw)
    except ValueError:
        return None
    return pct if INFLATION_MIN <= pct <= INFLATION_MAX else None


def price_level(pct: float, months: float) -> float:
    """How many future money units equal one of today's after `months`."""
    return (1 + pct / 100) ** (months / 12)


def _months_to_rising_target(
    values: list[float], target: float, pct: float, contribution: float
) -> int | None:
    """_months_to_target against a target that rises with inflation: the
    first month n (month 1 = values[0]) where wealth reaches
    target x (1 + pct)^(n/12). None when it never does within the series."""
    for idx, v in enumerate(values):
        if v >= target * price_level(pct, idx + 1):
            return idx + 1
        # Shrinking with no contributions never catches a target that does
        # not fall (a negative rate lets the target fall, so no early stop).
        if pct >= 0 and idx > 0 and v < values[idx - 1] and contribution <= 0:
            return None
    return None


def _months_to(
    values: list[float], target: float, contribution: float, pct: float | None
) -> int | None:
    """The month wealth reaches `target`: a fixed one with inflation off, the
    rising one (today's money) with it on."""
    if pct is None:
        return _months_to_target(values, target, contribution)
    return _months_to_rising_target(values, target, pct, contribution)


def schedule_eta_rising(
    anchor_wealth: float, offsets: list[tuple[float, float]], expected: float,
    target: float, pct: float,
) -> float | None:
    """schedule_eta against the rising target: months from the plan's start to
    where its path first reaches target x (1 + pct)^(months/12). Found on
    whole months, then the crossing refined inside that month by bisection.
    None when it does not within MAX_MONTHS."""
    def gap(m: float) -> float:
        return schedule_value(anchor_wealth, offsets, expected, m) - target * price_level(pct, m)

    if gap(0.0) >= 0:
        return 0.0
    for m in range(1, MAX_MONTHS + 1):
        if gap(float(m)) >= 0:
            lo, hi = float(m - 1), float(m)
            for _ in range(40):
                mid = (lo + hi) / 2
                if gap(mid) >= 0:
                    hi = mid
                else:
                    lo = mid
            return hi
    return None


def _path_eta(
    anchor_wealth: float, offsets: list[tuple[float, float]], expected: float,
    target: float, pct: float | None,
) -> float | None:
    if pct is None:
        return schedule_eta(anchor_wealth, offsets, expected, target)
    return schedule_eta_rising(anchor_wealth, offsets, expected, target, pct)


def next_milestone(total_wealth: float, target: float) -> float | None:
    """The next round mark above today's wealth and short of the target;
    None when the target itself is the next mark."""
    for m in MILESTONES:
        if m > total_wealth and m < target:
            return m
    return None


def cash_flow_totals(db: Session, base_currency: str) -> dict[str, Any]:
    flows = [f for f in db.scalars(select(CashFlow)).all() if is_outside_money(f)]
    today = date.today()
    deposited = withdrawn = net = 0.0
    net_completed = 0.0  # flows dated before this month — the pace basis
    for f in flows:
        ccy, _ = fx.normalize(f.currency, None)
        if ccy == base_currency:
            rate: float | None = 1.0
        else:
            rate = fx.get_rate(ccy, base_currency)
        if rate is None:
            # No usable rate: skip rather than fabricate a 1:1 conversion, so the
            # deposit totals stay consistent with wealth (which drops the same
            # unconvertible cash) instead of skewing invested P&L both ways.
            continue
        amount = f.amount * rate
        net += amount
        if (f.date.year, f.date.month) < (today.year, today.month):
            net_completed += amount
        if amount >= 0:
            deposited += amount
        else:
            withdrawn += -amount

    first = min((f.date for f in flows), default=None)
    months = None
    avg_monthly = None
    if first is not None:
        # The average runs over COMPLETED calendar months since the first
        # flow (2026-09-14): counting the half-finished current month as a
        # whole one understated it, and it disagreed with the plan check,
        # which had always judged completed months.
        months = (today.year - first.year) * 12 + (today.month - first.month)
        avg_monthly = net_completed / months if months > 0 else None
    return {
        "count": len(flows),
        "deposited": round(deposited, 2),
        "withdrawn": round(withdrawn, 2),
        "net": round(net, 2),
        "first_date": first.isoformat() if first else None,
        # Completed months since the first flow; 0 while it is this month.
        "months_active": months,
        "avg_monthly_net": round(avg_monthly, 2) if avg_monthly is not None else None,
    }


def _rsu_vest_value(txs: list[Transaction], base_currency: str) -> float:
    """Vest value (shares x vest price) of every RSU grant, in the base
    currency. Granted stock raises wealth without a deposit, so the
    wealth-minus-deposits P&L carries it as if it were a gain; this is the
    figure that lets the page say how much of that P&L is grants. Converted
    like the cash ledger converts trade money (the ticker's quote currency at
    today's rate); an unconvertible grant is skipped, as cash_flow_totals
    skips an unconvertible deposit, rather than counted at 1:1."""
    total = 0.0
    for tx in txs:
        if tx.type != TxType.RSU:
            continue
        rate = fx.get_rate(display_currency(tx.ticker), base_currency)
        if rate is None:
            continue
        total += tx.quantity * tx.price * rate
    return total


def _project(start: float, annual_pct: float, contribution: float) -> list[float]:
    """Month-end wealth series compounding monthly from `start`."""
    i = (1 + annual_pct / 100) ** (1 / 12) - 1
    values: list[float] = []
    v = start
    for _ in range(MAX_MONTHS):
        v = v * (1 + i) + contribution
        values.append(v)
    return values


def _months_to_target(
    values: list[float], target: float, contribution: float
) -> int | None:
    for idx, v in enumerate(values):
        if v >= target:
            return idx + 1
        # Shrinking with no contributions will never get there.
        if idx > 0 and v < values[idx - 1] and contribution <= 0:
            return None
    return None


def _month_label(today: date, offset: int) -> str:
    month_index = today.month - 1 + offset
    return f"{today.year + month_index // 12}-{month_index % 12 + 1:02d}"


def _eta_entry(today: date, months: int | None) -> dict[str, Any]:
    return {
        "months": months,
        "date": _month_label(today, months) if months else None,
        "years": round(months / 12, 1) if months else None,
    }


def _monthly_net_flows(
    db: Session, base_currency: str
) -> tuple[dict[str, float], date | None]:
    """Net deposits per calendar month ("YYYY-MM"), FX-converted the same way
    as cash_flow_totals (unconvertible flows skipped), plus the first date."""
    buckets: dict[str, float] = {}
    first: date | None = None
    for f in db.scalars(select(CashFlow)).all():
        if not is_outside_money(f):
            continue
        ccy, _ = fx.normalize(f.currency, None)
        rate = 1.0 if ccy == base_currency else fx.get_rate(ccy, base_currency)
        if rate is None:
            continue
        buckets_key = f"{f.date.year:04d}-{f.date.month:02d}"
        buckets[buckets_key] = buckets.get(buckets_key, 0.0) + f.amount * rate
        if first is None or f.date < first:
            first = f.date
    return buckets, first


def _pace_ratio(
    buckets: dict[str, float], steps: list[tuple[date, float]], today: date
) -> float | None:
    """Your deposits relative to the plan (2026-09-15): the net deposits over
    the completed calendar months since the plan's start month against what
    the schedule planned for them (each month at its cadence, the start
    month whole). A plan that steps up is not judged by an average formed
    under a smaller cadence — the flat average read 68 months late under a
    plan on track — and a flat plan from the first deposit gives its average
    pace exactly. None before the first completed plan month or when the
    plan planned nothing; deposits net below zero read as none."""
    first = steps[0][0].year * 12 + steps[0][0].month - 1
    now = today.year * 12 + today.month - 1
    if first >= now:
        return None
    actual = planned = 0.0
    for idx in range(first, now):
        y, m = idx // 12, idx % 12 + 1
        actual += buckets.get(f"{y:04d}-{m:02d}", 0.0)
        planned += _planned_in_month(steps, y, m)
    if planned <= 0:
        return None
    return max(actual, 0.0) / planned


def _plan_tracking(
    db: Session,
    base_currency: str,
    monthly: float | None,
    eta_planned_months: int | None,
    today: date,
    pace: float | None,
    pace_eta_months: int | None,
    steps: list[tuple[date, float]] | None = None,
    pace_ratio: float | None = None,
    always: bool = False,
) -> dict[str, Any] | None:
    """Planned vs. actual deposit pace, and what the actual pace does to the
    ETA. Only meaningful with a plan — a typed monthly contribution, or the
    amount a target date requires (`always` keeps it at 0 a month too); the
    lookback for the banner and the catch-up is the last PLAN_WINDOW_MONTHS completed calendar months
    (clamped to the flow history and to the plan's start, so a young ledger
    or a young plan isn't judged on months it didn't exist). Each window
    month is judged at the cadence the schedule had then (`steps`, the
    plan's (from_day, monthly) steps; one step at `monthly` from the first
    flow when absent). The ETA at the actual pace is `pace_eta_months`,
    reported beside `pace` — today's cadence at your deposits relative to
    the plan (`pace_ratio`, 2026-09-15), or the average net deposit per
    completed month when no plan month can be judged; the long-run figure,
    never the window's (2026-09-14: three months extrapolated over decades
    moved the date by years on one light month)."""
    if monthly is None or (monthly <= 0 and not always):
        return None
    buckets, first = _monthly_net_flows(db, base_currency)
    this_month = buckets.get(f"{today.year:04d}-{today.month:02d}", 0.0)
    if not steps:
        steps = [(first or today, monthly)]

    window = 0
    if first is not None:
        start = steps[0][0]
        completed = min(
            (today.year * 12 + today.month) - (first.year * 12 + first.month),
            (today.year * 12 + today.month) - (start.year * 12 + start.month),
        )
        window = min(PLAN_WINDOW_MONTHS, max(completed, 0))
    this_month_planned = _planned_in_month(steps, today.year, today.month)

    out: dict[str, Any] = {
        "planned_monthly": round(monthly, 2),
        "window_months": window,
        "this_month_net": round(this_month, 2),
        # This month's amount at the cadence in force (pro-rated by days
        # around a change or the plan's start), and what is left of it.
        "this_month_planned": round(this_month_planned, 2),
        "this_month_remaining": round(max(this_month_planned - this_month, 0.0), 2),
        # The plan's average amount over the window months — the banner's
        # comparison figure; equals planned_monthly unless the cadence changed.
        "window_planned_monthly": None,
        "actual_monthly": None,
        "monthly_gap": None,
        "shortfall": None,
        "on_plan": None,
        "eta_planned": _eta_entry(today, eta_planned_months),
        "pace_monthly": round(pace, 2) if pace is not None else None,
        "pace_ratio": round(pace_ratio, 4) if pace_ratio is not None else None,
        "eta_actual": None,
        "slip_months": None,
    }
    if pace is not None:
        out["eta_actual"] = _eta_entry(today, pace_eta_months)
        if pace_eta_months is not None and eta_planned_months is not None:
            out["slip_months"] = pace_eta_months - eta_planned_months
    if window <= 0:
        return out

    idx = today.year * 12 + (today.month - 1)  # zero-based month index of today
    months = [((idx - k) // 12, (idx - k) % 12 + 1) for k in range(1, window + 1)]
    recent = sum(buckets.get(f"{y:04d}-{m:02d}", 0.0) for y, m in months)
    planned_total = sum(_planned_in_month(steps, y, m) for y, m in months)
    actual = recent / window
    planned_avg = planned_total / window
    shortfall = max(planned_total - recent, 0.0)
    out.update(
        {
            "window_planned_monthly": round(planned_avg, 2),
            "actual_monthly": round(actual, 2),
            "monthly_gap": round(planned_avg - actual, 2),
            "shortfall": round(shortfall, 2),
            "on_plan": shortfall < 0.005,
        }
    )
    return out


# ---------- the plan anchor and plan vs actual (2026-09-14) ----------

def _plan_eta(
    row: GoalPlan, steps: list[tuple[date, float]], pct: float | None = None,
    wealth: float | None = None,
) -> tuple[int | None, str | None]:
    """Whole months from the plan's start to where its path reaches the
    target, and that crossing's month — derived from the row's own terms
    (the stored columns carry the same for rows written since). `wealth`
    stands in for a start wealth stored in another currency."""
    offsets = _offsets(steps, datetime.combine(row.anchored_on, time(0, 0)))
    eta = _path_eta(
        row.wealth if wealth is None else wealth, offsets,
        row.expected_return_pct, row.target_amount, pct,
    )
    if eta is None:
        return None, None
    return math.ceil(eta - 1e-9), _crossing_month(row.anchored_on, eta)


def _plan_dict(
    row: GoalPlan, pct: float | None = None, wealth: float | None = None
) -> dict[str, Any]:
    set_on = local_date_of_utc(row.created_at)
    steps = schedule_of(row)
    wealth = row.wealth if wealth is None else wealth
    eta_months, eta_date = _plan_eta(row, steps, pct, wealth)
    return {
        "id": row.id,
        # The day the plan runs from (its start), and the day it was set.
        "anchored_on": row.anchored_on.isoformat(),
        "set_on": (set_on or row.anchored_on).isoformat(),
        "wealth": round(wealth, 2),
        # The contribution in force today (the schedule's step that has
        # begun) and the schedule itself: each step's first day and monthly
        # amount. The row's own column keeps the amount in force when set.
        "contribution": round(amount_in_force(steps, date.today()), 2),
        "schedule": [{"from": d.isoformat(), "monthly": round(c, 2)} for d, c in steps],
        "expected_return_pct": row.expected_return_pct,
        "target_amount": row.target_amount,
        "target_date": row.target_date or None,
        "plan_source": row.plan_source,
        # Where the plan's own path reaches the target, counted from its start.
        "eta_months": eta_months,
        "eta_date": eta_date,
    }


def latest_plan(db: Session) -> GoalPlan | None:
    return db.scalars(select(GoalPlan).order_by(GoalPlan.id.desc()).limit(1)).first()


# A plan row whose start wealth has to be worked out again: its currency is
# blanked, so it differs from any base currency and the page's next read does
# what it does after a switch of base.
_START_OUT_OF_DATE = ""


def outside_value_changed(db: Session, day: date) -> None:
    """An outside asset's worth changed from `day` on. When that is on or
    before the plan's start the asset belongs in the start wealth: left as it
    was, the whole asset would read as a market gain. A later day leaves the
    start alone (the change is then shown on its own line). Only marked here,
    inside the asset's own transaction: working the wealth out reads the value
    history, which may fetch closes and must not run with a write pending.
    Commits nothing."""
    row = latest_plan(db)
    if row is not None and day <= row.anchored_on:
        row.currency = _START_OUT_OF_DATE


def _plan_matches(row: GoalPlan | None, start: date, target: float, target_month: str | None,
                  expected: float, steps: list[tuple[date, float]]) -> bool:
    """The row is this plan: same start, target, date, return and schedule.
    The amount in force is not compared (2026-09-16): it is a reading of the
    schedule on a day, so a step whose day has come changed nothing — the row
    used to be replaced that morning, "last set" moving with it."""
    return (
        row is not None
        and row.anchored_on == start
        and abs(row.target_amount - target) < 0.005
        and (row.target_date or None) == (target_month or None)
        and abs(row.expected_return_pct - expected) < 1e-9
        and _schedule_json(schedule_of(row)) == _schedule_json(steps)
    )


def _same_plan(db: Session, start: date, target: float, target_month: str | None,
               expected: float, steps: list[tuple[date, float]]) -> GoalPlan | None:
    """The row this very plan (same start, same terms, same schedule)
    already has, if any — a plan flipped away and back keeps its earlier
    anchor rather than a second one, and a concurrent first read finds the
    other's."""
    for row in db.scalars(
        select(GoalPlan).where(GoalPlan.anchored_on == start).order_by(GoalPlan.id.desc())
    ).all():
        if _plan_matches(row, start, target, target_month, expected, steps):
            return row
    return None


def plan_value(anchor_wealth: float, contribution: float, expected: float, months: float) -> float:
    """Where the plan expects wealth to be `months` (fractional) after its
    anchor — the same monthly compounding as _project, closed form."""
    i = (1 + expected / 100) ** (1 / 12) - 1
    if abs(i) < 1e-12:
        return anchor_wealth + contribution * months
    growth = (1 + i) ** months
    return anchor_wealth * growth + contribution * (growth - 1) / i


def _planned_by_month(
    steps: list[tuple[date, float]], anchored_on: date, today: date,
    before_start: float, this_month: float,
) -> list[tuple[date, float]]:
    """The deposits the plan counts on by today, as (the day it counts from,
    amount), by calendar months like the Contribution plan's check (2026-12-22
    review): a monthly transfer may come on any day of its month, so a month
    is due once it is over, and the running one counts what came in, up to its
    amount. An amount accrued day by day read a plan kept to the letter as
    behind on most days of every month. `before_start` is what came in during
    the start month up to the start day: it is in the start wealth, so the
    start month asks for the rest of its amount only."""
    out: list[tuple[date, float]] = []
    first = anchored_on.year * 12 + anchored_on.month - 1
    now = today.year * 12 + today.month - 1
    for idx in range(first, now + 1):
        y, m = idx // 12, idx % 12 + 1
        due = _planned_in_month(steps, y, m)
        if idx == first:
            due = max(due - max(before_start, 0.0), 0.0)
        if idx == now:
            due = min(due, max(this_month, 0.0))
        out.append((today if idx == now else date(y, m, monthrange(y, m)[1]), due))
    return out


def plan_track(
    today: date,
    anchored_on: date,
    anchor_wealth: float,
    contribution: float,
    expected: float,
    actual: float,
    deposits_since: float,
    steps: list[tuple[date, float]] | None = None,
    outside_change: float = 0.0,
    before_start: float = 0.0,
    this_month: float = 0.0,
) -> dict[str, Any]:
    """Plan vs actual as of today: what the plan expected by now against the
    wealth there is, the gap split into the deposits you did or didn't make
    (against the plan's contribution — `steps`, its schedule, one step at
    `contribution` from the start when absent) and the rest, which is the
    market — returns, FX, grants. `outside_change` is how much the outside
    assets (and debts) moved since the anchor: wealth that is neither a
    deposit nor a return, so it is taken out of the market part.
    The plan's deposits count by calendar months (_planned_by_month, with
    `before_start` and `this_month`, your deposits since the start in the
    running month), each earning from the end of its month: a deposit made
    earlier can only put you ahead. The chart's line (schedule_value) spreads
    them over the days instead, so it stays continuous."""
    deposits = _planned_by_month(
        steps or [(anchored_on, contribution)], anchored_on, today, before_start, this_month,
    )
    months = max((today - anchored_on).days, 0) / DAYS_PER_MONTH

    def grown(amount: float, since: date) -> float:
        return plan_value(amount, 0.0, expected, (today - since).days / DAYS_PER_MONTH)

    planned_now = plan_value(anchor_wealth, 0.0, expected, months) + sum(
        grown(amount, day) for day, amount in deposits
    )
    planned_deposits = sum(amount for _, amount in deposits)
    gap = actual - planned_now
    deposit_gap = deposits_since - planned_deposits
    return {
        "months_elapsed": round(months, 2),
        "planned_now": round(planned_now, 2),
        "actual": round(actual, 2),
        "gap": round(gap, 2),
        "gap_pct": round(gap / planned_now * 100, 2) if planned_now else None,
        "planned_deposits": round(planned_deposits, 2),
        "deposits_since": round(deposits_since, 2),
        "deposit_gap": round(deposit_gap, 2),
        "return_gap": round(gap - deposit_gap - outside_change, 2),
        "outside_change": round(outside_change, 2),
    }


def _deposits_since(
    db: Session, base_currency: str, since: date, until: date | None = None
) -> float:
    """Net flows dated after `since` (and on or before `until`), at today's
    rates like cash_flow_totals."""
    total = 0.0
    for f in db.scalars(select(CashFlow).where(CashFlow.date > since)).all():
        if until is not None and f.date > until:
            continue
        if not is_outside_money(f):
            continue
        ccy, _ = fx.normalize(f.currency, None)
        rate = 1.0 if ccy == base_currency else fx.get_rate(ccy, base_currency)
        if rate is None:
            continue
        total += f.amount * rate
    return total


def cash_series(db: Session, base_currency: str, dates: list[date]) -> list[float | None]:
    """Uninvested cash in the base currency on each date — the cash ledger
    (deposits, trade money, dividends) replayed by date, each currency at
    that day's rate. None on a day a currency can't be converted. Without a
    recorded flow the cash is not counted, on past days as today (build_goal's
    `has_flows`): the trades alone would read as a debt of what they cost."""
    events: list[tuple[date, str, float]] = []
    flows = list(db.scalars(select(CashFlow)).all())
    if not flows:
        return [0.0] * len(dates)
    for f in flows:
        ccy, _ = fx.normalize(f.currency, None)
        events.append((f.date, ccy, f.amount))
    txs = list(db.scalars(select(Transaction)).all())
    ccy_of = {t: display_currency(t) for t in {x.ticker for x in txs}}
    for x in txs:
        ccy, _ = fx.normalize(ccy_of[x.ticker], None)
        if x.type == TxType.BUY:
            events.append((x.date, ccy, -(x.quantity * x.price + x.fees)))
        elif x.type == TxType.SELL:
            events.append((x.date, ccy, x.quantity * x.price - x.fees))
        elif x.type == TxType.DIVIDEND:
            events.append((x.date, ccy, x.price))
    events.sort(key=lambda e: e[0])
    if not dates:
        return []
    start = (min(dates[0], events[0][0]) - timedelta(days=7)).isoformat() if events else dates[0].isoformat()
    rates: dict[str, Any] = {}
    balances: dict[str, float] = {}
    out: list[float | None] = []
    idx = 0
    for d in dates:
        while idx < len(events) and events[idx][0] <= d:
            _, ccy, amount = events[idx]
            balances[ccy] = balances.get(ccy, 0.0) + amount
            idx += 1
        total = 0.0
        ok = True
        for ccy, bal in balances.items():
            if ccy == base_currency:
                total += bal
                continue
            if ccy not in rates:
                rates[ccy] = fx.get_rate_series(ccy, base_currency, start)
            series = rates[ccy]
            rate = None
            if series is not None and not series.dropna().empty:
                upto = series.loc[series.index <= pd.Timestamp(d)].dropna()
                rate = float(upto.iloc[-1]) if not upto.empty else float(series.dropna().iloc[0])
            if rate is None:
                rate = fx.get_rate(ccy, base_currency)
            if rate is None:
                ok = False
                break
            total += bal * rate
        out.append(round(total, 2) if ok else None)
    return out


def plan_vs_actual(db: Session, base_currency: str, benchmark: str) -> dict[str, Any]:
    """The track chart's series: total wealth (holdings value + cash + outside assets) over
    the whole value history, with the plan's path from the moment the plan
    was set — the anchor itself, each day's close after it, the live wealth
    now, and the path drawn on past today. `plan` is null before the anchor,
    `actual` null after now. Points carry a local datetime so the anchor and
    "now" sit at their real hour on a time axis even on the day the plan was
    set (a day-one chart showed no actual line at all: one point is no line).
    Empty without a plan."""
    plan = latest_plan(db)
    if plan is None:
        return {"plan": None, "points": []}
    txs = list(db.scalars(select(Transaction)).all())
    history = engine.build_history(
        txs, benchmark=benchmark, base_currency=base_currency,
        cash_flows=list(db.scalars(select(CashFlow)).all()),
    ) if txs else []
    today = date.today()
    now = datetime.now().replace(second=0, microsecond=0)
    # The live wealth now — the figure the page's tiles show.
    summary = engine.build_summary(txs, base_currency=base_currency) if txs else None
    cash_report = cash_service.build_cash_positions(db, base_currency)
    actual_now = (summary.total_value if summary else 0.0) + (
        (cash_report.total_base or 0.0) if cash_report.has_flows else 0.0
    ) + other_assets.total_today(db, base_currency)
    # The page asks for the goal and for this chart at once, so after a switch
    # of base currency (or a change to an outside asset's worth at the start)
    # the start wealth may not be stored again yet: worked out here too,
    # stored by the goal's read alone.
    start_wealth: float | None = plan.wealth
    if plan.currency != base_currency:
        start_wealth = _start_wealth(db, base_currency, plan.anchored_on, today, actual_now, txs)
        if start_wealth is None:
            return {"plan": None, "points": []}

    # The plan's start at its real hour when it started the day it was set
    # (created_at is a naive UTC stamp); midnight of its start day otherwise.
    created = plan.created_at.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    anchored_at = (
        created.replace(second=0, microsecond=0)
        if created.date() == plan.anchored_on
        else datetime.combine(plan.anchored_on, time(0, 0))
    )

    def months_at(when: datetime) -> float:
        return max((when - anchored_at).total_seconds(), 0.0) / (DAYS_PER_MONTH * 86_400)

    offsets = _offsets(schedule_of(plan), anchored_at)

    def at(months: float) -> float:
        return round(schedule_value(start_wealth, offsets, plan.expected_return_pct, months), 2)

    # Every day's close, stamped at the end of its day; the plan from the anchor on.
    dates = [pt.date for pt in history if pt.date <= today]
    values = {pt.date: pt.value for pt in history}
    points: list[dict[str, Any]] = []
    # The outside assets step the line on each new value (E4): nothing before
    # an asset's first value, its latest value from that day on, at that
    # day's rate like the cash beside it.
    outside = other_assets.series(db, base_currency, dates)
    for d, c, o in zip(dates, cash_series(db, base_currency, dates), outside):
        when = datetime.combine(d, time(23, 59))
        points.append({
            "date": when.isoformat(timespec="minutes"),
            "actual": round(values[d] + c + o, 2) if c is not None else None,
            "plan": at(months_at(when)) if when > anchored_at else None,
        })
    points.append({
        "date": anchored_at.isoformat(timespec="minutes"),
        "actual": round(start_wealth, 2),
        "plan": round(start_wealth, 2),
    })
    if now >= anchored_at:
        points.append({
            "date": now.isoformat(timespec="minutes"),
            "actual": round(actual_now, 2),
            "plan": at(months_at(now)),
        })
    elapsed = (today - plan.anchored_on).days / DAYS_PER_MONTH
    ahead = int(min(max(round(elapsed), TRACK_AHEAD_MIN), TRACK_AHEAD_MAX))
    for k in range(1, ahead + 1):
        d = today + timedelta(days=round(k * DAYS_PER_MONTH))
        points.append({
            "date": d.isoformat(),
            "actual": None,
            "plan": at(months_at(datetime.combine(d, time(0, 0)))),
        })
    points.sort(key=lambda pt: pt["date"])
    return {"plan": _plan_dict(plan, inflation_rate(db), start_wealth), "points": points}


def _log_from_payload(db: Session, payload: dict[str, Any], today: date) -> bool:
    """One goal_eta_log row per calendar month from a built payload; False
    when the month already has one or there is nothing to log."""
    if not payload.get("config", {}).get("target_amount"):
        return False
    month = f"{today.year:04d}-{today.month:02d}"
    if db.get(GoalEtaLog, month) is not None:
        return False
    pt = payload.get("plan_tracking") or {}
    eta_plan = payload.get("eta", {}).get("expected") or {}
    eta_pace = pt.get("eta_actual") or {}
    db.add(GoalEtaLog(
        month=month,
        logged_on=today,
        currency=payload["base_currency"],
        wealth=payload["total_wealth"],
        target_amount=payload["config"]["target_amount"],
        planned_monthly=pt.get("planned_monthly"),
        pace_monthly=pt.get("pace_monthly") if pt else payload["cash_flows"]["avg_monthly_net"],
        eta_plan_months=eta_plan.get("months"),
        eta_plan_date=eta_plan.get("date"),
        eta_pace_months=eta_pace.get("months"),
        eta_pace_date=eta_pace.get("date"),
    ))
    db.commit()
    return True


def log_eta(db: Session, base_currency: str) -> bool:
    """The daily maintenance hook: log this month's forecast once."""
    return _log_from_payload(db, build_goal(db, base_currency), date.today())


def _eta_log_rows(db: Session) -> list[dict[str, Any]]:
    rows = db.scalars(select(GoalEtaLog).order_by(GoalEtaLog.month)).all()
    return [
        {
            "month": r.month,
            "logged_on": r.logged_on.isoformat(),
            # A month logged before a switch of base currency stays in its own.
            "currency": r.currency,
            "wealth": round(r.wealth, 2),
            "target_amount": r.target_amount,
            "planned_monthly": r.planned_monthly,
            "pace_monthly": r.pace_monthly,
            "eta_plan_months": r.eta_plan_months,
            "eta_plan_date": r.eta_plan_date,
            "eta_pace_months": r.eta_pace_months,
            "eta_pace_date": r.eta_pace_date,
        }
        for r in rows
    ]


def build_goal(
    db: Session, base_currency: str, record: bool = False, include_outside: bool = True
) -> dict[str, Any]:
    """The Goal page's payload. `record` (the page's own reads and writes)
    anchors the plan when it is new or changed and logs the month's forecast
    once; an advisor read never writes. `include_outside=False` leaves the
    assets and debts outside the broker out of the wealth (the advisor's
    daily report reads the Goal this way: decision 5 keeps it broker-only)."""
    if record:
        remember_goal_currency(db, base_currency)
    target = _float_setting(db, "goal_target_amount")
    expected = _float_setting(db, "goal_expected_return_pct")
    if expected is None:
        expected = 7.0
    target_month = _month_setting(db, "goal_target_date")
    today = date.today()
    # The schedule as typed (2026-09-15): steps of (from_day, monthly), the
    # first step's day the plan's start (the first deposit unless a step says
    # otherwise; never ahead of today), so the plan and the actual overlap. The step in force today is the
    # plan's amount; the steps ahead are the planned increases.
    default_start = min(_date_setting(db, "goal_plan_start") or first_flow_date(db) or today, today)
    rows = typed_schedule(db, default_start)
    start = min(rows[0]["from"], today) if rows else default_start
    later = [r for r in rows if r["from"] > today]

    txs = list(db.scalars(select(Transaction)).all())
    summary = engine.build_summary(txs, base_currency=base_currency) if txs else None
    current_value = summary.total_value if summary else 0.0
    flows = cash_flow_totals(db, base_currency)

    # Uninvested cash joins the wealth total when it can be derived (flows
    # recorded and FX known); otherwise fall back to holdings only.
    cash_report = cash_service.build_cash_positions(db, base_currency)
    cash_total = cash_report.total_base if cash_report.has_flows else None
    broker_wealth = current_value + (cash_total or 0.0)
    outside = (
        other_assets.totals(db, base_currency)
        if include_outside
        else {"total": 0.0, "count": 0, "assets": [], "unconverted": []}
    )
    # The unrounded signed total (debts negative): wealth = broker + outside.
    outside_total = other_assets.total_today(db, base_currency) if include_outside else 0.0
    total_wealth = broker_wealth + outside_total
    infl = inflation_rate(db)
    has_target = bool(target and target > 0)
    reached = has_target and total_wealth >= target

    # The inverse question (2026-09-14): a target date instead of a monthly
    # amount — the contribution the date needs from today's wealth.
    required = None
    if has_target and target_month:
        n = months_until(today, target_month)
        if n > 0:
            # Rounded UP to the cent, so the plan lands on the date rather than
            # a month after it (a cent short misses the target at month n).
            # With inflation set, the money needed on that date is the target
            # inflated to it, not today's figure.
            goal_at_date = target * price_level(infl, n) if infl is not None else target
            need = (
                required_monthly_schedule(total_wealth, goal_at_date, expected, n, today, later)
                if later
                else required_monthly(total_wealth, goal_at_date, expected, n)
            )
            missing = schedule_shortfall(total_wealth, goal_at_date, expected, n, today, later)
            required = {
                "date": target_month,
                "months": n,
                # null when no amount gets there: `shortfall` says what is missing.
                "monthly": math.ceil(round(need * 100, 6)) / 100 if missing is None else None,
            }
            if missing is not None:
                required["shortfall"] = missing
            if infl is not None:
                required["target_at_date"] = round(goal_at_date, 2)

    # The plan the page projects and tracks: the typed schedule, its step in
    # force today replaced by what the target date requires in date mode (a
    # date with no steps is one step from the start at that amount), else
    # the observed savings rate. A date the steps don't reach sets no amount:
    # the typed one stays the plan.
    schedule: list[tuple[date, float]] | None
    out_of_reach = required is not None and required["monthly"] is None
    if required is not None and not out_of_reach:
        plan_source = "target_date"
        schedule = [(r["from"], r["monthly"]) for r in rows] or [(start, 0.0)]
        k = _in_force_index(schedule, today)
        schedule[k] = (schedule[k][0], required["monthly"])
    elif rows:
        plan_source = "monthly"
        schedule = [(r["from"], r["monthly"]) for r in rows]
    else:
        plan_source = "observed"
        schedule = None
    # The amount in force today — the last step that has begun — is what
    # the checks and the digest call the plan.
    in_force = amount_in_force(schedule, today) if schedule is not None else None
    contribution = in_force if in_force is not None else (flows["avg_monthly_net"] or 0.0)
    contribution = max(contribution, 0.0)

    # Your pace (2026-09-15): relative to the plan — the net deposits over
    # the completed months since the plan's start against what the schedule
    # planned for them — so a plan that steps up is not judged by an average
    # formed under a smaller cadence (the flat average pace read 68 months
    # late under a plan on track). The pace curve, its ETA, the timeline
    # slip and the milestone's date run the schedule at that ratio; the
    # figure shown is today's cadence at it. A flat plan from the first
    # deposit gives the average pace exactly; without a plan, or before a
    # completed plan month, the average pace itself.
    pace_avg = flows["avg_monthly_net"]
    pace_ratio = (
        _pace_ratio(_monthly_net_flows(db, base_currency)[0], schedule, today)
        if schedule is not None
        else None
    )
    pace_monthly: float | None = (
        (in_force or 0.0) * pace_ratio if pace_ratio is not None else pace_avg
    )

    payload: dict[str, Any] = {
        "base_currency": base_currency,
        # The currency the goal was set in, and whether the base has moved off
        # it (A8): the page shows a banner on a mismatch.
        "currency": goal_currency_info(db, base_currency),
        "config": {
            "target_amount": target,
            "target_date": target_month,
            # The schedule as typed (2026-09-15): steps of (from, monthly)
            # in date order, the first step's day the plan's start; [] without
            # a plan. In date mode the step in force today is computed, not
            # typed — its stored amount is what the plan falls back to when
            # the date is cleared.
            "schedule": [
                {"from": r["from"].isoformat(), "monthly": r["monthly"]} for r in rows
            ],
            "expected_return_pct": expected,
            # Only when set (E5): with no rate the payload is what it was.
            **({"inflation_pct": infl} if infl is not None else {}),
        },
        # The effective start: the first step's day, else the first deposit,
        # else today.
        "plan_start": start.isoformat(),
        # The plan's schedule from that start: each step's first day and
        # monthly amount (the step in force at the target date's amount in
        # date mode); null without a plan.
        "schedule": (
            [{"from": d.isoformat(), "monthly": round(c, 2)} for d, c in schedule]
            if schedule is not None
            else None
        ),
        "current_value": round(current_value, 2),
        "cash_total": round(cash_total, 2) if cash_total is not None else None,
        "total_wealth": round(total_wealth, 2),
        # Total wealth in its parts (E4): the broker's holdings + cash, and
        # the assets and debts outside it (the signed total; debts negative,
        # names left out for want of an FX rate listed). total_wealth is
        # their sum; the Dashboard and the advisor stay on the broker's part.
        "broker_wealth": round(broker_wealth, 2),
        "outside": outside,
        "unpriced_count": summary.unpriced_count if summary else 0,
        # Deposits against the BROKER's wealth: an outside asset is not a gain.
        "invested_pnl": round(broker_wealth - flows["net"], 2)
        if flows["count"] else None,
        # Part of invested_pnl that is granted stock, not market gains.
        "rsu_vest_value": round(_rsu_vest_value(txs, base_currency), 2),
        "cash_flows": flows,
        "assumed_monthly_contribution": round(contribution, 2),
        "plan_source": plan_source,
        # Your pace (2026-09-15): today's cadence at your deposits relative
        # to the plan (`ratio`, over the completed months since its start),
        # or the average net deposit per completed month when there is no
        # plan month to judge (ratio null); null without a completed month.
        "pace": (
            {
                "monthly": round(pace_monthly, 2),
                "ratio": round(pace_ratio, 4) if pace_ratio is not None else None,
            }
            if pace_monthly is not None
            else None
        ),
        "required": required,
        "progress_pct": round(total_wealth / target * 100, 2) if has_target else None,
        # Total wealth at or above the target (2026-09-14): the ETA reads
        # "reached" instead of the projection's first month.
        "reached": reached,
        # The book's own money-weighted return (the Dashboard's XIRR), to
        # read beside the assumed rate; None when unpriced or held under a day.
        "realized_return": (
            {
                "pct": round(summary.xirr_pct, 2),
                "annualized": summary.xirr_annualized,
                "since": summary.xirr_since.isoformat() if summary.xirr_since else None,
            }
            if summary and summary.xirr_pct is not None
            else None
        ),
        "projections": [],
        "eta": {},
        "milestone": None,
        "plan_tracking": None,
        # The plan as it stood when set and plan vs actual against it
        # (2026-09-14; one row, replaced on change); the monthly forecast log.
        "plan": None,
        "track": None,
        "eta_log": _eta_log_rows(db),
    }

    if not has_target:
        return payload

    scenarios = {
        "conservative": expected - SCENARIO_SPREAD_PCT,
        "expected": expected,
        "optimistic": expected + SCENARIO_SPREAD_PCT,
    }
    # The contribution per projected month steps through the schedule: a
    # planned increase lifts the curves from its month on.
    amounts = (
        _projection_amounts(schedule, today, MAX_MONTHS)
        if schedule is not None
        else [contribution] * MAX_MONTHS
    )
    top = max(amounts) if amounts else 0.0
    series = {
        name: _project_schedule(total_wealth, r, amounts) for name, r in scenarios.items()
    }
    eta_months = {
        name: _months_to(vals, target, top, infl)
        for name, vals in series.items()
    }
    # The curve at your pace (2026-09-14; relative to the plan since
    # 2026-09-15), beside the planned one — the gap the plan panel describes
    # in words: the schedule's amounts at the pace ratio, else the flat
    # average pace.
    pace_amounts: list[float] | None = None
    if pace_ratio is not None:
        pace_amounts = [a * pace_ratio for a in amounts]
    elif pace_avg is not None:
        pace_amounts = [max(pace_avg, 0.0)] * MAX_MONTHS
    pace_top = max(pace_amounts) if pace_amounts else 0.0
    pace_series: list[float] | None = None
    pace_eta: int | None = None
    if pace_amounts is not None:
        pace_series = _project_schedule(total_wealth, expected, pace_amounts)
        pace_eta = _months_to(pace_series, target, pace_top, infl)

    # The chart runs to the plan's arrival (+6 months); the pace curve runs
    # off its edge when slower — its own date is stated in the text, and
    # stretching the axis to it flattened the plan's path against the
    # optimistic tail.
    # The forecast from actuals (2026-09-14): your average pace at the
    # book's own annualized money-weighted return — only once a year of
    # priced history makes that rate a rate rather than a cumulative move.
    realized_series: list[float] | None = None
    realized_eta: int | None = None
    rr = payload["realized_return"]
    if rr is not None and rr["annualized"] and pace_amounts is not None:
        realized_series = _project_schedule(total_wealth, rr["pct"], pace_amounts)
        realized_eta = _months_to(realized_series, target, pace_top, infl)

    horizon = eta_months.get("expected") or eta_months.get("optimistic") or MAX_MONTHS
    horizon = min(max(horizon + 6, MIN_MONTHS), MAX_MONTHS)

    payload["projections"] = [
        {
            "month": _month_label(today, m + 1),
            "conservative": round(series["conservative"][m], 2),
            "expected": round(series["expected"][m], 2),
            "optimistic": round(series["optimistic"][m], 2),
            "pace": round(pace_series[m], 2) if pace_series is not None else None,
            "realized": round(realized_series[m], 2) if realized_series is not None else None,
            # With inflation set (E5): the target in that month's money, and
            # the factor that turns that month's nominal figure into today's
            # money (the page's real / nominal switch multiplies by it).
            **(
                {
                    "target": round(target * price_level(infl, m + 1), 2),
                    "deflator": round(1 / price_level(infl, m + 1), 6),
                }
                if infl is not None
                else {}
            ),
        }
        for m in range(horizon)
    ]
    payload["eta"] = {
        name: _eta_entry(today, months) for name, months in eta_months.items()
    }
    if infl is not None:
        # The target is in today's money; this is what it comes to at the
        # ETA. None when the rising target is not reached within MAX_MONTHS.
        n_eta = eta_months.get("expected")
        payload["inflation"] = {
            "rate_pct": infl,
            "target_today": target,
            "eta_months": n_eta,
            "years_to_eta": round(n_eta / 12, 1) if n_eta else None,
            "target_at_eta": round(target * price_level(infl, n_eta), 2) if n_eta else None,
            "horizon_months": MAX_MONTHS,
        }
    if realized_series is not None:
        payload["eta"]["realized"] = _eta_entry(today, realized_eta)

    # The next round mark: dated at the plan's pace and at yours.
    if not reached:
        mark = next_milestone(total_wealth, target)
        amount = mark if mark is not None else target
        payload["milestone"] = {
            "amount": amount,
            "is_target": mark is None,
            "progress_pct": round(total_wealth / amount * 100, 2),
            "eta_plan": _eta_entry(
                today, _months_to(series["expected"], amount, top, infl)
            ),
            "eta_pace": (
                _eta_entry(today, _months_to(pace_series, amount, pace_top, infl))
                if pace_series is not None
                else None
            ),
            "pace_monthly": round(pace_monthly, 2) if pace_monthly is not None else None,
            "pace_ratio": round(pace_ratio, 4) if pace_ratio is not None else None,
        }

    payload["plan_tracking"] = _plan_tracking(
        db,
        base_currency,
        in_force,
        eta_months["expected"],
        today,
        pace_monthly,
        pace_eta,
        steps=schedule,
        pace_ratio=pace_ratio,
        # In date mode the form leaves the step in force blank (stored as 0):
        # out of reach, the deposits are still judged against the plan.
        always=out_of_reach,
    )

    # The anchor: the plan as it stood when set. A recorded read anchors a
    # new or changed plan; any read measures against the anchor when it is
    # still the plan in force. ONE row: a changed plan replaces it, and a recorded read prunes
    # whatever other rows are left.
    row = latest_plan(db)
    if schedule is not None and in_force is not None and max(c for _, c in schedule) > 0:
        if not _plan_matches(row, start, target, target_month, expected, schedule):
            same = _same_plan(db, start, target, target_month, expected, schedule)
            if same is not None:
                row = same
            elif record:
                wealth_at_start = wealth_on(db, base_currency, start, today, total_wealth, txs)
                # The ETA the plan implies: where its own path from the
                # start reaches the target (not the forecast from today).
                eta = _path_eta(
                    wealth_at_start,
                    _offsets(schedule, datetime.combine(start, time(0, 0))),
                    expected,
                    target,
                    infl,
                )
                row = GoalPlan(
                    anchored_on=start,
                    currency=base_currency,
                    wealth=wealth_at_start,
                    contribution=in_force,
                    schedule=_schedule_json(schedule),
                    expected_return_pct=expected,
                    target_amount=target,
                    target_date=target_month or "",
                    plan_source=plan_source,
                    eta_months=math.ceil(eta - 1e-9) if eta is not None else None,
                    eta_date=_crossing_month(start, eta) if eta is not None else None,
                )
                for old in db.scalars(select(GoalPlan)).all():
                    db.delete(old)
                db.add(row)
                try:
                    db.commit()
                except IntegrityError:
                    # A concurrent first read anchored this plan first.
                    db.rollback()
                    row = _same_plan(db, start, target, target_month, expected, schedule)
        if _plan_matches(row, start, target, target_month, expected, schedule):
            if record:
                stale = [r for r in db.scalars(select(GoalPlan)).all() if r.id != row.id]
                if stale:
                    for r in stale:
                        db.delete(r)
                    db.commit()
                if row.currency != base_currency:
                    # The base currency was switched under the plan, or an
                    # outside asset's worth at its start changed: the same
                    # plan, its start wealth worked out again (its other
                    # figures are plain numbers, read as typed).
                    wealth = _start_wealth(db, base_currency, row.anchored_on, today, total_wealth, txs)
                    if wealth is not None:
                        row.wealth, row.currency = wealth, base_currency
                        row.eta_months, row.eta_date = _plan_eta(row, schedule_of(row), infl)
                        db.commit()
            # A start wealth in another currency, or out of date, measures
            # nothing: no figures until the page's own read has worked it out.
            if row.currency == base_currency:
                payload["plan"] = _plan_dict(row, infl)
                payload["track"] = plan_track(
                    today,
                    row.anchored_on,
                    row.wealth,
                    row.contribution,
                    row.expected_return_pct,
                    total_wealth,
                    _deposits_since(db, base_currency, row.anchored_on),
                    steps=schedule_of(row),
                    # Outside assets moving is neither a deposit nor a return.
                    outside_change=outside_total
                    - other_assets.series(db, base_currency, [row.anchored_on])[0],
                    before_start=_deposits_since(
                        db, base_currency,
                        row.anchored_on.replace(day=1) - timedelta(days=1), row.anchored_on,
                    ),
                    this_month=_deposits_since(
                        db, base_currency,
                        max(today.replace(day=1) - timedelta(days=1), row.anchored_on),
                        date(today.year, today.month, monthrange(today.year, today.month)[1]),
                    ),
                )
    if record:
        _log_from_payload(db, payload, today)
        payload["eta_log"] = _eta_log_rows(db)
    return payload
