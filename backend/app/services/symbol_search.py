"""Ticker search by company name (Yahoo's symbol search), for the ticker
fields. A read-only lookup: quotes only, no news, nothing stored.

In-process cache, keyed on the normalised query, 10 minutes for an answer and
only 30 seconds for a failure (so a short Yahoo outage is not remembered for
10 minutes). Bounded: the oldest entries go first.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

MIN_QUERY = 2
MAX_QUERY = 50
MAX_RESULTS = 8
CACHE_SECONDS = 10 * 60
FAILURE_SECONDS = 30
CACHE_MAX = 200
TIMEOUT_SECONDS = 8
PROBE = "AAPL"

# Yahoo quote types worth tracking. Options are left out (a contract is not
# a name to hold); futures stay (=F symbols quote like any other ticker).
KEEP_TYPES = {"EQUITY", "ETF", "MUTUALFUND", "INDEX", "CRYPTOCURRENCY", "CURRENCY", "FUTURE"}

# normalised query -> (expires at, results)
_cache: dict[str, tuple[float, list[dict]]] = {}


def _clean(quote: dict) -> dict | None:
    symbol = str(quote.get("symbol") or "").strip().upper()
    if not symbol:
        return None
    qtype = str(quote.get("quoteType") or quote.get("typeDisp") or "").strip().upper()
    if qtype and qtype not in KEEP_TYPES:
        return None
    name = quote.get("shortname") or quote.get("longname") or ""
    exchange = quote.get("exchDisp") or quote.get("exchange") or ""
    return {
        "symbol": symbol,
        "name": str(name).strip(),
        "exchange": str(exchange).strip(),
        "type": qtype,
    }


def _fetch(query: str) -> list[dict]:
    import yfinance as yf

    quotes = yf.Search(
        query, max_results=MAX_RESULTS * 2, news_count=0, lists_count=0,
        include_cb=False, timeout=TIMEOUT_SECONDS,
    ).quotes
    out, seen = [], set()
    for q in quotes or []:
        row = _clean(q)
        if row and row["symbol"] not in seen:
            seen.add(row["symbol"])
            out.append(row)
        if len(out) >= MAX_RESULTS:
            break
    return out


def exists(symbol: str) -> tuple[bool | None, list[dict]]:
    """Whether Yahoo lists exactly this symbol, and what it offers for the
    text instead. None when it cannot be told: Yahoo is not answering."""
    symbol = symbol.strip().upper()
    rows = search(symbol)
    if any(r["symbol"] == symbol for r in rows):
        return True, []
    # Nothing found reads like an outage: a symbol that is always there tells
    # the two apart.
    if not rows and not search(PROBE):
        return None, []
    return False, rows


def search(query: str) -> list[dict]:
    """Up to MAX_RESULTS {symbol, name, exchange, type} for a name or symbol.
    A short query makes no call; a Yahoo failure gives []."""
    q = " ".join((query or "").split())[:MAX_QUERY].strip()
    if len(q) < MIN_QUERY:
        return []
    key = q.lower()
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return [dict(r) for r in hit[1]]
    try:
        rows = _fetch(q)
        ttl = CACHE_SECONDS
    except Exception as exc:  # yfinance raises its own types on outages
        log.warning("symbol search failed (%s)", type(exc).__name__)
        rows, ttl = [], FAILURE_SECONDS
    if len(_cache) >= CACHE_MAX:
        for old in sorted(_cache, key=lambda k: _cache[k][0])[: CACHE_MAX // 4]:
            _cache.pop(old, None)
    _cache[key] = (now + ttl, rows)
    return [dict(r) for r in rows]
