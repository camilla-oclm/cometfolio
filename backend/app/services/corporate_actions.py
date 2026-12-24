"""Corporate actions applied to the stored book — today only stock splits.

A split changes nothing about what is owned, only the unit it is counted
in, so every stored per-share figure on the ticker that predates it has
to move together, in ONE transaction: the trade log (quantity x ratio,
price / ratio — the cost basis, fees and P&L are unchanged), resting
orders, price-level alerts, the watchlist's target, zone and invalidation,
a discovery candidate's reference prices, the scorecard's price anchors,
and the price store, which is purged so the next read refetches the history
on Yahoo's already-adjusted basis instead of carrying a phantom halving.
What was set on or after the split day is already on the new count and
stays as it is. Without it a split means hand-editing every transaction
before it; this is the action behind the button. Dividends are cash amounts and stay as they are; percent-move
alerts are unitless and stay too.

Since stage 9 (E9) an applied split is also RECORDED (split_decisions), and
the splits Yahoo lists for a ticker (split_events, read once a day) are
offered on the holding row when the book does not include them yet. Nothing
is ever applied without the owner's click. ``split_offers`` decides, for
each listed split with trades before it, which of four things is true:

1. Decided: a recorded apply or dismissal matches it. Not offered.
2. Applied before stage 9: the split endpoint left its note on a trade
   ("split 2-for-1 applied 2026-09-15"). Not offered.
3. Already in the trades (hand-edited, or a statement imported on the new
   basis): seen from the prices. Each trade before the split is compared
   with that day's stored close. Yahoo's closes are on today's basis, so a
   trade still on the old basis sits near ratio x the close and an adjusted
   one near the close. Not offered.
4. Not in the trades: offered ("offer"). When the prices cannot tell (no
   stored close for those days, only zero-price grants, a ratio too close
   to 1, a price that fits neither reading) it is shown as a question
   ("check"), and when some trades look adjusted and others do not, as a
   warning without an Apply button ("mixed").
"""
from __future__ import annotations

import bisect
import logging
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    AdviceCall,
    Alert,
    AlertRule,
    Candidate,
    DividendEvent,
    OpenOrder,
    PriceBar,
    SplitDecision,
    SplitEvent,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.services import fx, price_store
from app.services.clock import local_date_of_utc

log = logging.getLogger(__name__)

PRICE_LEVEL_RULES = (AlertRule.PRICE_ABOVE, AlertRule.PRICE_BELOW)
SHARE_TYPES = (TxType.BUY, TxType.SELL, TxType.RSU)

# A recorded split is the one Yahoo lists when its day is this close and its
# ratio within this fraction (the manual form takes any day and ratio).
SAME_SPLIT_DAYS = 7
SAME_SPLIT_RATIO = 0.01
# Reading a trade's basis from its price (see the module doc, point 3).
CLOSE_LOOKBACK_DAYS = 7          # how far a stored close may be from the trade day
PRICE_FIT = math.log(1.25)       # further than 25% from every reading: says nothing
MIN_SEPARATION = math.log(1.08)  # the two readings must differ by 8% to count
MAX_SPLITS_TESTED = 8            # later splits of one ticker tried in combination
# A split typed by hand as a zero-price trade for the extra shares (see
# _bonus_shares_recorded): how far from the split day and how far from the
# expected quantity it may be.
BONUS_EARLY_DAYS = 3
BONUS_LATE_DAYS = 45
BONUS_TOLERANCE = 0.02           # of the expected quantity
BONUS_TOLERANCE_SHARES = 1.0     # or one share, whichever is larger
BONUS_MAX_PRICE_SHARE = 0.02     # a token price: under 2% of that day's close
BONUS_MAX_PRICE = 0.01           # ... or a cent when no close is stored

# The note apply_split leaves on each trade it rescales. It writes the ratio
# with four decimals, so one read back from it is this close to the real one.
SPLIT_NOTE = re.compile(r"split (\S+)-for-(\S+) applied (\d{4}-\d{2}-\d{2})")
NOTE_PRECISION = 1e-4
# How close a typed ratio must be to the inverse of an applied one to be its
# undo: a 3-for-1 has no exact decimal inverse, people type 0.333.
INVERSE_FIT = 2e-3

WATCHLIST_PRICES = ("target_price", "zone_low", "zone_high", "invalidation")
CANDIDATE_PRICES = ("last_price", "week52_low", "week52_high")


class AlreadyApplied(Exception):
    """This exact split (ticker, day, ratio) is already recorded as applied."""


def _num(value: float) -> str:
    """2.0 -> "2", 1.5 -> "1.5" — a ratio the way a person writes it."""
    return f"{value:.4f}".rstrip("0").rstrip(".")


def split_label(ratio: float) -> str:
    """The split the way it is spoken: 2 -> "2-for-1", 0.5 -> "1-for-2"
    (a reverse split), 3 -> "3-for-1", 0.25 -> "1-for-4"."""
    if ratio >= 1:
        return f"{_num(ratio)}-for-1"
    return f"1-for-{_num(1 / ratio)}"


def rescale(quantity: float, price: float, ratio: float) -> tuple[float, float]:
    """A trade's quantity and price on the share count after a split. The
    import recognises the rows a split rescaled by doing the same sum
    (services/importer.match_stored), so there is only this one."""
    return quantity * ratio, price / ratio


def _with_note(notes: str | None, note: str) -> str:
    return f"{notes} · {note}" if notes else note


def _inverse(a: float, b: float) -> bool:
    return math.isclose(a * b, 1.0, rel_tol=INVERSE_FIT)


def _divide(row, fields: tuple[str, ...], ratio: float) -> bool:
    """Divide the row's prices that are set by ``ratio``; whether any was."""
    found = False
    for name in fields:
        value = getattr(row, name)
        if value is not None:
            setattr(row, name, value / ratio)
            found = True
    return found


def apply_split(db: Session, ticker: str, ratio: float, effective_date: date) -> dict:
    """Apply a ``ratio``-for-1 split (``ratio`` < 1 = reverse split) to every
    stored per-share figure on ``ticker`` that predates ``effective_date``,
    and commit once. Returns the per-table counts.

    Raises ValueError for a ratio that is no split (<= 0 or exactly 1) and
    LookupError when the ticker has no transactions at all — the book
    holds nothing to adjust, and a typo must not silently purge a price
    history. Rows dated ON the effective day are already post-split (the
    broker records them that way), so only strictly earlier ones move. The
    same goes for an order placed, and for an alert, a watchlist row, a
    candidate or a call made, on or after that day (local days).

    The apply is recorded in split_decisions, first and in the same
    transaction, so the same split (ticker, day, ratio) cannot be applied
    twice: a second identical call raises AlreadyApplied and changes
    nothing, whether it comes after the first or races it (the table's
    unique key refuses the second insert). Applying the exact inverse on the
    same day is how a wrong apply is undone: it rescales back by the ratio
    that was applied (not by the rounded inverse a person types) and removes
    the record instead of adding one.
    """
    if ratio <= 0 or ratio == 1:
        raise ValueError("ratio must be positive and not 1")
    ticker = ticker.strip().upper()
    txs = list(db.scalars(select(Transaction).where(Transaction.ticker == ticker)).all())
    if not txs:
        raise LookupError(f"No transactions for {ticker}")

    undone = next(
        (s for s in applied_splits(db, txs).get(ticker, [])
         if s.date == effective_date and _inverse(s.ratio, ratio)),
        None,
    )
    def note_for(r: float) -> str:
        return f"split {split_label(r)} applied {effective_date.isoformat()}"

    moving = [t for t in txs if t.type in SHARE_TYPES and t.date < effective_date]
    # Undoing a split applied before there was a record: no row to remove, and
    # none to add when it leaves no trade rescaled.
    unrecorded = undone is not None and not undone.recorded and not any(
        day == effective_date
        for t in moving for day, _ in _standing_splits(_with_note(t.notes, note_for(ratio)))
    )
    if undone is not None and (undone.recorded or unrecorded):
        ratio = 1 / undone.ratio
    note = note_for(ratio)
    already = AlreadyApplied(
        f"The {split_label(ratio)} split of {ticker} on {effective_date.isoformat()} "
        "is already applied."
    )
    try:
        try:
            if not unrecorded:
                _record_applied(db, ticker, ratio, effective_date)
            db.flush()  # the unique key speaks before anything is rescaled
        except IntegrityError:
            raise already
        # DIVIDEND rows carry a cash total in `price`, not a per-share figure:
        # they are not among SHARE_TYPES.
        for tx in moving:
            tx.quantity, tx.price = rescale(tx.quantity, tx.price, ratio)
            tx.notes = _with_note(tx.notes, note)

        def before(stamp: datetime | None) -> bool:
            made = local_date_of_utc(stamp)
            return made is not None and made < effective_date

        n_orders = 0
        for order in db.scalars(
            select(OpenOrder).where(OpenOrder.ticker == ticker, OpenOrder.status == "open")
        ):
            if order.placed_at >= effective_date:
                continue  # placed on the new share count
            order.quantity = order.quantity * ratio
            _divide(order, ("limit_price",), ratio)
            n_orders += 1

        n_watch = 0
        items = list(db.scalars(select(WatchlistItem).where(WatchlistItem.ticker == ticker)))
        for item in items:
            if before(item.added_at) and _divide(item, WATCHLIST_PRICES, ratio):
                n_watch += 1

        for candidate in db.scalars(select(Candidate).where(Candidate.ticker == ticker)):
            if before(candidate.created_at):
                _divide(candidate, CANDIDATE_PRICES, ratio)

        calls = list(db.scalars(select(AdviceCall).where(AdviceCall.ticker == ticker)))
        # The bell and the advisor's anchor alerts repeat a level kept
        # elsewhere: they move when that level does, whenever they were armed.
        item_made = {i.id: i.added_at for i in items}
        call_made = {c.id: c.created_at for c in calls}
        n_alerts = 0
        for alert in db.scalars(
            select(Alert).where(Alert.ticker == ticker, Alert.rule.in_(PRICE_LEVEL_RULES))
        ):
            made = item_made.get(alert.watchlist_item_id) or call_made.get(alert.advice_call_id)
            if not before(made or alert.created_at):
                continue
            alert.threshold = alert.threshold / ratio
            # The price it fired at is that moment's: already the new one when
            # it fired after the split.
            if before(alert.triggered_at):
                _divide(alert, ("triggered_price",), ratio)
            n_alerts += 1

        # The scorecard judges calls against the price store, so the
        # anchors it stored pre-split must land on the same basis the
        # refetched history will have.
        n_calls = 0
        for call in calls:
            if before(call.created_at) and _divide(call, ("price_at_call", "level"), ratio):
                n_calls += 1

        n_bars = price_store.purge_ticker(db, ticker)
        db.commit()
    except Exception:
        db.rollback()
        raise
    log.info(
        "split %s %s effective %s: %d tx, %d orders, %d alerts, %d watchlist, "
        "%d calls, %d bars purged",
        ticker, split_label(ratio), effective_date, len(moving), n_orders, n_alerts,
        n_watch, n_calls, n_bars,
    )
    return {
        "ticker": ticker,
        "ratio": ratio,
        "effective_date": effective_date,
        "transactions_adjusted": len(moving),
        "orders_adjusted": n_orders,
        "alerts_adjusted": n_alerts,
        "watchlist_adjusted": n_watch,
        "calls_adjusted": n_calls,
        "price_bars_purged": n_bars,
    }


def _record_applied(db: Session, ticker: str, ratio: float, effective_date: date) -> None:
    """Write the split_decisions row for an apply (no flush, no commit).
    Raises AlreadyApplied when this exact split is recorded as applied. An
    applied row with the exact inverse ratio on the same day is removed instead
    (the apply undoes it); a dismissed offer for the same split becomes
    applied."""
    rows = list(db.scalars(
        select(SplitDecision).where(
            SplitDecision.ticker == ticker, SplitDecision.effective_date == effective_date
        )
    ))
    for row in rows:
        if math.isclose(row.ratio, ratio, rel_tol=1e-9):
            if row.status == "applied":
                raise AlreadyApplied(
                    f"The {split_label(ratio)} split of {ticker} on "
                    f"{effective_date.isoformat()} is already applied."
                )
            row.status = "applied"
            row.decided_at = datetime.now(timezone.utc)
            return
    for row in rows:
        if row.status == "applied" and math.isclose(row.ratio * ratio, 1.0, rel_tol=1e-6):
            db.delete(row)
            return
    db.add(SplitDecision(
        ticker=ticker, effective_date=effective_date, ratio=ratio, status="applied"
    ))


# ---------- split offers (E9) ----------


@dataclass
class SplitOffer:
    """A split Yahoo lists that the book may not include yet.

    state: "offer" (the trades before it are on the old basis: Apply),
    "check" (the prices cannot tell; ``reason`` says why: "no_prices",
    "no_priced_trades", "small_ratio" or "unclear"), or "mixed" (some trades
    look adjusted and others do not: nothing to apply as it stands).
    ``trades`` is how many trades Apply would rescale."""
    ticker: str
    date: date
    ratio: float
    label: str
    state: str
    reason: str
    trades: int


def _same_split(day: date, ratio: float, other_day: date, other_ratio: float) -> bool:
    return (
        abs((day - other_day).days) <= SAME_SPLIT_DAYS
        and other_ratio > 0
        and abs(ratio / other_ratio - 1) <= SAME_SPLIT_RATIO
    )


def _standing_splits(notes: str | None) -> list[tuple[date, float]]:
    """(day, ratio) for every note apply_split left on a trade. An apply and
    its undo each leave one: together they are no split."""
    standing: list[tuple[date, float]] = []
    for a, b, day in SPLIT_NOTE.findall(notes or ""):
        try:
            split_day, ratio = date.fromisoformat(day), float(a) / float(b)
        except (ValueError, ZeroDivisionError):
            continue
        if not (ratio > 0 and math.isfinite(ratio)):
            continue
        undone = next((s for s in standing if s[0] == split_day and _inverse(s[1], ratio)), None)
        if undone is not None:
            standing.remove(undone)
        else:
            standing.append((split_day, ratio))
    return standing


def _noted_splits(trades: list[Transaction]) -> list[tuple[date, float, date]]:
    """(day, ratio, the noted trade's date) for every split these trades'
    notes show them rescaled for."""
    return [(day, ratio, tx.date) for tx in trades for day, ratio in _standing_splits(tx.notes)]


@dataclass(frozen=True)
class AppliedSplit:
    """A split the book's trades before ``date`` were rescaled for.
    ``recorded`` is False when only the note on the trades tells of it
    (applied before there was a table): its ratio is then rounded."""
    date: date
    ratio: float
    recorded: bool = True


def applied_splits(db: Session, txs: list[Transaction]) -> dict[str, list[AppliedSplit]]:
    """The splits applied to each ticker, in the order they were applied: the
    recorded ones, and before them those that only the notes on ``txs`` show.
    One that was undone is not among them."""
    out: dict[str, list[AppliedSplit]] = {}
    for d in db.scalars(
        select(SplitDecision)
        .where(SplitDecision.status == "applied")
        .order_by(SplitDecision.decided_at, SplitDecision.id)
    ):
        out.setdefault(d.ticker, []).append(AppliedSplit(d.effective_date, d.ratio))
    noted: dict[str, list[AppliedSplit]] = {}
    for tx in txs:
        for day, ratio, traded in _noted_splits([tx]):
            known = out.get(tx.ticker, []) + noted.get(tx.ticker, [])
            if traded < day and not any(
                s.date == day and math.isclose(s.ratio, ratio, rel_tol=NOTE_PRECISION)
                for s in known
            ):
                noted.setdefault(tx.ticker, []).append(AppliedSplit(day, ratio, recorded=False))
    for ticker, splits in noted.items():
        out[ticker] = sorted(splits, key=lambda s: s.date) + out.get(ticker, [])
    return out


def price_on_book_count(
    db: Session, ticker: str, day: date, close: float, listed: list[tuple[date, float]]
) -> tuple[float, list[float], list[float]]:
    """Yahoo's close of ``day`` as the price to type for a trade of that day:
    (price, the ratios of the later splits taken back out of it, those left
    in). ``listed`` are the splits Yahoo names around ``day`` and since; those
    after it are already divided into ``close``.

    A split the book was not rescaled for comes out: the broker's note for
    that day shows the old share count and the old price, and the split is
    offered once the trade is in. One already applied stays in: the other
    trades are on the new count, and nothing would rescale this one. An
    applied split Yahoo does not list is not in the close yet, so it goes in."""
    trades = list(db.scalars(select(Transaction).where(Transaction.ticker == ticker)))
    applied = [s for s in applied_splits(db, trades).get(ticker, []) if s.date > day]
    undone: list[float] = []
    kept: list[float] = []
    for split_day, ratio in listed:
        match = next(
            (s for s in applied if _same_split(split_day, ratio, s.date, s.ratio)), None
        )
        if match is not None:
            applied.remove(match)
        if split_day <= day:
            continue
        if match is None:
            close *= ratio
            undone.append(ratio)
        else:
            kept.append(ratio)
    for s in applied:
        close /= s.ratio
        kept.append(s.ratio)
    return close, undone, kept


# Listings quoted in a hundredth of their currency (pence, South African
# cents, agorot): Yahoo lists their dividends in that unit, but takes them out
# of the closes as if they were in pounds, a hundred times too little (every
# dividend since 2016 of the London and Johannesburg names tried on
# 2026-12-22). Undoing more than was done would inflate their history.
SUB_UNIT_LABELS = ("GBp", "GBX", "ZAc", "ILA")


def dividend_cuts(
    days: list[date], closes: list[float], dividends: list[tuple[date, float]],
    currency_label: str = "",
) -> list[tuple[date, float]]:
    """Yahoo's dividend adjustment as [(ex-date, the factor inside every
    stored close before it)], oldest first.

    The price store keeps adjusted closes: every close before an ex-date is
    scaled down by that dividend, so years before today a stored close can
    sit well below what the share really traded at. Yahoo's factor for one
    dividend is 1 - dividend / the real close of the day before; walking the
    stored dividends from the newest back rebuilds each factor from stored
    figures alone (real = stored / the factors of the later dividends + this
    dividend). ``closes`` and ``dividends`` are in the ticker's quote unit
    (``currency_label``, for SUB_UNIT_LABELS) and on today's split basis; the
    split adjustment is not touched."""
    cuts: list[tuple[date, float]] = []
    factor = 1.0
    taken = 0.01 if currency_label in SUB_UNIT_LABELS else 1.0
    for ex, listed in sorted(dividends, reverse=True):
        amount = listed * taken
        i = bisect.bisect_left(days, ex) - 1  # the last close before the ex-date
        if i < 0 or (ex - days[i]).days > CLOSE_LOOKBACK_DAYS + 3:
            continue
        real = closes[i] / factor + amount
        step = 1 - amount / real if real > 0 else 1.0
        if 0 < step <= 1:
            factor *= step
            cuts.append((ex, factor))
    cuts.reverse()
    return cuts


def dividend_factor(cuts: list[tuple[date, float]], day: date) -> float:
    """The factor inside the stored close of ``day``: divide by it to get
    what the share really closed at (on today's split basis)."""
    k = bisect.bisect_right(cuts, day, key=lambda cut: cut[0])
    return cuts[k][1] if k < len(cuts) else 1.0


def stored_dividends(db: Session, tickers) -> dict[str, list[tuple[date, float]]]:
    """{ticker: [(ex-date, amount per share)]}, in the ticker's quote unit.
    A dividend paid in another currency than the ticker trades in is left
    out: it cannot be compared with the close, so its adjustment stays in."""
    out: dict[str, list[tuple[date, float]]] = {}
    for ticker, ex, amount in db.execute(
        select(DividendEvent.ticker, DividendEvent.ex_date, DividendEvent.amount)
        .where(DividendEvent.ticker.in_(sorted(tickers)), DividendEvent.currency == "")
        .order_by(DividendEvent.ticker, DividendEvent.ex_date)
    ):
        out.setdefault(ticker, []).append((ex, amount))
    return out


class _RawCloses:
    """A ticker's stored closes with Yahoo's dividend adjustment taken back
    out (dividend_cuts), in main units (pounds, not pence): a trade price
    would look "too high" for an adjusted close. The split adjustment stays
    in: that is the thing compared."""

    def __init__(self, bars: list[tuple[date, float]], dividends: list[tuple[date, float]],
                 currency_label: str):
        self.days = [d for d, _ in bars]
        self.closes = [c for _, c in bars]
        self.label = currency_label
        self.cuts = dividend_cuts(self.days, self.closes, dividends, currency_label)

    def _stored(self, day: date) -> float | None:
        i = bisect.bisect_right(self.days, day) - 1
        if i >= 0 and (day - self.days[i]).days <= CLOSE_LOOKBACK_DAYS:
            return self.closes[i]
        j = bisect.bisect_left(self.days, day)
        if j < len(self.days) and (self.days[j] - day).days <= CLOSE_LOOKBACK_DAYS:
            return self.closes[j]
        return None

    def on(self, day: date) -> float | None:
        """What the share closed at around ``day`` on today's split basis,
        or None with no stored close near it or an unknown price unit."""
        stored = self._stored(day)
        if stored is None or stored <= 0:
            return None
        return fx.normalize(self.label, stored / dividend_factor(self.cuts, day))[1]


def _reading(
    x: float, later: list[tuple[date, float]], known_applied: set[date], question: date
) -> str | None:
    """One trade's say on whether the split dated ``question`` is in its
    price: "applied", "pending", or None when the price does not tell.

    ``x`` is the trade price over the close of its day on today's basis.
    ``later`` are the splits Yahoo lists after the trade. With every one of
    them in the price x is 1; each one missing multiplies it by that
    split's ratio. All combinations of the undecided ones are tried, with
    and without the split in question, and the nearest fit on each side is
    compared."""
    q_ratio = next(r for d, r in later if d == question)
    free = [(d, r) for d, r in later if d != question and d not in known_applied]
    free = free[-MAX_SPLITS_TESTED:]
    log_x = math.log(x)
    fit_applied = fit_pending = math.inf
    for mask in range(1 << len(free)):
        missing = sum(math.log(r) for i, (_, r) in enumerate(free) if mask >> i & 1)
        fit_applied = min(fit_applied, abs(log_x - missing))
        fit_pending = min(fit_pending, abs(log_x - missing - math.log(q_ratio)))
    if min(fit_applied, fit_pending) > PRICE_FIT:
        return None
    if abs(fit_applied - fit_pending) < MIN_SEPARATION:
        return None
    return "applied" if fit_applied < fit_pending else "pending"


def split_offers(
    db: Session, txs: list[Transaction] | None = None, today: date | None = None
) -> list[SplitOffer]:
    """Every listed split the book may not include yet, across all tickers
    with trades (see the module doc for the four cases). Reads the database
    only: stored events, decisions, trades, closes and dividends."""
    return classify_splits(db, txs, today)[0]


def classify_splits(
    db: Session, txs: list[Transaction] | None = None, today: date | None = None
) -> tuple[list[SplitOffer], dict[str, list[tuple[date, float]]]]:
    """(the split offers, the splits the book holds on the OLD basis).

    The second is {ticker: [(split day, ratio)]} for the listed splits that
    are in the book without its trades having been rescaled: the extra
    shares typed as their own trade (_bonus_shares_recorded), or a closed
    position that balances on the old count (_apply_would_reopen). Yahoo's
    dividend amounts are on today's basis, so for an ex-date before such a
    split the book's shares are on the old count and the amount per share
    must be scaled back up by the ratio (services/dividends.py does)."""
    offers, old_basis, _, _ = _classify(db, txs, today)
    return offers, old_basis


@dataclass
class SplitTypedAsShares:
    """A listed split the book holds as a trade for the extra shares at a
    token price (_bonus_trade): ``trade`` is that trade. The tax replays
    (services/tax_lots.py) read it as the split it is, not as a purchase."""
    ticker: str
    date: date
    ratio: float
    trade: Transaction


def splits_typed_as_shares(
    db: Session, txs: list[Transaction] | None = None, today: date | None = None
) -> list[SplitTypedAsShares]:
    """The splits of classify_splits' second item that were typed as extra
    shares, each with the token-price trade that records it. A closed
    position balancing on the old count (_apply_would_reopen) is not one:
    it has no such trade and its trades agree with each other as they are."""
    return _classify(db, txs, today)[2]


def splits_in_stored_closes(
    db: Session, txs: list[Transaction]
) -> tuple[list[SplitTypedAsShares], list[tuple[str, date, float]]]:
    """The splits Yahoo's closes carry and the trades before them don't, for
    whoever multiplies the two (services/stored_basis.py): the ones typed as
    extra shares, and (ticker, day, ratio) of the ones that came when the
    position was already sold. Nobody records those, and nothing is owed for
    them: they only make the time the name WAS held read a fraction of what
    it was worth. Taken when the trades' own prices say they are on the old
    count, whether or not the owner dismissed the offer."""
    _, _, typed, sold = _classify(db, txs, None)
    return typed, sold


def _classify(
    db: Session, txs: list[Transaction] | None, today: date | None
) -> tuple[
    list[SplitOffer], dict[str, list[tuple[date, float]]], list[SplitTypedAsShares],
    list[tuple[str, date, float]],
]:
    today = today or date.today()
    old_basis: dict[str, list[tuple[date, float]]] = {}
    typed: list[SplitTypedAsShares] = []
    sold: list[tuple[str, date, float]] = []
    events: dict[str, list[SplitEvent]] = {}
    for e in db.scalars(select(SplitEvent).order_by(SplitEvent.ticker, SplitEvent.date)):
        if e.date <= today and e.ratio > 0 and e.ratio != 1:
            events.setdefault(e.ticker, []).append(e)
    if not events:
        return [], old_basis, typed, sold
    if txs is None:
        txs = list(db.scalars(select(Transaction)).all())
    trades: dict[str, list[Transaction]] = {}
    for tx in txs:
        if tx.type in SHARE_TYPES and tx.ticker in events:
            trades.setdefault(tx.ticker, []).append(tx)
    decisions: dict[str, list[SplitDecision]] = {}
    for d in db.scalars(select(SplitDecision)):
        decisions.setdefault(d.ticker, []).append(d)

    offers: list[SplitOffer] = []
    for ticker, listed in events.items():
        mine = sorted(trades.get(ticker, []), key=lambda t: (t.date, t.id or 0))
        if not mine:
            continue
        # A split dated on or before the first trade changed nothing in the book.
        listed = [e for e in listed if e.date > mine[0].date]
        if not listed:
            continue
        noted = _noted_splits(mine)
        decided: set[date] = set()
        known_applied: set[date] = set()
        for e in listed:
            for d in decisions.get(ticker, []):
                if _same_split(e.date, e.ratio, d.effective_date, d.ratio):
                    decided.add(e.date)
                    if d.status == "applied":
                        known_applied.add(e.date)
            if any(
                _same_split(e.date, e.ratio, day, ratio) and trade_day < e.date
                for day, ratio, trade_day in noted
            ):
                decided.add(e.date)
                known_applied.add(e.date)
        # Rescaled by an apply (recorded or noted): on the new basis, settled.
        unscaled = [e for e in listed if e.date not in known_applied]
        if not unscaled:
            continue

        closes = _raw_closes(db, ticker)
        all_listed = [(e.date, e.ratio) for e in listed]
        for e in unscaled:
            # In the book on the old count, whether or not the owner also
            # dismissed the offer: never offered, and the dividends before it
            # are scaled back (see classify_splits).
            bonus = _bonus_trade(e, mine, closes)
            if bonus is not None or _apply_would_reopen(e, mine):
                old_basis.setdefault(ticker, []).append((e.date, e.ratio))
                if bonus is not None:
                    typed.append(SplitTypedAsShares(ticker, e.date, e.ratio, bonus))
                continue
            before = [t for t in mine if t.date < e.date]
            state, reason = _judge(e, before, all_listed, known_applied, closes)
            if state == "offer" and abs(sum(_signed(t) for t in before)) <= 1e-6:
                sold.append((ticker, e.date, e.ratio))
            if e.date in decided:
                continue  # dismissed by the owner
            if state == "applied":
                continue
            offers.append(SplitOffer(
                ticker=ticker, date=e.date, ratio=e.ratio, label=split_label(e.ratio),
                state=state, reason=reason, trades=len(before),
            ))
    return offers, old_basis, typed, sold


def _signed(tx: Transaction) -> float:
    return tx.quantity if tx.type in (TxType.BUY, TxType.RSU) else -tx.quantity


def _token_price(tx: Transaction, closes: _RawCloses) -> bool:
    """A price that stands for "free": the form refuses 0 for a BUY or a
    SELL, so extra shares typed by hand carry a token price instead (a cent,
    a hundredth of the close). Below BONUS_MAX_PRICE_SHARE of that day's
    stored close, or at most BONUS_MAX_PRICE with no close to compare."""
    if tx.price <= 1e-9:
        return True
    close = closes.on(tx.date)
    if close is not None and close > 0:
        return tx.price <= BONUS_MAX_PRICE_SHARE * close
    return tx.price <= BONUS_MAX_PRICE


def _bonus_shares_recorded(
    event: SplitEvent, trades: list[Transaction], closes: _RawCloses
) -> bool:
    """Whether the split is in the book as a trade for the difference at a
    token price: the way a split is typed by hand without the split form
    (2-for-1 on 6 shares: a BUY of 6 at a cent on the split day). A
    reverse split typed that way is a SELL at a token price. The trade must be
    dated from BONUS_EARLY_DAYS before the split to BONUS_LATE_DAYS after it
    (brokers credit the shares a few days late) and its quantity within
    BONUS_TOLERANCE_SHARES or BONUS_TOLERANCE of (ratio - 1) x the shares
    held before the split (brokers round to whole shares, cash in lieu)."""
    return _bonus_trade(event, trades, closes) is not None


def _bonus_trade(
    event: SplitEvent, trades: list[Transaction], closes: _RawCloses
) -> Transaction | None:
    """The trade _bonus_shares_recorded finds, or None: of several that fit,
    the one dated nearest the split day (then the first entered)."""
    held = sum(_signed(t) for t in trades if t.date < event.date)
    if held <= 1e-9:
        return None
    expected = abs(event.ratio - 1) * held
    kind = (TxType.BUY, TxType.RSU) if event.ratio > 1 else (TxType.SELL,)
    lo = event.date - timedelta(days=BONUS_EARLY_DAYS)
    hi = event.date + timedelta(days=BONUS_LATE_DAYS)
    fits = [
        t for t in trades
        if t.type in kind
        and _token_price(t, closes)
        and t.quantity > 0
        and lo <= t.date <= hi
        and abs(t.quantity - expected) <= max(BONUS_TOLERANCE_SHARES, BONUS_TOLERANCE * expected)
    ]
    if not fits:
        return None
    return min(fits, key=lambda t: (abs((t.date - event.date).days), t.id or 0))


def _apply_would_reopen(event: SplitEvent, trades: list[Transaction]) -> bool:
    """Whether the book shows the position closed today and applying the
    split would leave shares in it. A closed position the trades balance is
    already consistent, whatever basis it was typed on: rescaling the trades
    before the split could only invent shares that were never held. (A book
    whose old-basis buys were sold on the new basis does not balance today,
    and applying the split is what closes it: that one is still offered.)"""
    today = sum(_signed(t) for t in trades)
    after = sum(_signed(t) * (event.ratio if t.date < event.date else 1.0) for t in trades)
    return abs(today) <= 1e-6 and abs(after) > 1e-6


def _raw_closes(db: Session, ticker: str) -> _RawCloses:
    bars = db.execute(
        select(PriceBar.date, PriceBar.close)
        .where(PriceBar.ticker == ticker)
        .order_by(PriceBar.date)
    ).all()
    return _RawCloses(
        [(d, c) for d, c in bars], stored_dividends(db, [ticker]).get(ticker, []),
        fx.ticker_currency(ticker, {}),  # stored currency, else the suffix: offline
    )


def _judge(
    event: SplitEvent,
    before: list[Transaction],
    listed: list[tuple[date, float]],
    known_applied: set[date],
    closes: _RawCloses,
) -> tuple[str, str]:
    """("applied" | "offer" | "check" | "mixed", reason) for one split, from
    the trades dated before it."""
    if abs(math.log(event.ratio)) < MIN_SEPARATION:
        # A ratio this close to 1 (a spin-off, a small consolidation) moves the
        # price less than a normal day does: no trade can show it.
        return "check", "small_ratio"
    priced = [t for t in before if t.price > 0]
    if not priced:
        return "check", "no_priced_trades"
    readings: list[str] = []
    saw_close = False
    for tx in priced:
        close = closes.on(tx.date)
        if close is None or close <= 0:
            continue
        saw_close = True
        later = [(d, r) for d, r in listed if d > tx.date]
        reading = _reading(tx.price / close, later, known_applied, event.date)
        if reading is not None:
            readings.append(reading)
    if not readings:
        return "check", "unclear" if saw_close else "no_prices"
    if all(r == "applied" for r in readings):
        return "applied", ""
    if all(r == "pending" for r in readings):
        return "offer", ""
    return "mixed", "mixed"


def set_offer_dismissed(
    db: Session, ticker: str, day: date, ratio: float, dismissed: bool
) -> bool:
    """Remember (or forget) that the owner turned down the offer for this
    split. Commits. Returns whether anything changed; an applied split is
    never touched."""
    ticker = ticker.strip().upper()
    rows = list(db.scalars(
        select(SplitDecision).where(
            SplitDecision.ticker == ticker, SplitDecision.effective_date == day
        )
    ))
    same = [r for r in rows if math.isclose(r.ratio, ratio, rel_tol=1e-9)]
    if dismissed:
        if same:
            return False
        db.add(SplitDecision(ticker=ticker, effective_date=day, ratio=ratio, status="dismissed"))
    else:
        gone = [r for r in same if r.status == "dismissed"]
        if not gone:
            return False
        for r in gone:
            db.delete(r)
    try:
        db.commit()
    except IntegrityError:  # a second tab dismissed it a moment ago
        db.rollback()
        return False
    return True


def dismissed_offers(db: Session) -> list[SplitDecision]:
    return list(db.scalars(
        select(SplitDecision)
        .where(SplitDecision.status == "dismissed")
        .order_by(SplitDecision.ticker, SplitDecision.effective_date)
    ))
