from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services import market_data, technicals
from app.services.quotes import close_state, quote_state

router = APIRouter(prefix="/api/analysis", tags=["analysis"])

VALID_PERIODS = ("1mo", "3mo", "6mo", "1y", "2y", "5y", "max")


@router.get("/{ticker}")
def analyze(ticker: str, period: str = Query("1y")) -> dict[str, Any]:
    if period not in VALID_PERIODS:
        raise HTTPException(422, f"period must be one of {VALID_PERIODS}")
    t = ticker.upper()
    payload = technicals.analyze(t, period=period)
    if not payload["candles"]:
        raise HTTPException(404, f"No price data found for '{t}'")
    # Live quote for the signal-summary header — same cached source and
    # pence normalization as the watchlist, so the numbers agree app-wide.
    quote = market_data.get_quotes([t]).get(t, {})
    info = market_data.get_info(t)
    ccy, price, day_pct = quote_state(t, quote, info)
    last_close, session = close_state(t, quote, info)
    payload["quote"] = {
        "currency": ccy,
        "price": price,
        "day_change_pct": day_pct,
        "close": last_close,
        "session": session,
    }
    return payload
