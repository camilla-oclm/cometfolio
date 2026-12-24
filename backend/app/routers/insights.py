from typing import Any

from fastapi import APIRouter, HTTPException

from app.services import insights

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("/{ticker}")
def get_insights(ticker: str) -> dict[str, Any]:
    payload = insights.full_insights(ticker.upper())
    f = payload["fundamentals"]
    # yfinance returns an empty-ish dict for unknown tickers
    if not f.get("sector") and not f.get("market_cap") and not payload["news"]:
        raise HTTPException(404, f"No data found for '{ticker.upper()}'")
    return payload
