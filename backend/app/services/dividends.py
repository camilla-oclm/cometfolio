"""Dividends: the suggestions worked out from Yahoo's stored history, and the
Income panel (stage 9, E1).

A SUGGESTION is one ex-date of a ticker on which the book held shares:
shares held x the amount per share, gross. It is never a recorded trade; it
becomes one only when the owner confirms it. Everything here reads the
database only (the stored history of services/actions.py, the trade log, the
decisions and the stored closes): no page read reaches the network.

Who gets a dividend. The shares held are the position from trades dated
strictly BEFORE the ex-date: a buy on the ex-date does not earn it, a sell on
the ex-date still does, and a position closed and reopened earns nothing for
the ex-dates in between.

When a suggestion is not shown:
- a recorded dividend covers it. Recorded dividends carry the PAYMENT date
  and usually the net amount; a suggestion carries the ex-date and the gross
  amount. A record covers a suggestion when it is dated from BEFORE_EX_DAYS
  before the ex-date to AFTER_EX_DAYS after it and its amount is between
  MATCH_MIN_RATIO and MATCH_MAX_RATIO of the gross. Each record covers one
  suggestion only: the nearest ex-date at or before it;
- the owner confirmed it (it is linked to the transaction that created) or
  dismissed it (dividend_decisions);
- the ticker has a split the book may not include yet. Yahoo's amounts are
  on today's split basis and the book's shares may not be, so shares x
  amount would be off by the split ratio: every suggestion of that ticker
  waits until the split is applied or dismissed;
- the amount's unit or currency is not the one the ticker's transactions
  use (a London ticker whose pence/pounds unit is unknown, a dividend Yahoo
  lists in another currency).
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DividendDecision, DividendEvent, PriceBar, Transaction, TxType
from app.services import actions, corporate_actions, fx
from app.services import portfolio as engine

# A recorded dividend is dated on the payment day, a suggestion on the
# ex-date. Payment follows the ex-date by 4 to 32 days for US and Canadian
# large caps (Yahoo's own ex and payment dates, 18 names, 2026-11-17: 10 of
# them over 20 days), about 5 to 8 weeks for London (Shell 39 days, Vodafone
# 56 and 77) and up to about three months in Japan. A few days before the
# ex-date are allowed for a hand-typed date and for the large special
# dividends that go ex the day after they are paid.
BEFORE_EX_DAYS = 7
AFTER_EX_DAYS = 95
# Recorded amount / suggested gross amount. The low end covers tax withheld
# at the source: 15% and 30% (US), about 26% (Germany, Italy), 35%
# (Switzerland), and a second tax taken on what is left (0.65 x 0.74 = 0.48).
# The high end covers rounding and an amount Yahoo later revised down.
MATCH_MIN_RATIO = 0.45
MATCH_MAX_RATIO = 1.15
# Yahoo sometimes moves an ex-date by a day or two after the fact. A decision
# taken on the old date still answers the suggestion on the new one.
DECISION_DATE_SLACK_DAYS = 3

EPS = engine.EPS
SHARE_TYPES = (TxType.BUY, TxType.SELL, TxType.RSU)


@dataclass
class Suggestion:
    ticker: str
    ex_date: date
    shares: float      # held from trades dated before the ex-date
    per_share: float   # in the ticker's main currency unit (pounds, not pence)
    amount: float      # shares x per_share, gross, 2 decimals
    currency: str


@dataclass
class Waiting:
    """A ticker whose suggestions are not shown, and why: "split" (a split
    to apply or dismiss first), "unit" (pence or pounds unknown) or
    "currency" (Yahoo lists the dividend in another currency)."""
    ticker: str
    reason: str
    detail: str = ""


@dataclass
class Book:
    open: list[Suggestion] = field(default_factory=list)
    dismissed: list[Suggestion] = field(default_factory=list)
    # (suggestion, the id of the transaction its Confirm created)
    confirmed: list[tuple[Suggestion, int]] = field(default_factory=list)
    waiting: list[Waiting] = field(default_factory=list)


def in_window(ex_date: date, recorded_on: date) -> bool:
    return (
        ex_date - timedelta(days=BEFORE_EX_DAYS)
        <= recorded_on
        <= ex_date + timedelta(days=AFTER_EX_DAYS)
    )


def in_band(gross: float, recorded: float) -> bool:
    return gross > 0 and MATCH_MIN_RATIO <= recorded / gross <= MATCH_MAX_RATIO


def pair(candidates: list[Suggestion], records: list) -> dict[date, object]:
    """Which record covers which suggestion of ONE ticker: {ex_date: record}.

    ``records`` are objects with ``date``, ``price`` (the amount) and ``id``.
    One to one: each record, oldest first, takes the nearest free ex-date at
    or before its own date that is in the window and the amount band (a
    payment belongs to the last ex-date before it); with none before, the
    nearest one after. So a monthly payer's one record never hides two
    payments, and a missing record leaves its own suggestion open, not the
    next one's."""
    taken: dict[date, object] = {}
    for rec in sorted(records, key=lambda r: (r.date, getattr(r, "id", None) or 0)):
        fits = [
            c for c in candidates
            if c.ex_date not in taken
            and in_window(c.ex_date, rec.date)
            and in_band(c.amount, rec.price)
        ]
        if not fits:
            continue
        before = [c for c in fits if c.ex_date <= rec.date]
        best = max(before, key=lambda c: c.ex_date) if before else min(fits, key=lambda c: c.ex_date)
        taken[best.ex_date] = rec
    return taken


def _candidates(
    ticker: str,
    events: list[DividendEvent],
    trades: list[Transaction],
    today: date,
    old_basis: list[tuple[date, float]] = (),
) -> tuple[list[Suggestion], set[str]]:
    """Every ex-date of ``ticker`` on which the book held shares, with the
    reasons ("unit", "currency") some of its dividends could not be used.

    ``old_basis`` are the ticker's splits the book holds on the old count
    (corporate_actions.classify_splits): Yahoo's amount for an ex-date
    before one of them is on today's basis, the shares held then are not,
    so the amount is scaled back up by its ratio."""
    label = fx.ticker_currency(ticker, {})  # the stored currency, else the suffix: offline
    currency = fx.normalize(label, None)[0]
    state = engine.PortfolioState(positions=defaultdict(engine.Position))
    ordered = sorted(trades, key=lambda t: (t.date, t.id or 0))
    out: list[Suggestion] = []
    unusable: set[str] = set()
    i = 0
    for e in sorted(events, key=lambda e: e.ex_date):
        if e.ex_date > today:
            continue
        while i < len(ordered) and ordered[i].date < e.ex_date:
            engine._apply_tx(state, ordered[i])
            i += 1
        shares = state.positions[ticker].quantity
        if shares <= EPS:
            continue
        # The amount is in the ticker's quote unit unless Yahoo named a
        # currency for the dividend itself; fx.normalize turns pence into
        # pounds, the unit a hand-typed DIVIDEND for this ticker uses.
        event_currency, per_share = fx.normalize(e.currency or label, e.amount)
        if per_share is None:
            unusable.add("unit")
            continue
        if event_currency != currency:
            unusable.add("currency")
            continue
        for split_day, ratio in old_basis:
            if split_day > e.ex_date:
                per_share *= ratio
        amount = round(shares * per_share, 2)
        if amount <= 0:
            continue
        out.append(Suggestion(ticker, e.ex_date, round(shares, 6), per_share, amount, currency))
    return out, unusable


def _decided(
    candidates: list[Suggestion], decisions: list[DividendDecision]
) -> dict[date, DividendDecision]:
    """{ex_date of a candidate: the decision that answers it}. A decision
    answers the candidate on its own ex-date, else the nearest undecided one
    within DECISION_DATE_SLACK_DAYS (Yahoo moved the date)."""
    by_date = {c.ex_date for c in candidates}
    out: dict[date, DividendDecision] = {}
    moved: list[DividendDecision] = []
    for d in decisions:
        if d.ex_date in by_date:
            out[d.ex_date] = d
        else:
            moved.append(d)
    for d in moved:
        near = [
            c.ex_date for c in candidates
            if c.ex_date not in out
            and abs((c.ex_date - d.ex_date).days) <= DECISION_DATE_SLACK_DAYS
        ]
        if near:
            out[min(near, key=lambda day: abs((day - d.ex_date).days))] = d
    return out


def build(db: Session, txs: list[Transaction] | None = None, today: date | None = None) -> Book:
    """The whole picture: what is still to confirm, what was dismissed, what
    was confirmed, and which tickers are waiting."""
    today = today or date.today()
    if txs is None:
        txs = list(db.scalars(select(Transaction)).all())
    events = actions.dividends_by_ticker(db)
    book = Book()
    if not events:
        return book
    live_ids = {t.id for t in txs}
    trades: dict[str, list[Transaction]] = defaultdict(list)
    recorded: dict[str, list[Transaction]] = defaultdict(list)
    for t in txs:
        if t.type in SHARE_TYPES:
            trades[t.ticker].append(t)
        elif t.type == TxType.DIVIDEND:
            recorded[t.ticker].append(t)
    decisions: dict[str, list[DividendDecision]] = defaultdict(list)
    for d in db.scalars(select(DividendDecision)):
        # A confirmation whose transaction is gone answers nothing any more.
        if d.status == "confirmed" and d.transaction_id not in live_ids:
            continue
        decisions[d.ticker].append(d)
    unsettled: dict[str, list[corporate_actions.SplitOffer]] = defaultdict(list)
    offers, old_basis = corporate_actions.classify_splits(db, txs, today)
    for offer in offers:
        unsettled[offer.ticker].append(offer)

    for ticker in sorted(events):
        if not trades.get(ticker):
            continue
        candidates, unusable = _candidates(
            ticker, events[ticker], trades[ticker], today, old_basis.get(ticker, [])
        )
        for reason in sorted(unusable):
            book.waiting.append(Waiting(ticker, reason))
        if not candidates:
            continue
        if ticker in unsettled:
            first = unsettled[ticker][0]
            book.waiting.append(
                Waiting(ticker, "split", f"{first.label} on {first.date.isoformat()}")
            )
            continue
        answers = _decided(candidates, decisions[ticker])
        linked = {d.transaction_id for d in answers.values() if d.status == "confirmed"}
        # Confirmed suggestions and their own transactions are settled; the
        # other records are matched against the rest (dismissed ones too: a
        # record still belongs to its own ex-date, shown or not).
        pool = [
            c for c in candidates
            if c.ex_date not in answers or answers[c.ex_date].status != "confirmed"
        ]
        covered = pair(pool, [r for r in recorded[ticker] if r.id not in linked])
        for c in candidates:
            answer = answers.get(c.ex_date)
            if answer is not None and answer.status == "confirmed":
                book.confirmed.append((c, answer.transaction_id))
            elif c.ex_date in covered:
                continue
            elif answer is not None:
                book.dismissed.append(c)
            else:
                book.open.append(c)
    newest_first = lambda s: (-s.ex_date.toordinal(), s.ticker)  # noqa: E731
    book.open.sort(key=newest_first)
    book.dismissed.sort(key=newest_first)
    return book


def decision_for(db: Session, ticker: str, ex_date: date) -> DividendDecision | None:
    """The stored decision on this ticker and ex-date, if any."""
    return db.scalars(
        select(DividendDecision).where(
            DividendDecision.ticker == ticker, DividendDecision.ex_date == ex_date
        )
    ).first()


def forget_transaction(db: Session, tx_id: int) -> None:
    """The transaction is being deleted (or stopped being this dividend):
    drop the confirmation that points at it, so its suggestion is open
    again. Does not commit."""
    for d in db.scalars(
        select(DividendDecision).where(DividendDecision.transaction_id == tx_id)
    ):
        db.delete(d)


def statement_duplicates(db: Session, rows: list) -> set[int]:
    """Which statement rows are a dividend the owner already confirmed from
    a suggestion: the indexes into ``rows`` (objects with ``ticker``,
    ``type``, ``date``, ``price``). The statement brings the payment the
    confirmation recorded on the ex-date, usually with another date and the
    net amount, so the exact-duplicate check does not see it. Same window,
    band and one-to-one rule as everywhere else."""
    wanted = [(i, r) for i, r in enumerate(rows) if r.type == TxType.DIVIDEND]
    if not wanted:
        return set()
    book = build(db)
    if not book.confirmed:
        return set()
    confirmed: dict[str, set[date]] = defaultdict(set)
    targets: dict[str, list[Suggestion]] = defaultdict(list)
    for suggestion, _ in book.confirmed:
        confirmed[suggestion.ticker].add(suggestion.ex_date)
        targets[suggestion.ticker].append(suggestion)
    # The suggestions no stored record covers are targets too, so a row goes
    # to its own ex-date first and only a row whose ex-date is a confirmed
    # one counts as a duplicate.
    for suggestion in book.open + book.dismissed:
        if suggestion.ticker in confirmed:
            targets[suggestion.ticker].append(suggestion)
    out: set[int] = set()
    by_ticker: dict[str, list[tuple[int, object]]] = defaultdict(list)
    for i, r in wanted:
        by_ticker[r.ticker].append((i, r))
    for ticker, items in by_ticker.items():
        if ticker not in confirmed:
            continue
        taken = pair(targets[ticker], [_Indexed(i, r) for i, r in items])
        out |= {rec.id for ex, rec in taken.items() if ex in confirmed[ticker]}
    return out


@dataclass
class _Indexed:
    """A statement row for ``pair``: its index stands in for the id."""
    id: int
    row: object

    @property
    def date(self) -> date:
        return self.row.date

    @property
    def price(self) -> float:
        return self.row.price


# ---------- the Income panel ----------

MONTHS_SHOWN = 24


class StoredFx:
    """Exchange rates into the base currency from the STORED closes only
    (the price store keeps each currency pair's daily history): the rate on
    a day is the last stored close on or before it, else the first one
    after. None when no close of the pair is stored at all."""

    def __init__(self, db: Session, base_currency: str):
        self.db = db
        self.base = fx.normalize(base_currency, None)[0]
        self._series: dict[str, tuple[list[date], list[float]] | None] = {}

    def _load(self, currency: str) -> tuple[list[date], list[float]] | None:
        if currency not in self._series:
            series = None
            for pair_symbol, invert in (
                (f"{currency}{self.base}=X", False),
                (f"{self.base}{currency}=X", True),
            ):
                rows = self.db.execute(
                    select(PriceBar.date, PriceBar.close)
                    .where(PriceBar.ticker == pair_symbol, PriceBar.close > 0)
                    .order_by(PriceBar.date)
                ).all()
                if rows:
                    series = (
                        [d for d, _ in rows],
                        [1.0 / c if invert else c for _, c in rows],
                    )
                    break
            self._series[currency] = series
        return self._series[currency]

    def rate(self, currency: str, day: date | None = None) -> float | None:
        """``currency`` -> base on ``day`` (the latest stored rate when None)."""
        currency = fx.normalize(currency, None)[0]
        if currency == self.base:
            return 1.0
        series = self._load(currency)
        if series is None:
            return None
        days, rates = series
        if day is None:
            return rates[-1]
        i = bisect.bisect_right(days, day) - 1
        return rates[max(i, 0)]


def _month_keys(today: date, count: int) -> list[str]:
    keys = []
    year, month = today.year, today.month
    for _ in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return keys[::-1]


def income_report(db: Session, base_currency: str, today: date | None = None) -> dict:
    """Recorded dividends per month and per year by ticker, the last 12
    months, an estimate for the next 12, and the yield on cost per holding.
    Recorded amounts convert at the stored rate of their own date."""
    today = today or date.today()
    txs = list(db.scalars(select(Transaction)).all())
    rates = StoredFx(db, base_currency)
    currency_of: dict[str, str] = {}

    def currency(ticker: str) -> str:
        if ticker not in currency_of:
            currency_of[ticker] = fx.normalize(fx.ticker_currency(ticker, {}), None)[0]
        return currency_of[ticker]

    month_keys = _month_keys(today, MONTHS_SHOWN)
    months = {k: defaultdict(float) for k in month_keys}
    years: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    year_ago = today - timedelta(days=365)
    two_years_ago = today - timedelta(days=730)
    last_12m = prior_12m = 0.0
    received_12m: dict[str, float] = defaultdict(float)
    unconverted: set[str] = set()
    count = 0
    for t in txs:
        if t.type != TxType.DIVIDEND:
            continue
        rate = rates.rate(currency(t.ticker), t.date)
        if rate is None:
            unconverted.add(currency(t.ticker))
            continue
        count += 1
        amount = t.price * rate
        years[t.date.year][t.ticker] += amount
        key = f"{t.date.year:04d}-{t.date.month:02d}"
        if key in months:
            months[key][t.ticker] += amount
        if year_ago < t.date <= today:
            last_12m += amount
            received_12m[t.ticker] += amount
        elif two_years_ago < t.date <= year_ago:
            prior_12m += amount

    def period(key, by_ticker: dict[str, float]) -> dict:
        return {
            "key": str(key),
            "total": round(sum(by_ticker.values()), 2),
            "by_ticker": {t: round(v, 2) for t, v in sorted(by_ticker.items())},
        }

    # Tickers by what they paid over the months shown, biggest first: the
    # chart's order.
    window_total: dict[str, float] = defaultdict(float)
    for by_ticker in months.values():
        for t, v in by_ticker.items():
            window_total[t] += v
    for by_ticker in years.values():
        for t in by_ticker:
            window_total.setdefault(t, 0.0)
    tickers = sorted(window_total, key=lambda t: (-window_total[t], t))

    # The next 12 months and the yield on cost, per open position: today's
    # shares x the dividends per share of the last 12 months.
    events = actions.dividends_by_ticker(db)
    unsettled = {o.ticker for o in corporate_actions.split_offers(db, txs, today)}
    positions = engine.open_positions(engine.replay(txs))
    holdings = []
    forward_total = 0.0
    forward_missing = False
    for ticker, pos in sorted(positions.items()):
        label = fx.ticker_currency(ticker, {})
        note = ""
        dps = 0.0
        for e in events.get(ticker, []):
            if not (year_ago < e.ex_date <= today):
                continue
            event_currency, per_share = fx.normalize(e.currency or label, e.amount)
            if per_share is None:
                note = "unit"
            elif event_currency != currency(ticker):
                note = "currency"
            else:
                dps += per_share
        if ticker in unsettled:
            note = "split"
        if dps <= 0 and not note:
            if received_12m.get(ticker, 0.0) <= 0:
                continue  # pays nothing: not a row
            note = "no_history"  # paid, but Yahoo lists no dividend for it
        usable = not note and dps > 0
        forward = round(pos.quantity * dps, 2) if usable else None
        rate = rates.rate(currency(ticker))
        forward_base = round(forward * rate, 2) if forward is not None and rate else None
        if forward is not None and forward_base is None:
            unconverted.add(currency(ticker))
        if forward_base is not None:
            forward_total += forward_base
        elif note or forward is not None:
            forward_missing = True
        holdings.append({
            "ticker": ticker,
            "currency": currency(ticker),
            "shares": round(pos.quantity, 6),
            "dps_12m": round(dps, 6) if usable else None,
            "forward": forward,
            "forward_base": forward_base,
            "yield_on_cost_pct": (
                round(dps / pos.avg_cost * 100, 2) if usable and pos.avg_cost > EPS else None
            ),
            "received_12m": round(received_12m.get(ticker, 0.0), 2),
            "note": note,
        })
    holdings.sort(key=lambda h: (-(h["forward_base"] or 0.0), h["ticker"]))

    return {
        "base_currency": rates.base,
        "months": [period(k, months[k]) for k in month_keys],
        "years": [period(y, years[y]) for y in sorted(years)],
        "tickers": tickers,
        "recorded_count": count,
        "last_12m": round(last_12m, 2),
        "prior_12m": round(prior_12m, 2),
        "forward_12m": round(forward_total, 2) if holdings else None,
        # Some holding's estimate is left out of forward_12m (see its note).
        "forward_incomplete": forward_missing,
        "holdings": holdings,
        # Currencies with no stored exchange rate: their amounts are left out.
        "unconverted": sorted(unconverted),
    }
