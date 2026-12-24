"""The transaction log and the stored closes read on one basis.

The price store keeps Yahoo's ADJUSTED closes: every close before a split is
divided by its ratio, and every close before an ex-date is scaled down by
that dividend. The log records what happened: shares on the count of their
day, dividends as cash. Shares x stored close is only the value of the
position once both are read on one basis, so everything that multiplies the
two over time (value history, performance, contributions, the share card,
Risk, the shadow book, the goal's past days) goes through here first:

- a split typed by hand as extra shares at a token price is read as the
  split it is (the trades before it are rescaled, the token trade is no
  purchase), as the Tax page does. Without this the shares double on the
  split day while the closes before it are already halved: a gain of the
  whole position out of nothing;
- so is a split that came after a name was sold, which nobody records: its
  closes are divided all the same, and the time it was held would read a
  fraction of what it was worth. Only when the trades' own prices show the
  old count (corporate_actions.splits_in_stored_closes);
- the dividend adjustment is taken back out of the closes. The dividends are
  in the log as cash already: left in the closes too, each counted twice. A
  ticker with no stored dividend events keeps its adjusted closes.

Nothing stored is changed: the readers get copies. Today's holdings, their
average cost and the Transactions list keep reading the log as it is.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import TxType
from app.services import corporate_actions


@dataclass
class Trade:
    """A rescaled copy of a transaction: the attributes the engine reads."""
    ticker: str
    type: TxType
    date: date
    quantity: float
    price: float
    fees: float = 0.0
    id: int | None = None
    notes: str = ""


@dataclass
class StoredBasis:
    """What one read of the log needs: the splits typed as extra shares
    (tax_lots.SplitRead, each with its factor), the splits that came after
    the position was sold ((ticker, day, ratio)) and the stored dividends per
    ticker, in its quote unit."""
    splits: list = field(default_factory=list)
    sold: list[tuple[str, date, float]] = field(default_factory=list)
    dividends: dict[str, list[tuple[date, float]]] = field(default_factory=dict)

    def factor(self, ticker: str, day: date) -> float:
        """Shares on the closes' basis per share as counted on ``day``. A
        trade dated on the split day is on the new count already."""
        out = 1.0
        for s in self.splits:
            if s.ticker == ticker and day < s.day:
                out *= s.factor
        for name, split_day, ratio in self.sold:
            if name == ticker and day < split_day:
                out *= ratio
        return out

    def trades(self, transactions) -> list:
        """The log on the closes' basis: the same rows when no split asks for
        more, else copies of the ones it changes. The token trade of a split
        typed as extra shares goes; a fee on it stays, as a cost that bought
        no shares."""
        if not self.splits and not self.sold:
            return list(transactions)
        tokens = {id(s.trade) for s in self.splits}
        token_ids = {s.trade.id for s in self.splits if s.trade.id is not None}
        out: list = []
        for t in transactions:
            if id(t) in tokens or (t.id is not None and t.id in token_ids):
                if t.fees:
                    out.append(Trade(t.ticker, TxType.BUY, t.date, 0.0, 0.0, t.fees, t.id))
                continue
            f = self.factor(t.ticker, t.date) if t.type != TxType.DIVIDEND else 1.0
            if f == 1.0:
                out.append(t)
                continue
            quantity, price = corporate_actions.rescale(t.quantity, t.price, f)
            out.append(Trade(
                t.ticker, t.type, t.date, quantity, price, t.fees, t.id, t.notes or "",
            ))
        return out

    def already_applied(self) -> "StoredBasis":
        """This basis for a log that ``trades`` has been through already."""
        return StoredBasis(dividends=self.dividends)


def load(transactions, db: Session | None = None) -> StoredBasis:
    """Read the basis for this log from the database (its own short session
    unless one is given). No network."""
    from app.services import tax_lots  # late: tax_lots reads the engine, the engine reads this

    transactions = list(transactions)
    if not transactions:
        return StoredBasis()
    own = db is None
    session = db or SessionLocal()
    try:
        typed, sold = corporate_actions.splits_in_stored_closes(session, transactions)
        dividends = corporate_actions.stored_dividends(session, {t.ticker for t in transactions})
    finally:
        if own:
            session.close()
    splits: list = []
    if typed:
        # The tax replay is the one place that says what such a split did to
        # the holding (its factor comes from the shares actually typed, so
        # the replay ends on the shares the book holds). No rates needed.
        reads = [tax_lots.SplitRead(s.ticker, s.date, s.ratio, s.trade) for s in typed]
        replay = tax_lots.average_cost(transactions, lambda _ticker, _day: None, reads)
        splits = [s for s in replay.splits if s.factor is not None]
    return StoredBasis(splits, sold, dividends)


def without_dividends(
    closes: pd.Series, dividends: list[tuple[date, float]], currency_label: str = ""
) -> pd.Series:
    """One ticker's stored closes (its own trading days, no gaps filled) as
    the share really closed, on today's split basis and in the same unit
    (``currency_label``, the ticker's quote currency as Yahoo labels it)."""
    known = closes.dropna()
    if known.empty or not dividends:
        return closes
    days = [ts.date() for ts in known.index]
    cuts = corporate_actions.dividend_cuts(
        days, [float(c) for c in known], dividends, currency_label
    )
    if not cuts:
        return closes
    real = known / [corporate_actions.dividend_factor(cuts, d) for d in days]
    return real.reindex(closes.index)
