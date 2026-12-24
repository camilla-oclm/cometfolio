import json
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Setting
from app.routers.settings import get_setting
from app.services import goal as goal_service

router = APIRouter(prefix="/api/goal", tags=["goal"])

# The settings the plan was split over until 2026-09-15 — the start, the
# earlier cadences, the monthly amount, the planned increases. A plan still
# stored that way reads as the same steps (goal.typed_schedule); the first
# save of the schedule clears them, so there is one source of truth.
LEGACY_SCHEDULE_KEYS = (
    "goal_plan_start",
    "goal_contribution_steps",
    "goal_monthly_contribution",
    "goal_contribution_later",
)


class ScheduleStepIn(BaseModel):
    """A step of the contribution schedule: `monthly` runs from `from`
    (YYYY-MM-DD) until the next step's day. The first step's day is the
    plan's start."""
    model_config = ConfigDict(populate_by_name=True)
    monthly: float
    from_: str = Field(alias="from")


class GoalConfigIn(BaseModel):
    target_amount: float | None = None
    # "YYYY-MM" (2026-09-14): the page then computes the contribution the
    # date needs and tracks it — since 2026-09-15 as the schedule's step in
    # force today, that step's typed amount set aside while the date stands.
    target_date: str | None = None
    # The contribution schedule (2026-09-15): steps of (from, monthly), in
    # any order — the earlier cadences, the amount in force today and the
    # planned increases in one list; the earliest day is the plan's start
    # (on or before today). [] or null clears it: the page then projects at
    # the observed pace, or at what the target date needs.
    schedule: list[ScheduleStepIn] | None = None
    expected_return_pct: float | None = None
    # Yearly inflation in percent (E5). null or omitted-then-cleared = off; a
    # typed 0 is a rate (the target is then "in today's money" at 0% a year),
    # not off. -5 to 50.
    inflation_pct: float | None = None


@router.get("")
def read_goal(db: Session = Depends(get_db)) -> dict[str, Any]:
    base = get_setting(db, "base_currency")
    return goal_service.build_goal(db, base, record=True)


@router.get("/track")
def read_track(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Plan vs actual since the plan's anchor (2026-09-14): daily actual
    wealth against the plan's path, the path drawn on past today."""
    base = get_setting(db, "base_currency")
    benchmark = (get_setting(db, "benchmark") or "SPY").strip().upper() or "SPY"
    return goal_service.plan_vs_actual(db, base, benchmark)


@router.put("")
def update_goal(payload: GoalConfigIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    if payload.target_amount is not None and payload.target_amount <= 0:
        raise HTTPException(422, "target_amount must be positive")
    if payload.expected_return_pct is not None and not (
        -20 <= payload.expected_return_pct <= 30
    ):
        raise HTTPException(422, "expected_return_pct must be between -20 and 30")
    if payload.inflation_pct is not None and not (
        goal_service.INFLATION_MIN <= payload.inflation_pct <= goal_service.INFLATION_MAX
    ):
        raise HTTPException(
            422,
            f"inflation_pct must be between {goal_service.INFLATION_MIN:g} "
            f"and {goal_service.INFLATION_MAX:g}",
        )
    if payload.target_date:
        payload.target_date = payload.target_date.strip()
        if not goal_service.MONTH_RE.fullmatch(payload.target_date):
            raise HTTPException(422, "target_date must be a month as YYYY-MM")
        if goal_service.months_until(date.today(), payload.target_date) <= 0:
            raise HTTPException(422, "target_date must be a future month")

    schedule_json: str | None = None
    if payload.schedule is not None:
        steps: list[tuple[date, float]] = []
        for step in payload.schedule:
            if step.monthly < 0:
                raise HTTPException(422, "a step's amount cannot be negative")
            try:
                day = date.fromisoformat(step.from_.strip())
            except ValueError:
                raise HTTPException(422, "a step must start on a day as YYYY-MM-DD")
            steps.append((day, float(step.monthly)))
        # Sorted here, so the form can list them in any order; one step per day.
        steps.sort(key=lambda s: s[0])
        for (a, _), (b, _) in zip(steps, steps[1:]):
            if a == b:
                raise HTTPException(422, "one step per day — two steps start on the same day")
        if steps and steps[0][0] > date.today():
            raise HTTPException(
                422, "the first step's day is the plan's start — it cannot be in the future"
            )
        schedule_json = (
            json.dumps(
                [{"from": d.isoformat(), "monthly": round(c, 2)} for d, c in steps],
                separators=(",", ":"),
            )
            if steps
            else ""
        )

    field_to_key = {
        "target_amount": "goal_target_amount",
        "target_date": "goal_target_date",
        "schedule": "goal_schedule",
        "expected_return_pct": "goal_expected_return_pct",
        "inflation_pct": goal_service.INFLATION_KEY,
    }
    for field, key in field_to_key.items():
        # Omitted -> leave unchanged; present-but-null -> clear. An empty string
        # reads back as "no value" (goal._float_setting), mirroring the settings
        # router's empty-string-clears convention, so a set goal can be cleared.
        if field not in payload.model_fields_set:
            continue
        value = getattr(payload, field)
        if field == "schedule":
            stored = schedule_json or ""
            for legacy in LEGACY_SCHEDULE_KEYS:
                old = db.get(Setting, legacy)
                if old:
                    old.value = ""
        else:
            stored = "" if value is None else str(value)
        row = db.get(Setting, key)
        if row:
            row.value = stored
        else:
            db.add(Setting(key=key, value=stored))
    # The goal remembers the currency its numbers were typed in (A8). Saving the
    # target or the plan types them again, in the base now in force; a goal
    # emptied of every figure forgets it.
    base = get_setting(db, "base_currency")
    db.flush()
    if not goal_service.goal_is_set(db):
        goal_service.set_goal_currency(db, None)
    elif {"target_amount", "schedule"} & payload.model_fields_set:
        goal_service.set_goal_currency(db, base)
    db.commit()
    return goal_service.build_goal(db, base, record=True)
