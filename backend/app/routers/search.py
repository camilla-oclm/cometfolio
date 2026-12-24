from fastapi import APIRouter, Query

from app.schemas import SymbolMatch
from app.services import symbol_search

router = APIRouter(prefix="/api/search", tags=["search"])


# A plain def: FastAPI runs it in the thread pool, so Yahoo's wait does not
# block the event loop.
@router.get("", response_model=list[SymbolMatch])
def search(q: str = Query("", max_length=200)):
    """Yahoo symbol search by company name or symbol. [] for a query under two
    characters or when Yahoo is down."""
    return symbol_search.search(q)
