"""The yearly tax summary (stage 12, E2): GET /api/portfolio/tax.

A working aid to check against the broker's statement. Read-only and
offline: every rate comes from the stored FX closes. See services/tax.py.
"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import TaxReport
from app.services import tax
from app.services.fx import SUPPORTED_BASES
from app.services.tax_lots import METHODS

router = APIRouter(prefix="/api/portfolio", tags=["tax"])

MIN_YEAR = 1970


@router.get("/tax", response_model=TaxReport)
def tax_report(
    year: int | None = None,
    method: str | None = None,
    currency: str | None = None,
    fmt: str = Query("json", alias="format"),
    db: Session = Depends(get_db),
):
    """Every sale of ``year`` (date, ticker, quantity, proceeds, cost, gain,
    days held; per lot on first-in-first-out), the dividends per ticker, the
    interest and rewards, the trade fees and the totals, in ``currency``.
    ``method`` (average | fifo) and ``currency`` override the saved settings
    (tax_method, tax_currency); ``year`` defaults to the latest year with a
    sale, a dividend, interest or a reward. ``format=csv`` gives every table
    as one CSV file. A year with nothing in it gives empty tables."""
    today = date.today()
    if year is not None and not MIN_YEAR <= year <= today.year:
        raise HTTPException(422, f"year must be from {MIN_YEAR} to {today.year}")
    if method is not None:
        method = method.strip().lower()
        if method not in METHODS:
            raise HTTPException(422, f"method must be one of {list(METHODS)}")
    if currency is not None:
        currency = currency.strip().upper()
        if currency not in SUPPORTED_BASES:
            raise HTTPException(422, f"currency must be one of {list(SUPPORTED_BASES)}")
    fmt = fmt.strip().lower()
    if fmt not in ("json", "csv"):
        raise HTTPException(422, "format must be json or csv")
    report = tax.build_report(db, year=year, method=method, currency=currency, today=today)
    if fmt == "csv":
        return PlainTextResponse(
            tax.report_csv(report),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{tax.csv_filename(report)}"'
            },
        )
    return report
