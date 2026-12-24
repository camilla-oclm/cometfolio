from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Transaction, WatchlistItem
from app.schemas import SymbolCheck, SymbolMatch
from app.services import market_data, symbol_search

router = APIRouter(prefix="/api/search", tags=["search"])


# A plain def: FastAPI runs it in the thread pool, so Yahoo's wait does not
# block the event loop.
@router.get("", response_model=list[SymbolMatch])
def search(q: str = Query("", max_length=200)):
    """Yahoo symbol search by company name or symbol. [] for a query under two
    characters or when Yahoo is down."""
    return symbol_search.search(q)


@router.get("/check", response_model=SymbolCheck)
def check(ticker: str = Query(min_length=1, max_length=20), db: Session = Depends(get_db)):
    """Is this a symbol the app can price? Asked before a trade is saved: a
    company name ("APPLE") used to be stored as a ticker nobody quotes, worth
    nothing. A name already in the book or on the watchlist is taken as it is;
    ``known`` is null when Yahoo cannot be asked."""
    t = ticker.strip().upper()
    for column in (Transaction.ticker, WatchlistItem.ticker):
        if db.scalar(select(column).where(column == t).limit(1)) is not None:
            return SymbolCheck(ticker=t, known=True)
    known, offers = symbol_search.exists(t)
    # Nothing at all found: the quote decides. (With other names found the
    # symbol is not one, and a quote for it takes Yahoo several seconds.)
    if known is False and not offers and (market_data.get_quotes([t]).get(t) or {}).get("price") is not None:
        known = True
    # A share or a fund was meant, not a contract on it.
    offers = [o for o in offers if o["type"] not in ("FUTURE", "CURRENCY", "INDEX")]
    return SymbolCheck(ticker=t, known=known, suggestions=[] if known else offers[:3])
