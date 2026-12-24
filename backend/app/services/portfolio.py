"""Portfolio engine: positions, P&L and value history from raw transactions.

Pure computation over transaction lists — market data (quotes, FX) enters
only through the market_data/fx service modules so tests can stub them.

Cost basis uses the average-cost method; sells realize P&L against the
average cost at the time of sale. Fees increase cost on buys and reduce
proceeds on sells. DIVIDEND rows store the total cash amount in `price`.

Currency model: market values are converted to the user's base currency at
current FX rates; cost basis converts each lot at its purchase-date rate
(daily FX series, store-backed). Unrealized P&L therefore decomposes
exactly into `price_pnl` (price moves, valued at today's rate) plus
`fx_pnl` (currency moves on the invested cost). When FX history is
unavailable, cost falls back to current rates and fx_pnl reads 0.

Holdings with no live price (or no FX rate) are EXCLUDED from value and
unrealized-P&L totals and reported via `unpriced_*` fields — missing data
must never masquerade as a loss.

The builders that value the book over time (history, performance,
contribution, share card, Risk) multiply shares by STORED closes, which are
adjusted for splits and dividends: they read the log and the closes through
services/stored_basis.py first. Holdings and the summary use live quotes and
the log as it is.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from typing import Callable

from app.models import Transaction, TxType, is_outside_money
from app.schemas import (
    AllocationSlice,
    HistoryPoint,
    Holding,
    PerformancePoint,
    PortfolioSummary,
    ShareBucket,
    ShareCardData,
    ShareDay,
    ShareHoldingValue,
    SharePoint,
    ShareSector,
)
from app.services import corporate_actions, fx, market_data, stored_basis
from app.services.quotes import (
    close_state,
    day_reference_price,
    display_currency,
    extended_state,
    quote_state,
    session_asof,
)

EPS = 1e-9


def _fallback_sector(ticker: str) -> str:
    """Guess a sector when yfinance provides none (a share class like BRK-B
    must NOT be labeled Crypto)."""
    return "Crypto" if market_data.is_crypto_pair(ticker) else "Other"


@dataclass
class Position:
    quantity: float = 0.0
    cost_basis: float = 0.0  # total, in the ticker's quote currency
    # Remaining cost by acquisition date (sums to cost_basis). Under the
    # average-cost method a sell removes the same fraction from every lot,
    # so each date's share survives proportionally — this is what lets us
    # convert cost at purchase-date FX rates.
    cost_by_date: dict[date, float] = field(default_factory=dict)

    @property
    def avg_cost(self) -> float:
        return self.cost_basis / self.quantity if self.quantity > EPS else 0.0


@dataclass
class PortfolioState:
    positions: dict[str, Position] = field(default_factory=dict)
    realized_by_ticker: dict[str, float] = field(default_factory=dict)
    dividends_by_ticker: dict[str, float] = field(default_factory=dict)

    @property
    def realized_pnl(self) -> float:
        return sum(self.realized_by_ticker.values())

    @property
    def dividends(self) -> float:
        return sum(self.dividends_by_ticker.values())


def _apply_tx(state: PortfolioState, tx: Transaction) -> None:
    """Apply one transaction to a running state — replay()'s per-row step,
    shared with the incremental daily_cost_basis walk. Callers must feed
    transactions in (date, id) order; state.positions must be a defaultdict."""
    pos = state.positions[tx.ticker]
    if tx.type in (TxType.BUY, TxType.RSU):  # RSU: a buy paid in kind
        pos.quantity += tx.quantity
        cost_in = tx.quantity * tx.price + tx.fees
        pos.cost_basis += cost_in
        pos.cost_by_date[tx.date] = pos.cost_by_date.get(tx.date, 0.0) + cost_in
    elif tx.type == TxType.SELL:
        qty = min(tx.quantity, pos.quantity)  # tolerate over-sells gracefully
        if qty > EPS:
            cost_out = qty * pos.avg_cost
            proceeds = qty * tx.price - tx.fees
            state.realized_by_ticker[tx.ticker] = (
                state.realized_by_ticker.get(tx.ticker, 0.0) + proceeds - cost_out
            )
            if pos.cost_basis > EPS:
                keep = 1.0 - cost_out / pos.cost_basis
                for d in pos.cost_by_date:
                    pos.cost_by_date[d] *= keep
            pos.quantity -= qty
            pos.cost_basis -= cost_out
            if pos.quantity <= EPS:
                pos.quantity = 0.0
                pos.cost_basis = 0.0
                pos.cost_by_date.clear()
    elif tx.type == TxType.DIVIDEND:
        state.dividends_by_ticker[tx.ticker] = (
            state.dividends_by_ticker.get(tx.ticker, 0.0) + tx.price
        )


def replay(transactions: list[Transaction]) -> PortfolioState:
    """Replay transactions chronologically into current positions + realized P&L."""
    state = PortfolioState(positions=defaultdict(Position))
    for tx in sorted(transactions, key=lambda t: (t.date, t.id or 0)):
        _apply_tx(state, tx)
    return state


def open_positions(state: PortfolioState) -> dict[str, Position]:
    return {t: p for t, p in state.positions.items() if p.quantity > EPS}


OVERSELL_TOLERANCE = 1e-6


def oversold_sells(transactions) -> list[tuple[object, float]]:
    """Every SELL that exceeds the position held at that point of the replay,
    as (row, how far over). Works on anything with ticker/type/date/quantity/
    price/fees (stored rows or importer rows); rows are walked in (date, id)
    order, the same walk the holdings use. Read-only: the replay's clamping
    of an over-sell is left as it is."""
    state = PortfolioState(positions=defaultdict(Position))
    out: list[tuple[object, float]] = []
    for tx in sorted(transactions, key=lambda t: (t.date, getattr(t, "id", None) or 0)):
        if tx.type == TxType.SELL:
            over = tx.quantity - state.positions[tx.ticker].quantity
            if over > OVERSELL_TOLERANCE:
                out.append((tx, over))
        _apply_tx(state, tx)
    return out


def quantity_held_on(
    transactions: list[Transaction], ticker: str, on: date, row_id: int | None = None
) -> float:
    """Shares of `ticker` held when the replay gets to a row dated `on`: the
    days before it, and of that day the rows with a lower id. A new row
    (`row_id` None) will have the highest id, so the whole day comes before
    it; a row being edited keeps its id, hence its place, and is left out."""
    state = PortfolioState(positions=defaultdict(Position))
    for tx in sorted(transactions, key=lambda t: (t.date, t.id or 0)):
        if tx.ticker != ticker or tx.date > on or tx.id == row_id:
            continue
        if tx.date == on and row_id is not None and (tx.id or 0) > row_id:
            continue
        _apply_tx(state, tx)
    return state.positions[ticker].quantity


def transaction_outcomes(
    transactions: list[Transaction], last_closes: dict[str, float] | None = None
) -> dict[int, dict[str, float]]:
    """Per-transaction P&L for the Transactions table, replayed with the
    same average-cost walk the holdings come from. A SELL gets the sale's
    realized P&L against the cost basis it removed (native currency + %);
    a BUY gets the price-only move from its purchase price to the last
    stored close in ``last_closes`` (a "was this entry good" stat — under
    average cost a lot has no separate accounting P&L once sells happen);
    a DIVIDEND gets nothing — its amount already IS the income. Offline by
    construction: closes come from the caller, never a live quote.

    The sell math mirrors _apply_tx's SELL branch — keep them in lockstep."""
    state = PortfolioState(positions=defaultdict(Position))
    out: dict[int, dict[str, float]] = {}
    for tx in sorted(transactions, key=lambda t: (t.date, t.id or 0)):
        if tx.type == TxType.SELL and tx.id is not None:
            pos = state.positions[tx.ticker]
            qty = min(tx.quantity, pos.quantity)
            if qty > EPS and pos.avg_cost > EPS:
                cost_out = qty * pos.avg_cost
                realized = qty * tx.price - tx.fees - cost_out
                out[tx.id] = {
                    "realized_pnl": round(realized, 2),
                    "realized_pnl_pct": round(realized / cost_out * 100, 2),
                }
        elif tx.type in (TxType.BUY, TxType.RSU) and tx.id is not None and last_closes:
            close = last_closes.get(tx.ticker)
            if close is not None and tx.price > EPS:
                out[tx.id] = {"since_pct": round((close / tx.price - 1) * 100, 2)}
        _apply_tx(state, tx)
    for tx, over in oversold_sells(transactions):
        if tx.id is not None:
            out.setdefault(tx.id, {})["oversold_by"] = round(over, 6)
    return out


def _rate_on(series: pd.Series | None, d: date, fallback: float) -> float:
    """FX rate on (or last before) `d`, clamped to the series edges."""
    if series is None:
        return fallback
    idx = series.index.searchsorted(pd.Timestamp(d), side="right") - 1
    return float(series.iloc[max(idx, 0)])


def _historical_fx(
    positions: dict[str, Position], currencies: dict[str, str], base_currency: str
) -> dict[str, pd.Series | None]:
    """One daily rate series per foreign currency, spanning every lot date."""
    starts: dict[str, date] = {}
    for ticker, pos in positions.items():
        ccy = currencies[ticker]
        if ccy == base_currency or not pos.cost_by_date:
            continue
        first = min(pos.cost_by_date)
        if first < starts.get(ccy, date.max):
            starts[ccy] = first
    return _fx_series_from(starts, base_currency)


def _fx_series_from(
    starts: dict[str, date], base_currency: str
) -> dict[str, pd.Series | None]:
    """One daily rate series per foreign currency, from each currency's start."""
    series: dict[str, pd.Series | None] = {}
    for ccy, first in starts.items():
        s = fx.get_rate_series(ccy, base_currency, first.isoformat())
        if s is not None:
            s = s.dropna()
        series[ccy] = s if s is not None and not s.empty else None
    return series


def xirr(flows: list[tuple[date, float]]) -> float | None:
    """Annualized money-weighted return: the discount rate at which the dated
    flows (money invested negative, money received / current value positive)
    have zero NPV. None when the flows can't define one — single sign,
    sub-day span, or no root in the search bracket."""
    dated = sorted((d, cf) for d, cf in flows if abs(cf) > EPS)
    if not dated or (dated[-1][0] - dated[0][0]).days < 1:
        return None
    if len({cf > 0 for _, cf in dated}) < 2:
        return None
    # Valued at the LAST flow's date, not the first: the root is the same, and
    # near a rate of -100% a flow of fifty years ago stays a number instead of
    # overflowing.
    last = dated[-1][0]
    terms = [((last - d).days / 365.25, cf) for d, cf in dated]

    def npv(rate: float) -> float:
        return sum(cf * (1.0 + rate) ** t for t, cf in terms)

    lo, hi = -0.999999, 1000.0
    f_lo = npv(lo)
    if f_lo * npv(hi) > 0:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2.0
        if npv(mid) * f_lo > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _mwr_pct(flows: list[tuple[date, float]]) -> tuple[float | None, bool]:
    """Money-weighted return % for the flows, plus whether it's annualized.
    Spans under a year report the cumulative period return instead — the
    GIPS convention; annualizing a short hot streak exaggerates it."""
    rate = xirr(flows)
    if rate is None:
        return None, False
    dated = [d for d, cf in flows if abs(cf) > EPS]
    years = (max(dated) - min(dated)).days / 365.25
    if years < 1.0:
        return round(((1.0 + rate) ** years - 1.0) * 100.0, 2), False
    return round(rate * 100.0, 2), True


def _current_episode(txs: list[Transaction]) -> list[Transaction]:
    """One ticker's transactions since its position was last flat, from the
    buy that reopened it. Earlier round-trips belong to realized P&L and the
    whole-history figure — not to the open position's own return — and so
    does a dividend of theirs that was paid after the last sale: as the first
    flow it would be money received before anything was invested."""
    ordered = sorted(txs, key=lambda t: (t.date, t.id or 0))
    qty = 0.0
    start = 0
    for i, t in enumerate(ordered):
        if t.type in (TxType.BUY, TxType.RSU):
            if qty <= EPS:
                start = i
            qty += t.quantity
        elif t.type == TxType.SELL:
            qty -= min(t.quantity, qty)
            if qty <= EPS:
                qty = 0.0
                start = i + 1  # until a buy reopens it
    return ordered[start:]


def _xirr_flows_by_ticker(
    txs: list[Transaction], currencies: dict[str, str], base_currency: str
) -> dict[str, list[tuple[date, float]]]:
    """Dated cash flows per ticker in the base currency, converted at each
    transaction date's FX rate (current rate when history is unavailable). A
    ticker with neither is left out: 1:1 is no rate.
    GBp transactions are entered in GBP (main unit) per the docs, so only
    FX conversion applies — get_rate_series normalizes the label."""
    starts: dict[str, date] = {}
    for tx in txs:
        ccy = currencies[tx.ticker]
        if ccy != base_currency and tx.date < starts.get(ccy, date.max):
            starts[ccy] = tx.date
    series = _fx_series_from(starts, base_currency)
    current: dict[str, float | None] = {}
    flows: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for tx in txs:
        ccy = currencies[tx.ticker]
        rate = 1.0
        if ccy != base_currency:
            if ccy not in current:
                current[ccy] = fx.get_rate(ccy, base_currency)
            if series.get(ccy) is None and not current[ccy]:
                continue
            rate = _rate_on(series.get(ccy), tx.date, current[ccy] or 0.0)
        if tx.type in (TxType.BUY, TxType.RSU):
            # RSU: capital contributed in kind at the vest price — an
            # outflow to XIRR, or granted stock would read as pure return.
            amount = -(tx.quantity * tx.price + tx.fees)
        elif tx.type == TxType.SELL:
            amount = tx.quantity * tx.price - tx.fees
        else:  # DIVIDEND: total cash received lives in `price`
            amount = tx.price
        flows[tx.ticker].append((tx.date, amount * rate))
    return flows


def build_holdings(
    transactions: list[Transaction], base_currency: str = "USD"
) -> list[Holding]:
    """Current holdings: native price/cost plus base-currency value and P&L,
    with unrealized P&L split into price effect and FX effect."""
    state = replay(transactions)
    positions = open_positions(state)
    if not positions:
        return []

    quotes = market_data.get_quotes(list(positions))
    infos = {t: market_data.get_info(t) for t in positions}
    currencies = {t: display_currency(t, infos.get(t, {})) for t in positions}
    hist_fx = _historical_fx(positions, currencies, base_currency)

    holdings: list[Holding] = []
    total_base_value = 0.0
    for ticker, pos in positions.items():
        info = infos.get(ticker, {})
        ccy, price, day_pct = quote_state(ticker, quotes.get(ticker, {}), info)
        last_close, session = close_state(ticker, quotes.get(ticker, {}), info)
        rate = fx.get_rate(ccy, base_currency)

        mv_base = price * pos.quantity * rate if price is not None and rate else None
        cost_base = None
        price_pnl = fx_pnl = None
        if rate:
            # Each lot converts at its purchase-date rate (current rate when
            # no FX history is available, which zeroes the FX effect).
            series = hist_fx.get(ccy)
            cost_base = sum(
                c * _rate_on(series, d, rate) for d, c in pos.cost_by_date.items()
            )
            if mv_base is not None:
                price_pnl = mv_base - pos.cost_basis * rate
                fx_pnl = pos.cost_basis * rate - cost_base
        if mv_base is not None:
            total_base_value += mv_base

        holdings.append(
            Holding(
                ticker=ticker,
                name=info.get("shortName") or info.get("longName") or "",
                sector=info.get("sector") or _fallback_sector(ticker),
                currency=ccy,
                quantity=round(pos.quantity, 6),
                avg_cost=round(pos.avg_cost, 4),
                cost_basis=round(pos.cost_basis, 2),
                last_price=price,
                last_close=last_close,
                session=session,
                extended=extended_state(quotes.get(ticker, {})),
                fx_rate=rate,
                cost_basis_base=round(cost_base, 2) if cost_base is not None else None,
                market_value=round(mv_base, 2) if mv_base is not None else None,
                day_change_pct=day_pct,
                unrealized_pnl=round(mv_base - cost_base, 2)
                if mv_base is not None and cost_base is not None
                else None,
                unrealized_pnl_pct=round((mv_base / cost_base - 1) * 100, 2)
                if mv_base is not None and cost_base is not None and cost_base > EPS
                else None,
                price_pnl=round(price_pnl, 2) if price_pnl is not None else None,
                fx_pnl=round(fx_pnl, 2) if fx_pnl is not None else None,
            )
        )

    # Money-weighted return per open position: the current episode's flows
    # (since the position was last flat) plus its current value today.
    by_ticker: dict[str, list[Transaction]] = defaultdict(list)
    for t in transactions:
        if t.ticker in positions:
            by_ticker[t.ticker].append(t)
    episode_txs = [t for txs in by_ticker.values() for t in _current_episode(txs)]
    flow_map = _xirr_flows_by_ticker(episode_txs, currencies, base_currency)
    today = date.today()
    for h in holdings:
        if h.market_value is not None:
            h.xirr_pct, h.xirr_annualized = _mwr_pct(
                flow_map[h.ticker] + [(today, h.market_value)]
            )

    for h in holdings:
        if total_base_value > EPS and h.market_value is not None:
            h.weight_pct = h.market_value / total_base_value * 100

    holdings.sort(key=lambda h: h.market_value or 0, reverse=True)
    return holdings


# How far back a trade may belong to the session a quote is about: a long
# weekend, and a few days of a name that stopped trading.
RECENT_TRADE_DAYS = 7


def recently_traded(
    transactions: list[Transaction], today: date | None = None
) -> dict[str, list[Transaction]]:
    """The tickers bought or sold in the last RECENT_TRADE_DAYS, each with
    all its share trades. The day change needs a quote for them even once
    they are sold out (the 15-minute refresh keeps them warm)."""
    since = (today or date.today()) - timedelta(days=RECENT_TRADE_DAYS)
    trades = [t for t in transactions if t.type != TxType.DIVIDEND]
    recent = {t.ticker for t in trades if t.date >= since}
    out: dict[str, list[Transaction]] = {ticker: [] for ticker in recent}
    for t in trades:
        if t.ticker in recent:
            out[t.ticker].append(t)
    return out


def _session_day(quote: dict) -> date:
    """The session a quote's price and previous close belong to: on a Sunday
    that is Friday. From the latest print, else (daily bars only) the last
    bar; today for a quote that names neither."""
    day = session_asof(quote)
    if day is None and quote.get("daily"):
        day = date.fromisoformat(max(quote["daily"]))
    return day or date.today()


def _session_move(
    trades: list[Transaction], day: date, ref: float, prev: float | None
) -> tuple[float, float] | None:
    """(what one ticker's shares earned in the session of `day`, what that is
    measured on), in its own currency, when it was traded that day: shares
    bought count from their trade price, shares sold up to the sale price,
    the rest from the previous close; the base is what was held at that close
    plus what was bought. Fees are left out, as in the row's own figure, and
    trades dated after the session are no part of it.

    Extra shares typed at a token price (a split entered by hand, the day
    Yahoo may not list it yet) are no purchase: they count as held all day.
    None when shares were held at a previous close nobody knows."""
    trades = [t for t in trades if t.date <= day]
    eff_sell = _effective_sell_quantities(trades)
    held = bought = paid = sold = got = 0.0
    for t in trades:
        buy = t.type in (TxType.BUY, TxType.RSU)
        qty = t.quantity if buy else eff_sell.get(id(t), 0.0)
        held += qty if buy else -qty
        if t.date != day or t.price <= corporate_actions.BONUS_MAX_PRICE_SHARE * ref:
            continue
        if buy:
            bought, paid = bought + qty, paid + qty * t.price
        else:
            sold, got = sold + qty, got + qty * t.price
    before = held - bought + sold
    if before <= EPS:
        before = prev = 0.0
    elif prev is None:
        return None
    return held * ref + got - before * prev - paid, before * prev + paid


def build_summary(
    transactions: list[Transaction], base_currency: str = "USD"
) -> PortfolioSummary:
    state = replay(transactions)
    holdings = build_holdings(transactions, base_currency)

    def is_priced(h: Holding) -> bool:
        return h.market_value is not None and h.cost_basis_base is not None

    priced = [h for h in holdings if is_priced(h)]
    unpriced = [h for h in holdings if not is_priced(h)]

    total_value = sum(h.market_value for h in priced)
    priced_cost = sum(h.cost_basis_base for h in priced)
    # Invested capital: include unpriced holdings whose FX is known.
    total_cost = priced_cost + sum(
        h.cost_basis_base for h in unpriced if h.cost_basis_base is not None
    )
    unrealized = total_value - priced_cost
    price_pnl = sum(h.price_pnl for h in priced if h.price_pnl is not None)
    fx_pnl = sum(h.fx_pnl for h in priced if h.fx_pnl is not None)

    # Per holding: day change = qty*(ref-prev) = ref_value * pct/(100+pct),
    # where ref is the print the row's day_change_pct was measured to — the
    # live price, or on a closed session the official close (the
    # day_reference_price rule the rows use, so the Today card agrees with
    # the table instead of pricing Friday's after-hours drift into it).
    # A name traded in that session is worked out from its trades instead
    # (_session_move): shares bought at noon did not earn the morning.
    recent = recently_traded(transactions)
    recent_quotes = market_data.get_quotes(sorted(recent)) if recent else {}
    day_change = at_reference = 0.0
    traded_change = traded_base = 0.0
    for h in holdings:
        if h.market_value is None or not h.last_price:
            continue
        ref = day_reference_price(h.session, h.last_close, h.last_price)
        known = h.day_change_pct is not None and h.day_change_pct > -100
        if h.ticker in recent:
            day = _session_day(recent_quotes.get(h.ticker, {}))
            if any(t.date >= day for t in recent[h.ticker]):
                prev = ref / (1 + h.day_change_pct / 100) if known else None
                move = _session_move(recent[h.ticker], day, ref, prev)
                if move is not None:
                    traded_change += move[0] * h.fx_rate
                    traded_base += move[1] * h.fx_rate
                    continue
        ref_value = h.market_value * ref / h.last_price
        at_reference += ref_value
        if known:
            day_change += ref_value * h.day_change_pct / (100 + h.day_change_pct)
    # Names sold out in their latest session: no holding any more, but the
    # session was theirs too, up to the sale.
    for ticker in sorted(set(recent) - {h.ticker for h in holdings}):
        q = recent_quotes.get(ticker, {})
        day = _session_day(q)
        if not any(t.date == day for t in recent[ticker]):
            continue
        ccy, price, day_pct = quote_state(ticker, q)
        close, session = close_state(ticker, q)
        ref = day_reference_price(session, close, price)
        rate = fx.get_rate(ccy, base_currency)
        if not ref or not rate:
            continue
        prev = ref / (1 + day_pct / 100) if day_pct is not None and day_pct > -100 else None
        move = _session_move(recent[ticker], day, ref, prev)
        if move is not None:
            traded_change += move[0] * rate
            traded_base += move[1] * rate
    prev_value = at_reference - day_change + traded_base
    day_change += traded_change

    # Portfolio money-weighted return over the full history — closed
    # positions and dividends included, unpriced holdings excluded entirely
    # (their buys with no terminal value would read as a total loss).
    unpriced_set = {h.ticker for h in unpriced}
    included = [t for t in transactions if t.ticker not in unpriced_set]
    xirr_pct = xirr_since = None
    xirr_annualized = False
    if included:
        ccys = {h.ticker: h.currency for h in holdings}
        for t in included:
            ccys.setdefault(t.ticker, display_currency(t.ticker))
        flow_map = _xirr_flows_by_ticker(included, ccys, base_currency)
        flows = [f for fl in flow_map.values() for f in fl]
        flows += [(date.today(), h.market_value) for h in priced]
        xirr_pct, xirr_annualized = _mwr_pct(flows)
        xirr_since = min((t.date for t in included if t.ticker in flow_map), default=None)

    # Realized P&L and dividends accrue in each ticker's quote currency;
    # convert at current rates. An amount with no rate is left out and its
    # ticker named, like an unpriced holding: 100,000 yen are not 100,000
    # dollars.
    unconverted: set[str] = set()

    def to_base(amounts: dict[str, float]) -> float:
        total = 0.0
        for ticker, amount in amounts.items():
            rate = fx.get_rate(display_currency(ticker), base_currency)
            if rate:
                total += amount * rate
            else:
                unconverted.add(ticker)
        return total

    realized, dividends = to_base(state.realized_by_ticker), to_base(state.dividends_by_ticker)

    return PortfolioSummary(
        base_currency=base_currency,
        total_value=round(total_value, 2),
        total_cost_basis=round(total_cost, 2),
        unrealized_pnl=round(unrealized, 2),
        unrealized_pnl_pct=round(unrealized / priced_cost * 100, 2)
        if priced_cost > EPS
        else 0.0,
        unrealized_price_pnl=round(price_pnl, 2),
        unrealized_fx_pnl=round(fx_pnl, 2),
        realized_pnl=round(realized, 2),
        dividends=round(dividends, 2),
        xirr_pct=xirr_pct,
        xirr_annualized=xirr_annualized,
        xirr_since=xirr_since,
        day_change=round(day_change, 2),
        day_change_pct=round(day_change / prev_value * 100, 2) if prev_value > EPS else 0.0,
        holdings_count=len(holdings),
        unpriced_count=len(unpriced),
        unpriced_tickers=[h.ticker for h in unpriced],
        unconverted_tickers=sorted(unconverted),
    )


def _effective_sell_quantities(transactions: list[Transaction]) -> dict[int, float]:
    """Map id(tx) -> the quantity actually sold for each SELL, clamped to the
    shares held at that point — mirroring replay()'s over-sell tolerance.

    The value-history and TWR builders must agree with holdings: without this,
    a tolerated over-sell (BUY 5, SELL 10) subtracts phantom shares, so the
    negative carry swallows a later re-buy from the charts and TWR records
    proceeds for shares never held (a fake return spike)."""
    held: dict[str, float] = defaultdict(float)
    eff: dict[int, float] = {}
    for tx in sorted(transactions, key=lambda t: (t.date, t.id or 0)):
        if tx.type in (TxType.BUY, TxType.RSU):
            held[tx.ticker] += tx.quantity
        elif tx.type == TxType.SELL:
            sold = max(min(tx.quantity, held[tx.ticker]), 0.0)
            eff[id(tx)] = sold
            held[tx.ticker] -= sold
    return eff


def daily_quantities(transactions: list[Transaction], index: pd.DatetimeIndex) -> pd.DataFrame:
    """Shares held per ticker for each day in `index` (columns = tickers)."""
    tickers = sorted({t.ticker for t in transactions if t.type != TxType.DIVIDEND})
    qty = pd.DataFrame(0.0, index=index, columns=tickers)
    eff_sell = _effective_sell_quantities(transactions)
    for tx in sorted(transactions, key=lambda t: (t.date, t.id or 0)):
        if tx.type == TxType.DIVIDEND:
            continue
        ts = pd.Timestamp(tx.date)
        delta = (
            tx.quantity
            if tx.type in (TxType.BUY, TxType.RSU)
            else -eff_sell.get(id(tx), 0.0)
        )
        qty.loc[qty.index >= ts, tx.ticker] += delta
    return qty.clip(lower=0)


def daily_cost_basis(transactions: list[Transaction], index: pd.DatetimeIndex) -> pd.DataFrame:
    """Cost basis per ticker per day (native currency), replayed cumulatively.

    One incremental pass: replay() is pure in-order accumulation, so advancing
    a single running state across the sorted ledger (via the shared _apply_tx
    step) and snapshotting it at each index date yields exactly the
    replay-from-scratch series in O(days + txs) instead of O(days x txs)."""
    tickers = sorted({t.ticker for t in transactions if t.type != TxType.DIVIDEND})
    txs = sorted(transactions, key=lambda t: (t.date, t.id or 0))
    rows = []
    i = 0
    state = PortfolioState(positions=defaultdict(Position))
    for day in index:
        while i < len(txs) and pd.Timestamp(txs[i].date) <= day:
            _apply_tx(state, txs[i])
            i += 1
        positions = open_positions(state)
        rows.append({t: positions[t].cost_basis if t in positions else 0.0
                     for t in tickers})
    return pd.DataFrame(rows, index=index, columns=tickers).fillna(0.0)


@dataclass
class _MarketFrame:
    """Daily portfolio series in base currency plus FX machinery, shared by
    the value-history, performance and share-card builders."""
    index: pd.DatetimeIndex
    value: pd.Series                      # portfolio market value
    value_by: pd.DataFrame                # per-ticker market value (sums to value)
    cost: pd.Series | None                # cost basis (None when not requested)
    bench: pd.Series | None               # benchmark closes (converted, raw)
    factor: Callable[[str], pd.Series]    # symbol -> daily FX factor to base
    currencies: dict[str, str]            # symbol -> quote currency label
    # The days something other than a 7-day ticker (a crypto pair) traded,
    # the benchmark included; every day when there is nothing else at all.
    market_days: pd.DatetimeIndex
    every_day: bool                       # the book holds 7-day tickers only


def _market_frame(
    txs: list[Transaction], benchmark: str, base_currency: str,
    with_cost: bool = True,
    dividends: dict[str, list[tuple[date, float]]] | None = None,
) -> _MarketFrame | None:
    """`txs` are on the stored closes' basis already (StoredBasis.trades).
    `dividends` (StoredBasis.dividends) are taken back out of the closes the
    book is valued on; the benchmark keeps them, it is a total return."""
    if not txs:
        return None
    first = min(t.date for t in txs)
    start = (first - timedelta(days=5)).isoformat()
    tickers = sorted({t.ticker for t in txs})

    closes = market_data.get_close_series(sorted({*tickers, benchmark}), start=start)
    if closes.empty:
        return None
    currencies = {t: fx.ticker_currency(t) for t in tickers + [benchmark]}
    listed = [c for c in closes.columns if not market_data.is_crypto_pair(c)]
    market_days = closes.index[closes[listed].notna().any(axis=1)] if listed else closes.index
    # Before the gaps are filled: a day a ticker did not trade carries what
    # it last really closed at.
    real = {
        t: stored_basis.without_dividends(closes[t], paid, currencies[t]).ffill()
        for t, paid in (dividends or {}).items()
        if t in tickers and t in closes.columns
    }
    closes = closes.ffill()
    closes = closes[closes.index >= pd.Timestamp(first)]
    if closes.empty:
        return None

    # Daily FX factor per symbol: quote currency -> base, aligned to `closes`.
    ones = pd.Series(1.0, index=closes.index)
    factor_cache: dict[str, pd.Series] = {}

    def factor(symbol: str) -> pd.Series:
        ccy, _ = fx.normalize(currencies.get(symbol), None)
        if ccy == base_currency:
            return ones
        if ccy not in factor_cache:
            series = fx.get_rate_series(ccy, base_currency, start)
            factor_cache[ccy] = (
                series.reindex(closes.index).ffill().bfill()
                if series is not None
                else ones  # FX unavailable: keep native (best effort)
            )
        return factor_cache[ccy]

    # Main units per quoted unit (0.01 for pence), through fx.normalize like
    # every other conversion. None when a London ticker's unit is unknown
    # (no info, nothing stored): that ticker is left out like one with no
    # price column, i.e. unpriced, never valued on a guess.
    unit = {s: fx.normalize(currencies[s], 1.0)[1] for s in currencies}

    def scaled_close(symbol: str) -> pd.Series:
        return closes[symbol] * unit[symbol]

    def real_close(symbol: str) -> pd.Series:
        own = real.get(symbol)
        return scaled_close(symbol) if own is None else own.reindex(closes.index) * unit[symbol]

    held = [t for t in tickers if t in closes.columns and unit[t] is not None]
    qty = daily_quantities(txs, closes.index)[held]
    # Zero each term on days the position is flat: a ticker listed after
    # portfolio inception has leading-NaN closes, and 0*NaN = NaN would
    # otherwise poison the whole day's value (NaN chart point, flattened TWR).
    value_by = pd.DataFrame(
        {t: (qty[t] * real_close(t) * factor(t)).where(qty[t] > EPS, 0.0) for t in held},
        index=closes.index,
    )
    # skipna=False: a position HELD before its price history starts (a
    # mis-dated entry, a mapping whose vendor data begins late) must keep
    # the day's total NaN — value unknowable, TWR pauses via the prev>EPS
    # mask, history skips the day. The default skipna would silently drop
    # the holding instead, booking its buy flow as a fake loss and
    # permanently distorting the TWR chain.
    value = value_by.sum(axis=1, skipna=False) if held else pd.Series(0.0, index=closes.index)
    cost = None
    if with_cost:  # only build_history reads it — the TWR path skips the work
        cost_native = daily_cost_basis(txs, closes.index)
        cost = sum(
            (cost_native[t] * factor(t) for t in held),
            start=pd.Series(0.0, index=closes.index),
        )

    bench = None
    if (
        benchmark in closes.columns
        and unit[benchmark] is not None
        and not closes[benchmark].dropna().empty
    ):
        bench = (scaled_close(benchmark) * factor(benchmark)).dropna()

    return _MarketFrame(
        index=closes.index, value=value, value_by=value_by, cost=cost, bench=bench,
        factor=factor, currencies=currencies,
        market_days=market_days[market_days >= closes.index[0]],
        every_day=bool(held) and all(market_data.is_crypto_pair(t) for t in held),
    )


def build_history(
    transactions: list[Transaction],
    benchmark: str = "SPY",
    base_currency: str = "USD",
    cash_flows: list | None = None,
) -> list[HistoryPoint]:
    """Daily portfolio value in the base currency since the first transaction,
    with a benchmark line indexed to the portfolio's starting value and,
    when cash flows are recorded, the cumulative net-deposited line."""
    basis = stored_basis.load(transactions)
    txs = [t for t in basis.trades(transactions) if t.type != TxType.DIVIDEND]
    frame = _market_frame(txs, benchmark, base_currency, dividends=basis.dividends)
    if frame is None:
        return []

    bench_series = None
    if frame.bench is not None:
        first_val = frame.value.loc[frame.value > EPS]
        if not first_val.empty:
            bench = frame.bench[frame.bench.index >= first_val.index[0]]
            if not bench.empty:
                bench_series = bench / bench.iloc[0] * first_val.iloc[0]

    # Net external cash over time: each deposit/withdrawal converted at its
    # own date's rate (a step up the day it lands; a flow predating the
    # chart counts from day one). The whole line is dropped rather than
    # drawn wrong when any flow's currency can't be converted.
    net_series = None
    cash_flows = [f for f in cash_flows or [] if is_outside_money(f)]
    if cash_flows:
        deltas = pd.Series(0.0, index=frame.index)
        rate_series: dict[str, pd.Series | None] = {}
        earliest = min(
            [f.date for f in cash_flows] + [frame.index[0].date()]
        ) - timedelta(days=7)
        convertible = True
        for f in cash_flows:
            ccy, _ = fx.normalize(f.currency, None)
            if ccy == base_currency:
                rate: float | None = 1.0
            else:
                if ccy not in rate_series:
                    rate_series[ccy] = fx.get_rate_series(
                        ccy, base_currency, earliest.isoformat()
                    )
                s = rate_series[ccy]
                rate = None
                if s is not None and not s.dropna().empty:
                    upto = s.loc[s.index <= pd.Timestamp(f.date)].dropna()
                    rate = float(upto.iloc[-1]) if not upto.empty else float(s.dropna().iloc[0])
                if rate is None:
                    rate = fx.get_rate(ccy, base_currency)
                if rate is None:
                    convertible = False
                    break
            pos = int(frame.index.searchsorted(pd.Timestamp(f.date)))
            if pos >= len(frame.index):
                continue  # dated after the last priced day — not visible yet
            deltas.iloc[pos] += f.amount * rate
        if convertible:
            net_series = deltas.cumsum()

    points: list[HistoryPoint] = []
    for ts in frame.index:
        if pd.isna(frame.value.loc[ts]):
            continue  # a held ticker has no price data yet — value unknowable
        b = None
        if bench_series is not None and ts in bench_series.index:
            b = round(float(bench_series.loc[ts]), 2)
        points.append(
            HistoryPoint(
                date=ts.date(),
                value=round(float(frame.value.loc[ts]), 2),
                cost_basis=round(float(frame.cost.loc[ts]), 2),
                benchmark=b,
                net_deposited=(
                    round(float(net_series.loc[ts]), 2)
                    if net_series is not None
                    else None
                ),
            )
        )
    return points


@dataclass
class TwrResult:
    index: pd.DatetimeIndex
    returns: pd.Series       # daily TWR returns (flows stripped)
    twr: pd.Series           # chained index, start = 100
    bench: pd.Series | None  # benchmark closes in base currency (raw)
    market_days: pd.DatetimeIndex  # see _MarketFrame
    every_day: bool

    def on_market_days(self) -> "TwrResult":
        """The same return with the weekends of a 7-day ticker folded into
        the next market day: daily statistics count trading days, and two
        near-empty days a week beside one coin are none. A weekend with no
        market day after it yet waits for it. A book without such a ticker
        is returned as it is."""
        if len(self.market_days) in (0, len(self.index)):
            return self
        twr = self.twr.loc[self.market_days]
        return replace(
            self, index=self.market_days, twr=twr,
            returns=twr / twr.shift(1, fill_value=100.0) - 1.0,
        )


def twr_series(
    transactions: list[Transaction],
    benchmark: str = "SPY",
    base_currency: str = "USD",
    basis: stored_basis.StoredBasis | None = None,
) -> TwrResult | None:
    """Daily time-weighted returns. Deposits/withdrawals of capital do NOT
    move this series — only price action and dividends do, so it is directly
    comparable to a benchmark. The formula is _BookDays' own. `basis` is
    read from the database unless the caller has one (the shadow book)."""
    book = _book_days(transactions, benchmark, base_currency, basis)
    if book is None:
        return None
    return TwrResult(
        index=book.frame.index, returns=book.returns, twr=book.twr, bench=book.frame.bench,
        market_days=book.frame.market_days, every_day=book.frame.every_day,
    )


@dataclass
class _BookDays:
    """The book day by day: its values, what went in and out, and the
    time-weighted return, for the performance line, the contributions and
    the share card alike."""
    frame: _MarketFrame
    flows_by: pd.DataFrame   # net capital flows per ticker (buys +, sells -)
    flows: pd.Series         # their daily total
    divs: pd.Series
    divs_by: pd.DataFrame
    fees: pd.Series
    # What a day's gain is measured on: the value at the previous close plus
    # the new money of that day. NaN on a day the return cannot be measured
    # (no value the day before, or an unknowable one): it returns 0.
    base: pd.Series
    returns: pd.Series
    twr: pd.Series           # chained index, start = 100


def _book_days(
    transactions: list[Transaction], benchmark: str, base_currency: str,
    basis: stored_basis.StoredBasis | None = None,
) -> _BookDays | None:
    """r_t = (V_t + dividends_t - net_t) / V_{t-1} - 1 on a day money left or
    only changed names, and (V_t + dividends_t) / (V_{t-1} + net_t) - 1 on a
    day it came in (net = buys - sells > 0), flows valued at transaction cost
    and converted at that day's FX rate.

    New money is in the denominator because its gain is in the numerator: one
    share held and 50 more bought on a day the price rose 2% would otherwise
    read as a day of +102%. Only the NEW money: a name sold to buy another is
    the same money, and counting both halved that day's return."""
    if basis is None:
        basis = stored_basis.load(transactions)
    trades = basis.trades(transactions)
    frame = _market_frame(
        [t for t in trades if t.type != TxType.DIVIDEND], benchmark, base_currency,
        with_cost=False, dividends=basis.dividends,
    )
    if frame is None:
        return None
    flows_by, divs, fees, divs_by = _daily_flows_detailed(trades, frame)
    flows = flows_by.sum(axis=1) if not flows_by.empty else pd.Series(0.0, index=frame.index)
    new_money = flows.clip(lower=0.0)
    prev = frame.value.shift(1)
    base = (prev + new_money).where(prev > EPS)
    returns = ((frame.value + divs - flows + new_money) / base - 1).fillna(0.0)
    return _BookDays(
        frame=frame, flows_by=flows_by, flows=flows, divs=divs, divs_by=divs_by, fees=fees,
        base=base, returns=returns, twr=100.0 * (1.0 + returns).cumprod(),
    )


def _flow_day(tx: Transaction, frame: _MarketFrame) -> tuple[pd.Timestamp, float] | None:
    """(the day of the frame a transaction lands on, that day's FX rate), or
    None when it is outside the return: after the last price row, or on a
    ticker with no price column. Such a ticker never enters the value series
    (the summary lists it as unpriced), so its trades must not enter the
    flows either: booking the buy with no value to show for it read as a
    -100%-of-cost day in TWR, the share card and every risk metric."""
    if tx.ticker not in frame.value_by.columns:
        return None
    pos = frame.index.searchsorted(pd.Timestamp(tx.date))
    if pos >= len(frame.index):
        return None
    day = frame.index[pos]
    # GBp transactions are entered in GBP (main unit) per the docs, so only
    # FX conversion applies to them.
    rate = float(frame.factor(tx.ticker).loc[day]) if tx.ticker in frame.currencies else 1.0
    return day, rate


def _daily_flows(
    transactions: list[Transaction], frame: _MarketFrame
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """(per-ticker net capital flows, dividends, fees) per day of the frame,
    in the base currency. Buys are positive flows, sells negative — the sign
    convention the TWR numerator subtracts."""
    flows, divs, fees, _ = _daily_flows_detailed(transactions, frame)
    return flows, divs, fees


def _daily_flows_detailed(
    transactions: list[Transaction], frame: _MarketFrame
) -> tuple[pd.DataFrame, pd.Series, pd.Series, pd.DataFrame]:
    """`_daily_flows` plus the dividends per ticker (same days, same base
    currency; the aggregate series is accumulated exactly as before). The
    per-ticker table is what lets a contribution report credit a dividend to
    the name that paid it."""
    tickers = sorted({t.ticker for t in transactions})
    flows = pd.DataFrame(0.0, index=frame.index, columns=tickers)
    divs = pd.Series(0.0, index=frame.index)
    divs_by = pd.DataFrame(0.0, index=frame.index, columns=tickers)
    fees = pd.Series(0.0, index=frame.index)
    eff_sell = _effective_sell_quantities(transactions)
    for tx in transactions:
        landed = _flow_day(tx, frame)
        if landed is None:
            continue
        day, rate = landed
        if tx.type in (TxType.BUY, TxType.RSU):
            flows.loc[day, tx.ticker] += (tx.quantity * tx.price + tx.fees) * rate
            fees.loc[day] += tx.fees * rate
        elif tx.type == TxType.SELL:
            # Value the flow at the clamped quantity (matching replay), so a
            # tolerated over-sell cannot book proceeds for shares never held.
            sold = eff_sell.get(id(tx), 0.0)
            if sold > EPS:
                flows.loc[day, tx.ticker] -= (sold * tx.price - tx.fees) * rate
                fees.loc[day] += tx.fees * rate
        elif tx.type == TxType.DIVIDEND:
            divs.loc[day] += tx.price * rate
            divs_by.loc[day, tx.ticker] += tx.price * rate
    return flows, divs, fees, divs_by


def _linked_moves(
    book: _BookDays, after: pd.DatetimeIndex, with_dividends: bool = False
) -> dict[str, float]:
    """Each ticker's contribution to the compounded TWR over the days `after`
    (the days past the anchor), in percentage points.

    Each day's per-ticker gain (value change minus net flows, plus the
    dividends it paid when `with_dividends`) over the base that day's return
    is measured on (_BookDays.base), times the portfolio's cumulative growth
    up to that day. The per-day terms sum to that day's return, and the
    growth weighting makes the linked sums add up to the compounded TWR, so
    a name's move stays comparable to the headline even when deposits
    mid-period dwarf the anchor value. Days the TWR treats as unmeasurable
    (~zero or unknowable prior value) contribute zero here too. Without the
    dividends their slice is simply absent (the share card's sector moves)."""
    out: dict[str, float] = {}
    frame, base = book.frame, book.base.loc[after]
    growth = (1.0 + book.returns.loc[after]).cumprod().shift(1, fill_value=1.0)
    for t in frame.value_by.columns:
        dv = frame.value_by[t].diff().loc[after]
        net = book.flows_by[t].loc[after] if t in book.flows_by.columns else 0.0
        gain = dv - net
        if with_dividends and t in book.divs_by.columns:
            gain = gain + book.divs_by[t].loc[after]
        daily = (gain / base).fillna(0.0)
        out[t] = float((daily * growth).sum()) * 100.0
    return out


def build_performance(
    transactions: list[Transaction],
    benchmark: str = "SPY",
    base_currency: str = "USD",
    basis: stored_basis.StoredBasis | None = None,
) -> list[PerformancePoint]:
    """TWR of the portfolio vs the benchmark, both indexed to 100."""
    res = twr_series(transactions, benchmark, base_currency, basis)
    if res is None:
        return []

    bench_perf = None
    if res.bench is not None and not res.bench.empty:
        bench_perf = res.bench / res.bench.iloc[0] * 100.0

    points: list[PerformancePoint] = []
    for ts in res.index:
        b = None
        if bench_perf is not None and ts in bench_perf.index:
            b = round(float(bench_perf.loc[ts]), 2)
        points.append(
            PerformancePoint(
                date=ts.date(),
                portfolio=round(float(res.twr.loc[ts]), 2),
                benchmark=b,
            )
        )
    return points


def build_allocation(
    transactions: list[Transaction], by: str = "ticker", base_currency: str = "USD"
) -> list[AllocationSlice]:
    holdings = build_holdings(transactions, base_currency)
    buckets: dict[str, float] = defaultdict(float)
    for h in holdings:
        if h.market_value is None:
            continue
        key = h.ticker if by == "ticker" else (h.sector or "Other")
        buckets[key] += h.market_value
    total = sum(buckets.values())
    if total <= EPS:
        return []
    return [
        AllocationSlice(label=k, value=round(v, 2), pct=round(v / total * 100, 2))
        for k, v in sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)
    ]


PERIOD_LABELS = {"1m": "1 month", "ytd": "YTD", "1y": "1 year", "max": "All time"}


def _period_start(index: pd.DatetimeIndex, period: str) -> pd.Timestamp:
    """The anchor day the card measures from: the last trading day at or
    before the nominal period start (so 'YTD' means 'since the final close
    of last year'), clamped to the first day of history."""
    last = index[-1]
    if period == "1m":
        target = last - pd.DateOffset(months=1)
    elif period == "1y":
        target = last - pd.DateOffset(years=1)
    elif period == "ytd":
        target = pd.Timestamp(year=last.year, month=1, day=1) - pd.Timedelta(days=1)
    else:  # max
        return index[0]
    pos = index.searchsorted(target, side="right") - 1
    return index[max(pos, 0)]


# The Dashboard chart's period pills (frontend chartWindow.ts PERIODS): the
# trailing days each one looks back.
CONTRIBUTION_PERIODS: dict[str, int | None] = {
    "1mo": 30, "3mo": 91, "6mo": 182, "1y": 365, "all": None,
}


def contribution_cutoff(period: str, today: date | None = None) -> date | None:
    """The chart's cutoff for a pill: today minus N days, the date in UTC
    (the browser takes `toISOString()`). The Dashboard sends its own computed
    cutoff as `since`; this is the same rule for a caller that doesn't."""
    days = CONTRIBUTION_PERIODS[period]
    if days is None:
        return None
    return (today or datetime.now(timezone.utc).date()) - timedelta(days=days)


def contribution_anchor(index: pd.DatetimeIndex, since: date | None) -> pd.Timestamp | None:
    """The day a window measures from. The Dashboard chart keeps the points
    dated on or after its cutoff and rebases on the first of them, so its
    return runs from that first point's close: that day is the anchor and is
    NOT itself inside the window. No cutoff (All) anchors on the first day.
    None when no priced day falls on or after the cutoff."""
    if since is None:
        return index[0]
    pos = index.searchsorted(pd.Timestamp(since), side="left")
    return index[pos] if pos < len(index) else None


def build_contribution(
    transactions: list[Transaction],
    since: date | None = None,
    benchmark: str = "SPY",
    base_currency: str = "USD",
) -> dict:
    """What moved the portfolio: each ticker's contribution, in percentage
    points, to the time-weighted return from the anchor (see
    `contribution_anchor`) to the last priced day. Dividends are credited to
    the ticker that paid them; fees and currency moves are already inside the
    base-currency values and flows; a position closed in the window still
    counts. The contributions add up to `twr_pct`, which is the chart's
    return for the same window. Tickers with no price history are outside
    the TWR and so outside this: they are listed in `unpriced`."""
    unpriced: list[str] = []
    empty = {
        "base_currency": base_currency, "anchor": None, "as_of": None,
        "twr_pct": None, "sum_pp": 0.0, "contributions": [], "unpriced": unpriced,
    }
    traded = {t.ticker for t in transactions if t.type != TxType.DIVIDEND}
    book = _book_days(transactions, benchmark, base_currency)
    if book is None:
        unpriced.extend(sorted(traded))
        return empty
    frame, twr = book.frame, book.twr
    unpriced.extend(sorted(traded - set(frame.value_by.columns)))

    t0 = contribution_anchor(frame.index, since)
    t1 = frame.index[-1]
    if t0 is None or pd.isna(frame.value.loc[t0]) or pd.isna(frame.value.loc[t1]):
        return empty
    after = frame.index[(frame.index > t0) & (frame.index <= t1)]
    moves = _linked_moves(book, after, with_dividends=True) if len(after) else {}
    rows = [
        {"ticker": t, "contribution_pp": round(pp, 2)}
        for t, pp in moves.items()
        # A name that was never held in the window moved nothing.
        if abs(pp) > 1e-9
    ]
    rows.sort(key=lambda r: (-r["contribution_pp"], r["ticker"]))
    return {
        **empty,
        "anchor": t0.date(),
        "as_of": t1.date(),
        "twr_pct": round(float(twr.loc[t1] / twr.loc[t0] - 1.0) * 100.0, 2),
        "sum_pp": round(sum(moves.values()), 2),
        "contributions": rows,
    }


def build_share_card(
    transactions: list[Transaction],
    period: str = "ytd",
    benchmark: str = "SPY",
    base_currency: str = "USD",
) -> ShareCardData | None:
    """The one payload both share-card tiers render from.

    Percent side: the TWR and benchmark series re-indexed to 100 at the
    period anchor, plus sector weights and each sector's contribution to
    the period TWR in points: each day's value change minus net flows over
    the base that day's return is measured on, compounded by the portfolio's
    growth since the anchor. Moves therefore sum to the headline TWR figure —
    minus the dividend slice, which isn't attributed to a sector — instead
    of ballooning past it whenever deposits landed mid-period.
    Euro side: period P&L with flows stripped, dividends/fees paid in the
    period, best/worst single day, and current holdings by value.
    """
    book = _book_days(transactions, benchmark, base_currency)
    if book is None:
        return None
    frame, flows, divs, fees, twr = book.frame, book.flows, book.divs, book.fees, book.twr

    t0 = _period_start(frame.index, period)
    t1 = frame.index[-1]
    if pd.isna(frame.value.loc[t0]) or pd.isna(frame.value.loc[t1]):
        # A held ticker has no price data at an anchor (bought before its
        # history starts): the period isn't measurable — 404, not NaN JSON.
        return None
    window = frame.index[(frame.index >= t0) & (frame.index <= t1)]

    you = twr.loc[window] / twr.loc[t0] * 100.0
    bench_idx = None
    if frame.bench is not None and not frame.bench.empty:
        bench_full = frame.bench.reindex(frame.index).ffill()
        b0 = bench_full.loc[t0]
        if pd.notna(b0) and b0 > EPS:
            bench_idx = bench_full.loc[window] / b0 * 100.0

    step = max(1, (len(window) + 59) // 60)  # ≤ ~60 points, endpoint kept
    keep = list(range(0, len(window), step))
    if keep[-1] != len(window) - 1:
        keep.append(len(window) - 1)
    series = []
    for i in keep:
        ts = window[i]
        b = bench_idx.loc[ts] if bench_idx is not None and pd.notna(bench_idx.loc[ts]) else None
        series.append(SharePoint(
            date=ts.date(),
            you=round(float(you.loc[ts]), 2),
            bench=round(float(b), 2) if b is not None else None,
        ))

    # Calendar slices of the window, you vs benchmark: each bucket chains
    # index endpoints (this slice's end over the previous slice's end), so
    # the buckets compound exactly to the headline figures. The unit keeps
    # the strip a handful of comparable bars: weeks for a month-ish
    # window, months up to ~1.5 years, else years. Computed on the FULL
    # daily series — the downsampled `series` above may miss boundaries.
    span_days = int((window[-1] - window[0]).days) if len(window) else 0
    if span_days <= 45:
        bucket_unit = "week"
        bkey = lambda ts: (ts.isocalendar().year, ts.isocalendar().week)
        blabel = lambda ts: f"W{ts.isocalendar().week}"
    elif span_days <= 550:
        bucket_unit = "month"
        bkey = lambda ts: (ts.year, ts.month)
        blabel = lambda ts: ts.strftime("%b")
    else:
        bucket_unit = "year"
        bkey = lambda ts: ts.year
        blabel = lambda ts: str(ts.year)
    bucket_ends: list[pd.Timestamp] = []
    for ts in window:
        if bucket_ends and bkey(ts) == bkey(bucket_ends[-1]):
            bucket_ends[-1] = ts
        else:
            bucket_ends.append(ts)
    buckets: list[ShareBucket] = []
    prev_you = 100.0
    prev_bench = 100.0 if bench_idx is not None else None
    for ts in bucket_ends:
        if ts == window[0]:
            # The anchor day alone in its unit (a YTD window starts at last
            # year's final close): 100/100 would draw a zero-height bar for
            # a slice with no trading days in it.
            continue
        yv = float(you.loc[ts])
        bench_slice = None
        if prev_bench is not None and pd.notna(bench_idx.loc[ts]):
            bv = float(bench_idx.loc[ts])
            bench_slice = round((bv / prev_bench - 1.0) * 100.0, 2)
            prev_bench = bv
        buckets.append(ShareBucket(
            label=blabel(ts),
            you_pct=round((yv / prev_you - 1.0) * 100.0, 2),
            bench_pct=bench_slice,
        ))
        prev_you = yv

    holdings = build_holdings(transactions, base_currency)
    sector_of = {h.ticker: h.sector or _fallback_sector(h.ticker) for h in holdings}
    weights: dict[str, float] = defaultdict(float)
    total_value = 0.0
    for h in holdings:
        if h.market_value is None:
            continue
        weights[sector_of[h.ticker]] += h.market_value
        total_value += h.market_value

    # Sector contribution: the per-ticker daily-linked moves (see
    # _linked_moves; dividends left out, they aren't attributed to a
    # sector), summed by sector.
    after = frame.index[(frame.index > t0) & (frame.index <= t1)]
    moves: dict[str, float] | None = None
    if len(after):
        moves = defaultdict(float)
        for t, pp in _linked_moves(book, after).items():
            sector = sector_of.get(t)
            if sector is None:
                # Exited during the period — absent from current holdings,
                # but its real sector is one cached info call away.
                sector = (market_data.get_info(t) or {}).get("sector") or _fallback_sector(t)
                sector_of[t] = sector
            moves[sector] += pp

    names = sorted(set(weights) | set(moves or {}), key=lambda s: weights.get(s, 0.0), reverse=True)
    sectors = [
        ShareSector(
            name=s,
            weight_pct=round(weights.get(s, 0.0) / total_value * 100, 2) if total_value > EPS else 0.0,
            move_pp=round(moves[s], 2) if moves is not None and s in moves else None,
        )
        for s in names
    ]

    prev = frame.value.shift(1)
    day_pnl = (frame.value + divs - flows - prev).loc[after]
    day_pnl = day_pnl.where(prev.loc[after] > EPS)
    best = worst = None
    if not day_pnl.dropna().empty:
        bd, wd = day_pnl.idxmax(), day_pnl.idxmin()
        best = ShareDay(date=bd.date(), amount=round(float(day_pnl.loc[bd]), 2))
        worst = ShareDay(date=wd.date(), amount=round(float(day_pnl.loc[wd]), 2))

    bench_pct = None
    if bench_idx is not None and not bench_idx.empty:
        bench_pct = round(float(bench_idx.loc[t1]) - 100.0, 2)

    # Money-weighted twin over the same window: buy the whole portfolio at
    # the anchor value, replay the period's actual flows, sell at the end.
    # Answers "what did MY euros earn" next to the TWR's "how good were
    # the picks" — the two headline numbers people always compare.
    mwr_flows: list[tuple[date, float]] = [(t0.date(), -float(frame.value.loc[t0]))]
    for day in after:
        f = float(flows.loc[day])
        if abs(f) > EPS:
            mwr_flows.append((day.date(), -f))
        d = float(divs.loc[day])
        if d > EPS:
            mwr_flows.append((day.date(), d))
    mwr_flows.append((t1.date(), float(frame.value.loc[t1])))
    mwr_pct, mwr_annualized = _mwr_pct(mwr_flows)

    return ShareCardData(
        mwr_pct=mwr_pct,
        mwr_annualized=mwr_annualized,
        base_currency=base_currency,
        benchmark=benchmark,
        period=period,
        period_label=PERIOD_LABELS.get(period, period),
        since=min(t.date for t in transactions),
        as_of=t1.date(),
        twr_pct=round(float(you.loc[t1]) - 100.0, 2),
        bench_pct=bench_pct,
        series=series,
        sectors=sectors,
        buckets=buckets,
        bucket_unit=bucket_unit,
        total_value=round(total_value, 2),
        period_pnl=round(float(frame.value.loc[t1] - frame.value.loc[t0] - flows.loc[after].sum()), 2),
        dividends=round(float(divs.loc[after].sum()), 2),
        fees=round(float(fees.loc[after].sum()), 2),
        best_day=best,
        worst_day=worst,
        holdings=sorted(
            (ShareHoldingValue(ticker=h.ticker, value=round(h.market_value, 2))
             for h in holdings if h.market_value is not None),
            key=lambda x: x.value, reverse=True,
        ),
    )
