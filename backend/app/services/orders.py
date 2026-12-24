"""Open-order bookkeeping: resting broker orders the app can see.

Orders are recorded by hand (Revolut has no API) and live a manual
lifecycle — open → filled | cancelled — with one assist: when a transaction
lands for a ticker+side that had exactly ONE open order on its date, that
order is auto-marked filled and linked. Read-time enrichment (last price, distance
to the trigger, crossed flag) is shared by the UI rows and the advisor
digest; nothing here spends LLM or web quota.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import OpenOrder, TxType
from app.services import market_data
from app.services.quotes import close_state, quote_state, session_asof

SIDES = ("BUY", "SELL")
ORDER_TYPES = ("limit", "stop", "market")
STATUSES = ("open", "filled", "cancelled")

# How long a ✓-filled order stays eligible for late transaction linking.
# The two orders of operations converge within days; older filled-unlinked
# rows (CSV-imported fills keep no link by design) must not become attach
# magnets for unrelated same-ticker trades months later.
LATE_LINK_WINDOW_DAYS = 14


def _naive_utc(dt: datetime) -> datetime:
    """SQLite hands back naive UTC; fresh in-session objects may be aware."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def open_orders(db: Session) -> list[OpenOrder]:
    """Resting orders, oldest placed first."""
    return list(
        db.scalars(
            select(OpenOrder)
            .where(OpenOrder.status == "open")
            .order_by(OpenOrder.placed_at, OpenOrder.id)
        )
    )


def crossed(
    order: OpenOrder,
    price: float | None,
    session: str | None = None,
    session_date: date | None = None,
) -> bool:
    """Has the market traded through the order's trigger? A limit fills on
    the favourable side (buy below, sell above); a stop triggers on the
    unfavourable one. A market order has no trigger — it executes at the
    first trading moment AFTER placement, so it counts as done only when a
    session provably followed the placement day: "regular" means the market
    is trading right now (a market order executes immediately, whenever it
    was placed); a fresh "post" print proves today's open ran, which covers
    orders placed on an earlier day — placed today it could postdate the
    close and fill at TOMORROW's open, so we stay quiet. The badge may run
    hours late, never early; overnight/weekend fetches read "closed" (see
    _session_and_close) and claim nothing. True means the broker has likely
    acted — the row is probably stale and worth reconciling."""
    if price is None:
        return False
    if order.order_type == "market":
        if session == "regular":
            return True
        if session == "post" and session_date is not None:
            return order.placed_at < session_date
        return False
    if not order.limit_price:
        return False
    if order.order_type == "limit":
        return price <= order.limit_price if order.side == "BUY" else price >= order.limit_price
    return price >= order.limit_price if order.side == "BUY" else price <= order.limit_price


def unlink_fill(db: Session, tx_id: int) -> int:
    """The transaction is going away, or is no longer this order's fill:
    reopen every order it filled (unlink, status open, resolution cleared).
    An order cancelled since only loses the link: it stays cancelled. Returns
    the number of orders reopened. Mutates the session; the caller owns the
    commit."""
    reopened = 0
    for order in db.scalars(select(OpenOrder).where(OpenOrder.filled_transaction_id == tx_id)):
        order.filled_transaction_id = None
        if order.status == "filled":
            order.status = "open"
            order.resolved_at = None
            reopened += 1
    return reopened


def note_fill(
    db: Session,
    ticker: str,
    tx_type: TxType,
    tx_id: int | None = None,
    order_id: int | None = None,
    traded_on: date | None = None,
) -> bool:
    """A transaction just landed: if exactly ONE open order matches its
    ticker+side, mark it filled and link the transaction. If none is open
    but exactly one RECENTLY-filled order sits UNLINKED (the user tapped ✓
    before recording — the other order of operations), attach the
    transaction to it so both paths converge on the same linked state.
    Recency (LATE_LINK_WINDOW_DAYS since the ✓) keeps old filled-unlinked
    rows from claiming unrelated same-ticker trades months later — a false
    link fakes provenance and shifts the scorecard's fill day. Ambiguous
    cases (several candidates) are left for the user to resolve by hand.
    An order placed after ``traded_on`` (the trade's date) is no candidate:
    an old trade recorded or imported today cannot have filled it. Only an
    order the caller names is linked whatever its date.
    Mutates the session; the caller owns the commit."""
    side = {TxType.BUY: "BUY", TxType.SELL: "SELL"}.get(tx_type)
    if side is None:
        return False
    if order_id is not None:
        # The caller named the order (the ✓ flow): link exactly that one,
        # whatever else rests on the ticker. A hint that does not match the
        # transaction's ticker+side is ignored and the heuristic runs.
        named = db.get(OpenOrder, order_id)
        if (
            named is not None
            and named.ticker == ticker
            and named.side == side
            and named.status in ("open", "filled")
        ):
            named.status = "filled"
            if named.resolved_at is None:
                named.resolved_at = datetime.now(timezone.utc)
            named.filled_transaction_id = tx_id
            return True
    candidates = select(OpenOrder).where(OpenOrder.ticker == ticker, OpenOrder.side == side)
    if traded_on is not None:
        candidates = candidates.where(OpenOrder.placed_at <= traded_on)
    matches = list(db.scalars(candidates.where(OpenOrder.status == "open")))
    if len(matches) == 1:
        order = matches[0]
        order.status = "filled"
        order.resolved_at = datetime.now(timezone.utc)
        order.filled_transaction_id = tx_id
        return True
    if matches:
        return False
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        days=LATE_LINK_WINDOW_DAYS
    )
    unlinked = [
        o
        for o in db.scalars(
            candidates.where(
                OpenOrder.status == "filled", OpenOrder.filled_transaction_id.is_(None)
            )
        )
        if o.resolved_at is not None and _naive_utc(o.resolved_at) >= cutoff
    ]
    if len(unlinked) != 1 or tx_id is None:
        return False
    unlinked[0].filled_transaction_id = tx_id
    return True


def digest_lines(db: Session) -> list[str]:
    """The OPEN ORDERS digest section body — [] when no order is resting,
    so the section is simply absent (same idiom as INVESTOR POLICY)."""
    rows = open_orders(db)
    if not rows:
        return []
    quotes = market_data.get_quotes([o.ticker for o in rows])
    lines = ["", "OPEN ORDERS (resting at the broker — commitments already in motion)"]
    earmark: dict[str, float] = {}
    for o in rows:
        quote = quotes.get(o.ticker) or {}
        ccy, price, _ = quote_state(o.ticker, quote)
        _, session = close_state(o.ticker, quote)
        asof = session_asof(quote)
        cur = o.currency or ccy or ""
        tail = ""
        if o.order_type == "market":
            at = "@ the next market open"
            if price is not None:
                tail = f"; last {price:,.2f} {cur}".rstrip()
                if crossed(o, price, session, asof):
                    tail += " — MARKET HAS OPENED, will have executed at/near the open"
        else:
            at = f"@ {o.limit_price:,.2f} {cur}".rstrip()
            if price is not None and o.limit_price:
                pct = (o.limit_price / price - 1) * 100
                tail = f"; last {price:,.2f}, trigger {pct:+.1f}% away"
                if crossed(o, price, session, asof):
                    tail += " — PRICE HAS CROSSED THE TRIGGER, likely executed"
        note = f" — {o.notes}" if o.notes else ""
        lines.append(
            f"- {o.side} {o.order_type} {o.quantity:g} {o.ticker} {at} "
            f"(placed {o.placed_at.isoformat()}{tail}){note}"
        )
        if o.side == "BUY":
            est = o.limit_price or price  # market buys earmark at the last price
            if est:
                key = cur or "?"
                earmark[key] = earmark.get(key, 0.0) + o.quantity * est
    if earmark:
        parts = ", ".join(f"~{v:,.0f} {c}" for c, v in sorted(earmark.items()))
        lines.append(f"  (buy orders earmark {parts} of cash until filled or cancelled)")
    return lines
