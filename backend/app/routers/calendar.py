from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.services import calendar as calendar_service

router = APIRouter(prefix="/api/calendar", tags=["calendar"])


@router.get("")
def get_calendar(db: Session = Depends(get_db)):
    """The Calendar tab's event feed: earnings (Alpha Vantage cache),
    dividends (Yahoo best-effort, est-flagged), macro release dates (static
    official schedules) and the advisor's own deadlines — reaching
    past_days back as well as window_days forward, widened to whole months
    (start, end) for the page's month grid. DB + cache reads only — always
    instant."""
    return calendar_service.build_calendar(db, months=True)


@router.get("/earnings/{ticker}/{day}")
def earnings_detail(ticker: str, day: str, db: Session = Depends(get_db)):
    """The tap-open card behind a past earnings event: the stored call
    transcript's summary (or an honest has_transcript=False). DB + cache
    reads only — never spends an Alpha Vantage or LLM call."""
    try:
        date.fromisoformat(day)
    except ValueError:
        raise HTTPException(status_code=422, detail="day must be YYYY-MM-DD")
    return calendar_service.earnings_detail(db, ticker, day)
