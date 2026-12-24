"""Derived cash positions per currency.

Cash is never entered directly — it is derived from what the statement
tells us: deposits/withdrawals/interest (cash_flows) plus every trade.
Per currency: flows in, minus withdrawals and buy costs, plus sell
proceeds and dividends, each in the currency it settled in (the ticker's
quote currency for trades, entered in main units — GBP not pence).

Brokers that auto-convert between currencies (e.g. EUR top-up funding a
USD trade) don't report the conversion as a statement row, so one
currency can show a negative balance while another stays high. Recording
an exchange (Goal page) reflects the conversion.
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CashFlow, OpenOrder, Transaction, TxType
from app.schemas import CashPosition, CashReport
from app.services import fx
from app.services.quotes import display_currency


def build_cash_positions(db: Session, base_currency: str) -> CashReport:
    ledgers: dict[str, dict[str, float]] = defaultdict(
        lambda: {"flows_in": 0.0, "flows_out": 0.0, "invested": 0.0,
                 "proceeds": 0.0, "dividends": 0.0}
    )

    flows = list(db.scalars(select(CashFlow)).all())
    for f in flows:
        ccy, _ = fx.normalize(f.currency, None)  # label only; amounts are main units
        led = ledgers[ccy]
        if f.amount >= 0:
            led["flows_in"] += f.amount
        else:
            led["flows_out"] += -f.amount

    txs = list(db.scalars(select(Transaction)).all())
    ccy_of = {t: display_currency(t) for t in {x.ticker for x in txs}}
    for x in txs:
        led = ledgers[ccy_of[x.ticker]]
        if x.type == TxType.BUY:
            led["invested"] += x.quantity * x.price + x.fees
        elif x.type == TxType.SELL:
            led["proceeds"] += x.quantity * x.price - x.fees
        elif x.type == TxType.DIVIDEND:
            led["dividends"] += x.price

    # Resting open orders earmark cash before they fill: a priced BUY is
    # money already spoken for, a priced SELL is money on its way in.
    # Market orders can't be sized — skipped here, the UI says so. An
    # order in a currency with no cash ledger still creates a row: a buy
    # earmarked against cash that isn't there is exactly worth seeing.
    reserved: dict[str, float] = defaultdict(float)
    incoming: dict[str, float] = defaultdict(float)
    for o in db.scalars(select(OpenOrder).where(OpenOrder.status == "open")):
        if o.limit_price is None:
            continue
        ccy, _ = fx.normalize(o.currency or display_currency(o.ticker), None)
        amount = o.quantity * o.limit_price
        if o.side == "BUY":
            reserved[ccy] += amount
        else:
            incoming[ccy] += amount
        ledgers[ccy]  # defaultdict touch: ensure the row exists

    positions: list[CashPosition] = []
    total_base = 0.0
    total_free_base = 0.0
    convertible = True
    for ccy, led in ledgers.items():
        balance = (led["flows_in"] - led["flows_out"] - led["invested"]
                   + led["proceeds"] + led["dividends"])
        res = reserved.get(ccy, 0.0)
        free = balance - res
        rate = fx.get_rate(ccy, base_currency)
        balance_base = balance * rate if rate else None
        if balance_base is None:
            convertible = False
        else:
            total_base += balance_base
            total_free_base += free * rate
        positions.append(CashPosition(
            currency=ccy,
            balance=round(balance, 2),
            balance_base=round(balance_base, 2) if balance_base is not None else None,
            flows_in=round(led["flows_in"], 2),
            flows_out=round(led["flows_out"], 2),
            invested=round(led["invested"], 2),
            proceeds=round(led["proceeds"], 2),
            dividends=round(led["dividends"], 2),
            reserved=round(res, 2),
            incoming=round(incoming.get(ccy, 0.0), 2),
            free=round(free, 2),
        ))

    positions.sort(
        key=lambda p: (p.balance_base is None, -(p.balance_base or 0.0))
    )
    return CashReport(
        base_currency=base_currency,
        positions=positions,
        total_base=round(total_base, 2) if convertible and positions else None,
        total_free_base=(
            round(total_free_base, 2) if convertible and positions else None
        ),
        has_flows=len(flows) > 0,
    )
