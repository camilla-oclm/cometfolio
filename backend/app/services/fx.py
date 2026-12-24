"""Currency detection and FX conversion via Yahoo Finance pair symbols.

Each ticker has a quote currency: what Yahoo's info reports, else the value
stored the last time Yahoo reported one (table ticker_meta), else a guess
from the exchange suffix, else USD. London is never guessed into a number:
a .L listing may quote in pence, pounds or dollars, so with neither info nor
a stored value its unit is unknown (GBP_UNIT_UNKNOWN) and normalize() gives
no value for it. Values are converted into the user's base currency at
current rates for snapshots, or daily rate series for history. London prices
quoted in pence (GBp) are normalized to GBP.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import SessionLocal
from app.models import TickerMeta
from app.services import market_data

log = logging.getLogger(__name__)

SUPPORTED_BASES = ("USD", "EUR", "GBP", "CHF", "JPY", "CAD", "AUD")

# A London ticker whose unit nobody reported: Yahoo's info is missing and no
# currency is stored. normalize() labels it GBP (a label does no arithmetic,
# and the nightly keep-set needs it to keep the GBP pair) and turns every
# value into None: dividing by 100 would assume pence, not dividing would
# assume pounds, and London lists in pence, pounds and dollars alike.
GBP_UNIT_UNKNOWN = "GBP?"

# Exchange suffix -> quote currency, used when neither Yahoo's info nor a
# stored value is available.
SUFFIX_CURRENCY = {
    ".DE": "EUR", ".F": "EUR", ".PA": "EUR", ".MI": "EUR", ".AS": "EUR",
    ".BR": "EUR", ".MC": "EUR", ".LS": "EUR", ".VI": "EUR", ".HE": "EUR",
    ".IR": "EUR", ".L": GBP_UNIT_UNKNOWN, ".SW": "CHF", ".T": "JPY", ".TO": "CAD",
    ".V": "CAD", ".AX": "AUD", ".ST": "SEK", ".OL": "NOK", ".CO": "DKK",
}


def normalize(currency: str | None, value: float | None) -> tuple[str, float | None]:
    """Map sub-unit currencies to their main unit (GBp pence -> GBP).

    The one place a number in a ticker's quote unit becomes a number in the
    main unit; code that converts a price goes through here, never through
    its own check of the label. GBP_UNIT_UNKNOWN gives ("GBP", None) for any
    value: the number is unpriced, not converted on a guess."""
    if currency == GBP_UNIT_UNKNOWN:
        return "GBP", None
    ccy = (currency or "USD").strip()
    if ccy in ("GBp", "GBX"):
        return "GBP", value / 100 if value is not None else None
    return ccy.upper(), value


def ticker_currency(ticker: str, info: dict | None = None) -> str:
    """Quote currency label as Yahoo reports it (may be 'GBp').

    Yahoo's info first (fetched when ``info`` is None; pass {} to stay
    offline), then the stored value (stored_currency), then the exchange
    suffix, else USD. A London ticker with neither info nor a stored value
    returns GBP_UNIT_UNKNOWN. A currency the info carries is remembered in
    memory at once and stored by the next save_reported() (no write here:
    this runs on request threads, the maintenance thread and the sweep
    workers, often while the caller's own session holds the write lock)."""
    if info is None:
        info = market_data.get_info(ticker)
    ccy = info.get("currency")
    if ccy:
        _remember(ticker, str(ccy))
        return str(ccy)
    stored = stored_currency(ticker)
    if stored:
        return stored
    for suffix, suffix_ccy in SUFFIX_CURRENCY.items():
        if ticker.upper().endswith(suffix):
            return suffix_ccy
    return "USD"


# ---------- the stored quote currency (table ticker_meta) ----------
#
# The table is read once per process into _known. A currency Yahoo reports
# that is new or differs from the known one goes into _known and _unsaved
# at once, so this process uses it immediately; save_reported() writes
# _unsaved in one short transaction of its own, from the 15-minute
# maintenance refresh, which holds no other transaction. Readers never wait
# on a write and a write never runs inside a caller's transaction.

_lock = threading.Lock()
_known: dict[str, str] | None = None  # ticker -> currency; None until read
_unsaved: dict[str, str] = {}         # reported, not yet written
_load_failed_at = float("-inf")
LOAD_RETRY_SECONDS = 60


def _load() -> dict[str, str]:
    """The table as {ticker: currency}, read on first use. A failed read is
    logged and tried again after LOAD_RETRY_SECONDS (empty until then). The
    read runs outside the lock (a WAL reader never waits on a writer): two
    first callers may both read, and the first to finish wins."""
    global _known, _load_failed_at
    known = _known
    if known is not None:
        return known
    if time.monotonic() - _load_failed_at < LOAD_RETRY_SECONDS:
        return {}
    try:
        with SessionLocal() as db:
            rows = db.execute(select(TickerMeta.ticker, TickerMeta.currency)).all()
    except Exception:
        _load_failed_at = time.monotonic()
        log.warning("could not read the stored ticker currencies", exc_info=True)
        return {}
    with _lock:
        if _known is None:
            _known = {t.upper(): c for t, c in rows}
            _known.update(_unsaved)  # reported meanwhile: newer than the table
        return _known


def stored_currency(ticker: str) -> str | None:
    """The currency Yahoo last reported for ``ticker`` (this process or the
    table), as reported; None when there is none. No network."""
    t = ticker.upper()
    known = _load()
    with _lock:
        return _unsaved.get(t) or known.get(t)


def _remember(ticker: str, currency: str) -> None:
    t, ccy = ticker.upper(), currency.strip()
    if not ccy or t.endswith("=X"):  # FX pairs need no row
        return
    known = _load()
    with _lock:
        if (_unsaved.get(t) or known.get(t)) == ccy:
            return
        _unsaved[t] = ccy
        if _known is not None:
            _known[t] = ccy


def save_reported() -> int:
    """Write the currencies Yahoo reported since the last save (new or
    changed values only) in one short transaction of its own. For the
    maintenance refresh, which holds no other transaction; a failure is
    logged and the same rows go again next time. Returns the rows written."""
    with _lock:
        batch = dict(_unsaved)
    if not batch:
        return 0
    now = datetime.now(timezone.utc)
    stmt = sqlite_insert(TickerMeta)
    stmt = stmt.on_conflict_do_update(
        index_elements=["ticker"],
        set_={"currency": stmt.excluded.currency, "updated_at": stmt.excluded.updated_at},
    )
    try:
        with SessionLocal() as db:
            db.execute(stmt, [
                {"ticker": t, "currency": c, "updated_at": now}
                for t, c in sorted(batch.items())
            ])
            db.commit()
    except Exception:
        log.warning(
            "could not store %d ticker currencies; trying again next refresh",
            len(batch), exc_info=True,
        )
        return 0
    with _lock:
        for t, c in batch.items():
            if _unsaved.get(t) == c:
                del _unsaved[t]
    log.info("stored the quote currency of %d ticker(s)", len(batch))
    return len(batch)


def forget_stored() -> None:
    """Drop the in-memory copy, so the next read goes to the table again
    (tests: each one starts on a fresh database)."""
    global _known, _load_failed_at
    with _lock:
        _known = None
        _unsaved.clear()
        _load_failed_at = float("-inf")


def get_rate(from_ccy: str, to_ccy: str) -> float | None:
    """Current conversion rate from one currency to another (1 from = ? to)."""
    from_ccy, _ = normalize(from_ccy, None)
    to_ccy, _ = normalize(to_ccy, None)
    if from_ccy == to_ccy:
        return 1.0
    direct = market_data.get_quotes([f"{from_ccy}{to_ccy}=X"]).get(
        f"{from_ccy}{to_ccy}=X", {}
    ).get("price")
    if direct:
        return float(direct)
    inverse = market_data.get_quotes([f"{to_ccy}{from_ccy}=X"]).get(
        f"{to_ccy}{from_ccy}=X", {}
    ).get("price")
    if inverse:
        return 1.0 / float(inverse)
    return None


def get_rate_series(from_ccy: str, to_ccy: str, start: str) -> pd.Series | None:
    """Daily conversion-rate series since `start`, forward-filled."""
    from_ccy, _ = normalize(from_ccy, None)
    to_ccy, _ = normalize(to_ccy, None)
    if from_ccy == to_ccy:
        return None  # callers treat None as rate 1.0
    pair = f"{from_ccy}{to_ccy}=X"
    closes = market_data.get_close_series([pair], start=start)
    if not closes.empty and pair in closes.columns and not closes[pair].dropna().empty:
        return closes[pair].ffill()
    inverse_pair = f"{to_ccy}{from_ccy}=X"
    closes = market_data.get_close_series([inverse_pair], start=start)
    if not closes.empty and inverse_pair in closes.columns:
        series = closes[inverse_pair].ffill().dropna()
        if not series.empty:
            return 1.0 / series
    return None
