"""Display-level quote helpers shared by alerts, watchlist and portfolio.

The user-visible state of a live quote (GBp pence normalized to GBP), a
ticker's display currency, and the signed distance from the current price to
a user-set level. Composes fx; imported by routers, services and the digest
builders — never the other way round.
"""
from __future__ import annotations

import math
from datetime import date

from app.services import fx


def display_currency(ticker: str, info: dict | None = None) -> str:
    """Currency label the user sees for a ticker (GBp/GBX pence -> GBP).
    A label only: a London ticker whose unit is unknown labels as GBP."""
    return fx.normalize(fx.ticker_currency(ticker, info), None)[0]


def day_reference_price(
    session: str | None, close: float | None, price: float | None
) -> float | None:
    """The print a row's day change is measured TO (against prev_close).
    Live, that is the price; on a closed session it is the last completed
    close, so the figure is that session's official move — otherwise a
    weekend showed Friday's after-hours print against Thursday's close.
    Shared by quote_state (the rows' %) and the summary (the Today card's
    amount) so the two cannot disagree."""
    if session == "closed" and close is not None:
        return close
    return price


def quote_state(
    ticker: str, quote: dict, info: dict | None = None
) -> tuple[str, float | None, float | None]:
    """(currency, price, day_change_pct) from a raw market_data quote, with
    pence normalized, so thresholds and targets compare in the currency the
    user actually sees. The day change follows day_reference_price: the
    live print, or the official close once the session is closed. A London
    ticker whose unit is unknown (no info, no stored currency; see
    fx.ticker_currency) reads ("GBP", None, None): unpriced."""
    label = fx.ticker_currency(ticker, info)
    ccy, price = fx.normalize(label, quote.get("price"))
    _, prev = fx.normalize(label, quote.get("prev_close"))
    _, ref = fx.normalize(
        label, day_reference_price(quote.get("session"), quote.get("close"), quote.get("price"))
    )
    day_pct = (ref / prev - 1) * 100 if ref and prev else None
    return ccy, price, day_pct


def extended_state(quote: dict) -> str | None:
    """"pre" | "post" when the quote's price is an extended-hours print —
    EVEN a stale one (a weekend still shows Friday's after-hours print),
    unlike `session`, which reads "closed" once the print is stale because
    the order logic depends on it. None for a regular-session print, no
    print, or a print equal to the close (no extended move to flag)."""
    label = quote.get("print_session")
    price, close = quote.get("price"), quote.get("close")
    if label not in ("pre", "post") or price is None:
        return None
    # Yahoo's daily closes arrive float32-noisy (703.28 comes back as
    # 703.280029296875) while the print is a decimal, so exact equality
    # never holds; 1e-6 relative sits far above that noise (float32 rounds
    # at 6e-8) and far below one tick, so it reads only the same print.
    if close is not None and math.isclose(price, close, rel_tol=1e-6):
        return None
    return label


def close_state(
    ticker: str, quote: dict, info: dict | None = None
) -> tuple[float | None, str | None]:
    """(last completed official close, market session) from a raw
    market_data quote, pence-normalized like quote_state. session is
    "pre" | "regular" | "post" | "closed" | None; during pre/post the
    quote's price IS the extended print, so consumers need no extra field
    — price vs close is the extended-hours move. Older cache entries and
    test stubs may lack the keys entirely: both read as None. The close is
    None too when a London ticker's unit is unknown, like quote_state."""
    label = fx.ticker_currency(ticker, info)
    _, close = fx.normalize(label, quote.get("close"))
    return close, quote.get("session")


def session_asof(quote: dict) -> date | None:
    """Exchange-local date of the quote's latest print — the calendar day
    `session` refers to. None for older cache entries and test stubs that
    lack the key, and for daily-only quotes (no session either)."""
    v = quote.get("session_date")
    if not v:
        return None
    try:
        return date.fromisoformat(v) if isinstance(v, str) else v
    except ValueError:
        return None


def pct_to_level(level: float | None, price: float | None) -> float | None:
    """Signed % move from the current price to a user-set level (target or
    alert threshold): positive means the level sits above the price. None
    when either side is missing — absence of data is not a distance."""
    if not level or not price:
        return None
    return (level / price - 1) * 100
