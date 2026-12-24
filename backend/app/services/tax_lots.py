"""The two replays behind the Tax page (stage 12, E2): average cost and
first-in-first-out, each keeping the cost of what is held in the ticker's
own currency AND in the tax currency.

They are separate from the app's own replay (services/portfolio.py), which
stays on average cost in the ticker's currency for Holdings, the Dashboard
and the Transactions list (decision 4). The average-cost replay here does
the same arithmetic as portfolio._apply_tx, in the same order, so a sale's
gain in the ticker's currency is the one the Transactions list shows (a test
holds the two together). What it adds is the tax currency: every purchase
converts at the rate of its own date, a sale's proceeds at the rate of the
sale's date.

Rules both replays share:
- Transactions are walked in (date, id) order, like the app's replay.
- A BUY or an RSU adds shares at quantity x price + fees (an RSU at its vest
  price: no cash paid, the vest price is the cost, as everywhere in the app).
- A SELL's proceeds are quantity x price - fees. The sell fee reduces the
  part of the sale the book holds shares for.
- A sale of more shares than the book holds (a statement that starts
  mid-history, A3): the shares held are matched as usual, and the rest is an
  "unmatched" part with its proceeds and an UNKNOWN cost, never a cost of
  zero. The report leaves it out of the totals and says so.
- A split applied with the split form rescaled the stored trades, so the
  lots are already on one basis. A split typed by hand as extra shares at a
  token price (corporate_actions.splits_typed_as_shares) is read as the
  split it is: at the split day the holding is multiplied by (shares after /
  shares before, from that trade's own quantity), with the same total cost
  and the same purchase dates, and the token trade is neither a purchase nor
  a sale. Its fee, if it has one, is added to the cost.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable

from app.models import Transaction, TxType
from app.services.portfolio import EPS, OVERSELL_TOLERANCE

AVERAGE = "average"
FIFO = "fifo"
METHODS = (AVERAGE, FIFO)

BUYS = (TxType.BUY, TxType.RSU)

# (ticker, day) -> the rate from the ticker's currency into the tax
# currency on that day; None when the rate is not known.
RateOf = Callable[[str, date], "float | None"]


@dataclass
class SplitRead:
    """A split the book holds as a trade for the extra shares at a token
    price. ``factor`` is set by the replay: shares after / shares before at
    the split day (None when nothing was held then, and nothing changed)."""
    ticker: str
    day: date
    ratio: float
    trade: Transaction
    factor: float | None = None


@dataclass
class Part:
    """One piece of a sale, unrounded. ``kind``: "lot" (FIFO: one purchase),
    "pool" (average cost: the holding as a whole) or "unmatched" (shares the
    book did not hold: ``cost`` is None). Native amounts are in the ticker's
    currency; ``cost_tax`` is in the tax currency, None when a purchase in it
    has no rate."""
    kind: str
    quantity: float
    proceeds: float
    cost: float | None = None
    cost_tax: float | None = None
    # A lot: its purchase date. The pool: the shares' average purchase date,
    # weighted by quantity (average cost has no lots).
    acquired: date | None = None
    # A lot: its purchase date. The pool: the first purchase of the holding
    # (since it was last empty).
    held_since: date | None = None
    source: str = ""               # a lot: "BUY" or "RSU"
    lot_id: int | None = None      # a lot: the purchase's transaction id
    rate_buy: float | None = None  # a lot: the purchase-date rate
    split: bool = False            # a split typed as extra shares was read on it


@dataclass
class Sale:
    tx: Transaction
    parts: list[Part]
    oversold: float = 0.0          # shares sold beyond what the book held

    @property
    def matched(self) -> list[Part]:
        return [p for p in self.parts if p.kind != "unmatched"]

    @property
    def unmatched(self) -> Part | None:
        return next((p for p in self.parts if p.kind == "unmatched"), None)


@dataclass
class Replay:
    sales: list[Sale] = field(default_factory=list)
    splits: list[SplitRead] = field(default_factory=list)


def _events(trades: Iterable[Transaction], splits: list[SplitRead]):
    """Trades and split reads in one walk: by date, a split before the
    trades of its own day (the split form's rule too: a trade dated ON the
    split day is already on the new count), then trades in (date, id)
    order. Token trades are left out."""
    skip = {id(s.trade) for s in splits} | {s.trade.id for s in splits if s.trade.id is not None}
    out: list[tuple[date, int, int, object]] = []
    for s in splits:
        out.append((s.day, 0, 0, s))
    for t in trades:
        if t.type not in (TxType.BUY, TxType.RSU, TxType.SELL):
            continue
        if id(t) in skip or (t.id is not None and t.id in skip):
            continue
        out.append((t.date, 1, t.id or 0, t))
    out.sort(key=lambda e: e[:3])
    return [e[3] for e in out]


def _factor(held: float, split: SplitRead) -> float | None:
    """Shares after / shares before for a split typed as extra shares: from
    the trade's own quantity, so the replay holds what the book holds (a
    broker rounds to whole shares and pays cash in lieu)."""
    if held <= EPS:
        return None
    q = split.trade.quantity
    after = held + q if split.trade.type in BUYS else held - q
    if after <= EPS:
        return None
    return after / held


def _unmatched(tx: Transaction, over: float, matched: float) -> Part:
    """The shares sold beyond what the book held: their proceeds (the sell
    fee too when nothing at all was held), cost unknown."""
    proceeds = over * tx.price - (tx.fees if matched <= EPS else 0.0)
    return Part(kind="unmatched", quantity=over, proceeds=proceeds)


def _day_from_ordinal(value: float) -> date:
    return date.fromordinal(int(math.floor(value + 0.5)))


# ---------- average cost ----------


@dataclass
class _Pool:
    quantity: float = 0.0
    cost: float = 0.0            # native: portfolio.Position.cost_basis
    cost_tax: float = 0.0
    tax_known: bool = True       # False once a purchase without a rate is in it
    qty_days: float = 0.0        # sum of quantity x purchase-date ordinal
    since: date | None = None
    split: bool = False

    def clear(self) -> None:
        self.quantity = self.cost = self.cost_tax = self.qty_days = 0.0
        self.tax_known = True
        self.since = None
        self.split = False


def average_cost(
    trades: Iterable[Transaction], rate_of: RateOf, splits: list[SplitRead] = ()
) -> Replay:
    """Every sale on average cost, in the ticker's currency and the tax
    currency. The pool's native figures move exactly as portfolio._apply_tx
    moves a Position (keep them in lockstep); the tax-currency cost moves
    with it: a purchase adds its cost at its own date's rate, a sale removes
    the same share of the tax cost as of the shares."""
    splits = [SplitRead(s.ticker, s.day, s.ratio, s.trade) for s in splits]
    pools: dict[str, _Pool] = defaultdict(_Pool)
    out = Replay(splits=splits)
    for ev in _events(trades, splits):
        if isinstance(ev, SplitRead):
            pool = pools[ev.ticker]
            ev.factor = _factor(pool.quantity, ev)
            if ev.factor is None:
                continue
            pool.quantity *= ev.factor
            pool.qty_days *= ev.factor
            pool.split = True
            fee = ev.trade.fees or 0.0
            if fee > EPS:
                pool.cost += fee
                rate = rate_of(ev.ticker, ev.trade.date)
                if rate is None:
                    pool.tax_known = False
                else:
                    pool.cost_tax += fee * rate
            continue
        tx: Transaction = ev
        pool = pools[tx.ticker]
        if tx.type in BUYS:
            cost_in = tx.quantity * tx.price + tx.fees
            pool.quantity += tx.quantity
            pool.cost += cost_in
            rate = rate_of(tx.ticker, tx.date)
            if rate is None:
                pool.tax_known = False
            else:
                pool.cost_tax += cost_in * rate
            pool.qty_days += tx.quantity * tx.date.toordinal()
            if pool.since is None:
                pool.since = tx.date
            continue
        # SELL: the clamping and the cost removed are _apply_tx's.
        held = pool.quantity
        qty = min(tx.quantity, held)
        parts: list[Part] = []
        if qty > EPS:
            avg = pool.cost / pool.quantity if pool.quantity > EPS else 0.0
            cost_out = qty * avg
            proceeds = qty * tx.price - tx.fees
            share = qty / pool.quantity
            cost_tax = pool.cost_tax * share if pool.tax_known else None
            parts.append(Part(
                kind="pool", quantity=qty, proceeds=proceeds, cost=cost_out,
                cost_tax=cost_tax, acquired=_day_from_ordinal(pool.qty_days / pool.quantity),
                held_since=pool.since, split=pool.split,
            ))
            if cost_tax is not None:
                pool.cost_tax -= cost_tax
            pool.qty_days *= 1.0 - share
            pool.quantity -= qty
            pool.cost -= cost_out
            if pool.quantity <= EPS:
                pool.clear()
        over = tx.quantity - held
        if over > OVERSELL_TOLERANCE:
            parts.append(_unmatched(tx, over, qty if qty > EPS else 0.0))
        else:
            over = 0.0
        out.sales.append(Sale(tx=tx, parts=parts, oversold=over))
    return out


# ---------- first in, first out ----------


@dataclass
class _Lot:
    tx_id: int | None
    source: str
    acquired: date
    quantity: float
    cost: float
    cost_tax: float | None
    rate: float | None
    split: bool = False


def first_in_first_out(
    trades: Iterable[Transaction], rate_of: RateOf, splits: list[SplitRead] = ()
) -> Replay:
    """Every sale matched against the oldest purchases still held. Each BUY
    or RSU is a lot (its fees in its cost, converted at its own date's
    rate); a sale takes whole or part lots oldest first, each part carrying
    its share of the lot's cost and its share of the sale's proceeds (by
    quantity). Shares sold beyond the lots are an "unmatched" part."""
    splits = [SplitRead(s.ticker, s.day, s.ratio, s.trade) for s in splits]
    lots: dict[str, deque[_Lot]] = defaultdict(deque)
    out = Replay(splits=splits)
    for ev in _events(trades, splits):
        if isinstance(ev, SplitRead):
            book = lots[ev.ticker]
            held = sum(lot.quantity for lot in book)
            ev.factor = _factor(held, ev)
            if ev.factor is None:
                continue
            fee = ev.trade.fees or 0.0
            rate = rate_of(ev.ticker, ev.trade.date) if fee > EPS else None
            for lot in book:
                share = lot.quantity / held
                lot.quantity *= ev.factor
                lot.split = True
                if fee > EPS:
                    lot.cost += fee * share
                    if lot.cost_tax is not None:
                        lot.cost_tax = lot.cost_tax + fee * share * rate if rate is not None else None
            continue
        tx: Transaction = ev
        book = lots[tx.ticker]
        if tx.type in BUYS:
            cost = tx.quantity * tx.price + tx.fees
            rate = rate_of(tx.ticker, tx.date)
            book.append(_Lot(
                tx_id=tx.id, source=tx.type.value, acquired=tx.date, quantity=tx.quantity,
                cost=cost, cost_tax=cost * rate if rate is not None else None, rate=rate,
            ))
            continue
        held = sum(lot.quantity for lot in book)
        matched = min(tx.quantity, held)
        parts: list[Part] = []
        if matched > EPS:
            proceeds = matched * tx.price - tx.fees
            remaining = matched
            while remaining > EPS and book:
                lot = book[0]
                take = min(remaining, lot.quantity)
                share = take / lot.quantity
                cost = lot.cost * share
                cost_tax = lot.cost_tax * share if lot.cost_tax is not None else None
                parts.append(Part(
                    kind="lot", quantity=take, proceeds=proceeds * take / matched,
                    cost=cost, cost_tax=cost_tax, acquired=lot.acquired,
                    held_since=lot.acquired, source=lot.source, lot_id=lot.tx_id,
                    rate_buy=lot.rate, split=lot.split,
                ))
                lot.quantity -= take
                lot.cost -= cost
                if cost_tax is not None:
                    lot.cost_tax -= cost_tax
                if lot.quantity <= EPS:
                    book.popleft()
                remaining -= take
        over = tx.quantity - held
        if over > OVERSELL_TOLERANCE:
            parts.append(_unmatched(tx, over, matched if matched > EPS else 0.0))
        else:
            over = 0.0
        out.sales.append(Sale(tx=tx, parts=parts, oversold=over))
    return out


def replay(
    method: str, trades: Iterable[Transaction], rate_of: RateOf, splits: list[SplitRead] = ()
) -> Replay:
    if method == FIFO:
        return first_in_first_out(trades, rate_of, splits)
    if method == AVERAGE:
        return average_cost(trades, rate_of, splits)
    raise ValueError(f"method must be one of {METHODS}")
