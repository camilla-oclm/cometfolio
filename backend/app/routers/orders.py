"""Open orders — resting broker orders, recorded by hand.

Creation snapshots the quote currency (and validates the symbol resolves to
a live quote at all — the same no-quote-no-row gate discovery uses, so a
typo can't become a phantom order). The list enriches open rows with the
live price so the UI and the advisor read the same distance-to-trigger.
"""
from datetime import date as date_type
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AdviceCall, OpenOrder
from app.schemas import (
    OpenOrderCreate,
    OpenOrderOut,
    OpenOrderRow,
    OpenOrderUpdate,
    TradeSlots,
)
from app.services import market_data, orders as orders_service, trade_slots
from app.services.quotes import close_state, quote_state, session_asof

router = APIRouter(prefix="/api/orders", tags=["orders"])


# NOTE: registered before the parameterized routes — "slots" must not parse
# as an order id.
@router.get("/slots", response_model=TradeSlots | None)
def get_trade_slots(db: Session = Depends(get_db)):
    """The broker's free-trade allowance as a counter: slots used this
    period by recorded trades, resting orders that would use one more, what
    is left and when it renews. Null until a budget is set in Settings."""
    return trade_slots.usage(db)


@router.get("", response_model=list[OpenOrderRow])
def list_orders(db: Session = Depends(get_db)):
    """Open orders first (oldest placed first), then resolved history
    (newest resolution first)."""
    rows = list(db.scalars(select(OpenOrder)).all())
    rows.sort(
        key=lambda o: (
            (0, o.placed_at.toordinal(), o.id)
            if o.status == "open"
            else (1, -(o.resolved_at or o.created_at).timestamp(), o.id)
        )
    )
    open_rows = [o for o in rows if o.status == "open"]
    quotes = market_data.get_quotes([o.ticker for o in open_rows]) if open_rows else {}
    out = []
    for o in rows:
        row = OpenOrderRow.model_validate(o)
        if o.limit_price:
            row.est_value = round(o.quantity * o.limit_price, 2)
        if o.status == "open":
            quote = quotes.get(o.ticker) or {}
            _, price, _ = quote_state(o.ticker, quote)
            _, session = close_state(o.ticker, quote)
            row.last_price = price
            if price:
                if o.limit_price:
                    row.distance_pct = round((o.limit_price / price - 1) * 100, 2)
                else:  # market order: estimate at the last price instead
                    row.est_value = round(o.quantity * price, 2)
            row.crossed = orders_service.crossed(o, price, session, session_asof(quote))
        out.append(row)
    return out


@router.post("", response_model=OpenOrderOut, status_code=201)
def create_order(payload: OpenOrderCreate, db: Session = Depends(get_db)):
    quotes = market_data.get_quotes([payload.ticker])
    ccy, price, _ = quote_state(payload.ticker, quotes.get(payload.ticker) or {})
    if price is None:
        raise HTTPException(
            422, f"No live quote for '{payload.ticker}' — check the symbol"
        )
    if payload.advice_call_id is not None:
        # The Placed button names the call it answers: the link must point
        # at a real call on the same name and side, or it is a stale click.
        call = db.get(AdviceCall, payload.advice_call_id)
        want = "BUY" if call is not None and call.action == "buy" else "SELL"
        if call is None or call.ticker != payload.ticker or want != payload.side:
            raise HTTPException(
                422, "advice_call_id must name a call on this ticker and side"
            )
    order = OpenOrder(
        ticker=payload.ticker,
        side=payload.side,
        order_type=payload.order_type,
        quantity=payload.quantity,
        limit_price=payload.limit_price,
        currency=ccy or "",
        placed_at=payload.placed_at or date_type.today(),
        notes=payload.notes,
        advice_call_id=payload.advice_call_id,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


@router.patch("/{order_id}", response_model=OpenOrderOut)
def update_order(order_id: int, payload: OpenOrderUpdate, db: Session = Depends(get_db)):
    order = db.get(OpenOrder, order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    fields = payload.model_dump(exclude_unset=True)
    status = fields.pop("status", None)
    for key, value in fields.items():
        if value is not None:
            setattr(order, key, value)
    if status is not None and status != order.status:
        order.status = status
        if status != "filled":  # no trade filled it (any more)
            order.filled_transaction_id = None
        if status == "open":  # reopened by hand — clear the resolution
            order.resolved_at = None
        else:
            order.resolved_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(order)
    return order


@router.delete("/{order_id}", status_code=204)
def delete_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(OpenOrder, order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    db.delete(order)
    db.commit()
