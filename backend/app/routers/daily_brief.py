from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import DailyBriefOut, DailyBriefResponse
from app.services import daily_brief, llm_gate, llm_providers

router = APIRouter(prefix="/api/daily-brief", tags=["daily-brief"])


@router.get("", response_model=DailyBriefResponse)
def get_brief(
    day: date | None = Query(None, alias="date"),
    db: Session = Depends(get_db),
):
    """The latest stored brief (or a specific day's via ?date=), readable
    with the integration off, plus the history's dates."""
    brief = daily_brief.by_date(db, day) if day else daily_brief.latest(db)
    llm_enabled, llm_ready = llm_providers.llm_status(db)
    return DailyBriefResponse(
        brief=brief,
        dates=daily_brief.dates(db),
        llm_enabled=llm_enabled,
        llm_ready=llm_ready,
    )


@router.post("", response_model=DailyBriefOut)
def generate_brief(db: Session = Depends(get_db)):
    """Write (or rewrite) today's brief — one cheap LLM call over stored
    material. Always generates: an explicit press wins even when the One
    Button would have skipped (today's brief already written)."""
    try:
        with llm_gate.busy("the daily brief"):
            return daily_brief.generate(db)
    except llm_gate.GateBusy as exc:
        raise HTTPException(409, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
