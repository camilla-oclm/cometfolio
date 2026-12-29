"""The shadow book — "with advice vs without" (2026-09-06 review M9, WP6).

Per-call hit rates on a dozen samples never answer "is this helping?". The
shadow book is the portfolio that FOLLOWED every call: the real trade log
plus one synthetic trade per call the investor did not act on, applied on
the call day at the call's own basis price and stated size. The existing
engine turns both books into time-weighted return series, so the two lines
sit on the same chart and the gap between them is what following the
advice would have been worth — flows stripped, like every TWR.

Rules, all deterministic and recomputed on read (nothing stored):
- a call the investor followed (in full or in part) is already in the
  book — no synthetic trade;
- a sell-side call sells the SHADOW position that day: an exit all of it,
  "~1/3" the fraction, "to 3%" down from the weight the book had that day
  (the real book's weight at that date — the shadow's own would differ by
  the calls applied before it, a second-order effect), "~$100" the amount,
  "5 shares" as said; nothing held = nothing to sell;
- a buy-side call buys the stated amount at the basis price — a size in
  another currency than the quote, or no size at all, is not applied;
- the dividends follow the shares: both books are valued on closes without
  the dividend adjustment, so the shares a call added are paid the stored
  dividends of their ex-dates and the ones it sold give theirs back;
- every call not applied is listed with its reason.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Transaction, TxType
from app.schemas import (
    AdviceCallOut,
    ShadowApplied,
    ShadowBookResponse,
    ShadowPoint,
    ShadowSkipped,
)
from app.services import advice, fx, stored_basis
from app.services import dividends as dividend_book
from app.services import portfolio as engine
from app.services.clock import local_date_of_utc

EPS = 1e-9
CURRENCY_SYMBOLS = advice.AMOUNT_SYMBOLS
_CODES = "|".join(c.lower() for c in advice.AMOUNT_CODES)


# "100", "1,200", "1.5" with an optional k for thousands ("$1.5k").
_NUM = r"(\d[\d,]*(?:\.\d+)?)(?:\s*(k)\b)?"


def _value(num: str, k: str | None) -> float:
    return float(num.replace(",", "")) * (1000 if k else 1)


def parse_size(size: str) -> tuple[str, float | None, str]:
    """(kind, value, currency) from the lens's sizing words — the Python
    twin of the frontend's parseSize (CallActions.tsx); keep the two in
    lockstep. kind ∈ weight | fraction | amount | shares | unknown."""
    s = (size or "").strip().lower()
    if not s:
        return "unknown", None, ""
    m = re.search(r"\bto\s*~?\s*(\d+(?:\.\d+)?)\s*%", s)
    if m:
        return "weight", float(m.group(1)), ""
    m = re.search(r"([$€£])\s*~?\s*" + _NUM, s)
    if m:
        return "amount", _value(m.group(2), m.group(3)), CURRENCY_SYMBOLS[m.group(1)]
    m = re.search(r"\b(" + _CODES + r")\s*~?\s*" + _NUM, s)
    if m:
        return "amount", _value(m.group(2), m.group(3)), m.group(1).upper()
    m = re.search(r"~?\s*" + _NUM + r"\s*(" + _CODES + r")\b", s)
    if m:
        return "amount", _value(m.group(1), m.group(2)), m.group(3).upper()
    m = re.search(r"(\d+)\s*/\s*(\d+)", s)
    if m and int(m.group(2)) > 0:
        return "fraction", int(m.group(1)) / int(m.group(2)), ""
    if re.search(r"\b(a\s+)?half\b", s):
        return "fraction", 0.5, ""
    if re.search(r"\btwo[- ]thirds?\b", s):
        return "fraction", 2 / 3, ""
    if re.search(r"\b(a\s+)?third\b", s):
        return "fraction", 1 / 3, ""
    if re.search(r"\bthree[- ]quarters?\b", s):
        return "fraction", 0.75, ""
    if re.search(r"\b(a\s+)?quarter\b", s):
        return "fraction", 0.25, ""
    if re.search(r"\b(full|fully|entire|entirely|whole|completely|all)\b", s):
        return "fraction", 1.0, ""
    m = re.search(_NUM + r"\s*(?:shares?|sh)\b", s)
    if m:
        return "shares", _value(m.group(1), m.group(2)), ""
    return "unknown", None, ""


def partial_size(size: str) -> bool:
    """Whether the sizing words name a part of a position rather than all of
    it (CallActions.tsx has the twin, isPartialSize)."""
    kind, value, _ = parse_size(size)
    if value is None:
        return False
    if kind == "fraction":
        return value < 1
    return value > 0  # a weight, an amount, a number of shares


@dataclass
class ShadowTx:
    """A synthetic trade: the attribute shape the engine reads (never an ORM
    row — nothing here may reach the database)."""
    ticker: str
    type: TxType
    date: date
    quantity: float
    price: float
    fees: float = 0.0
    id: int | None = None
    notes: str = ""


def _weight_at(frame, ticker: str, day: date) -> float | None:
    """The real book's weight of ``ticker`` on ``day`` (% of value), from
    the market frame's per-ticker values; None when unpriced that day."""
    if frame is None or ticker not in frame.value_by.columns:
        return None
    upto = frame.value_by.index[frame.value_by.index <= pd.Timestamp(day)]
    if len(upto) == 0:
        return None
    ts = upto[-1]
    total = frame.value.loc[ts]
    part = frame.value_by[ticker].loc[ts]
    if pd.isna(total) or pd.isna(part) or total <= EPS:
        return None
    return float(part / total * 100)


def synthetic_trades(
    rows: list[AdviceCallOut], txs: list, frame,
    basis: stored_basis.StoredBasis | None = None,
) -> tuple[list[ShadowTx], list[ShadowApplied], list[ShadowSkipped]]:
    """One synthetic trade per unacted call, oldest first, each sized
    against the shadow position as it stood that day. `txs` are on the
    stored closes' basis (`basis.trades`) and so are the synthetic trades: a
    call made before a split typed as extra shares was priced and sized on
    the old count, and is listed on it."""
    basis = basis or stored_basis.StoredBasis()
    synthetic: list[ShadowTx] = []
    applied: list[ShadowApplied] = []
    skipped: list[ShadowSkipped] = []

    def skip(r: AdviceCallOut, reason: str) -> None:
        skipped.append(ShadowSkipped(call_id=r.id, ticker=r.ticker, action=r.action, reason=reason))

    for r in sorted(rows, key=lambda x: (x.created_at, x.id)):
        day = local_date_of_utc(r.created_at) or r.created_at.date()
        if r.followed in ("yes", "partial"):
            skip(r, "followed — already in your book")
            continue
        if r.outcome == "waiting":
            skip(r, f"waits for {r.waits_for:%-d %b}")
            continue
        if r.price_at_call is None or r.price_at_call <= EPS:
            skip(r, "no basis price stored")
            continue
        per_share = basis.factor(r.ticker, day)  # 1 unless such a split came later
        price = r.price_at_call / per_share
        kind, value, ccy = parse_size(r.size_hint)
        book = [t for t in list(txs) + synthetic if t.date <= day]
        held = engine.open_positions(engine.replay(book)).get(r.ticker)
        held_qty = held.quantity if held is not None else 0.0
        if r.action in advice.SELL_SIDE:
            if held_qty <= EPS:
                skip(r, "nothing held in the shadow book that day")
                continue
            # A row stored as "exit" with a partial size (from before the
            # parser called that a trim) sells the stated part.
            if (r.action == "exit" and not partial_size(r.size_hint)) or (
                kind == "fraction" and value == 1.0
            ):
                qty = held_qty
            elif kind == "fraction" and value is not None:
                qty = held_qty * value
            elif kind == "weight" and value is not None:
                weight = _weight_at(frame, r.ticker, day)
                if weight is None:
                    skip(r, "the book's weight that day is unknown")
                    continue
                if weight <= value:
                    skip(r, f"already at or under {value:g}% that day")
                    continue
                qty = held_qty * (1 - value / weight)
            elif kind == "amount" and value is not None:
                if ccy and r.currency and ccy != r.currency:
                    skip(r, f"size in {ccy}, quote in {r.currency}")
                    continue
                qty = min(held_qty, value / price)
            elif kind == "shares" and value is not None:
                qty = min(held_qty, value * per_share)
            else:
                skip(r, "unsized trim")
                continue
            tx_type = TxType.SELL
        else:
            if kind == "amount" and value is not None:
                if ccy and r.currency and ccy != r.currency:
                    skip(r, f"size in {ccy}, quote in {r.currency}")
                    continue
                qty = value / price
            elif kind == "shares" and value is not None:
                qty = value * per_share
            else:
                skip(r, "unsized buy")
                continue
            tx_type = TxType.BUY
        if qty <= EPS:
            skip(r, "size rounds to nothing")
            continue
        qty = round(qty, 6)
        synthetic.append(
            ShadowTx(ticker=r.ticker, type=tx_type, date=day, quantity=qty, price=price,
                     notes=f"shadow book: call #{r.id}")
        )
        applied.append(
            ShadowApplied(
                call_id=r.id, ticker=r.ticker, action=r.action, day=day,
                quantity=round(qty / per_share, 6), price=r.price_at_call,
                currency=r.currency, size_hint=r.size_hint,
            )
        )
    return synthetic, applied, skipped


def _held_before(trades: list, ticker: str, day: date) -> float:
    """Shares held from trades dated before `day`: a buy on an ex-date does
    not earn that dividend, a sale on it still does."""
    state = engine.replay([t for t in trades if t.ticker == ticker and t.date < day])
    held = state.positions.get(ticker)
    return held.quantity if held is not None else 0.0


def synthetic_dividends(
    txs: list, synthetic: list[ShadowTx], dividends: dict[str, list[tuple[date, float]]]
) -> list[ShadowTx]:
    """The dividends the calls change, as cash rows: for every stored ex-date
    the shares the shadow book held beyond the real one x the amount per
    share, and the reverse for the shares it had sold. Where the real book
    recorded that dividend, its own amount per share and payment day are
    used (usually net of tax), so both books are paid alike; shares sold
    give back only what was recorded. `txs` and `synthetic` are on the
    stored closes' basis, like Yahoo's amounts. A ticker with no stored
    dividends keeps them inside its closes and needs none here."""
    out: list[ShadowTx] = []
    for ticker in sorted({t.ticker for t in synthetic} & set(dividends)):
        currency, _ = fx.normalize(fx.ticker_currency(ticker, {}), None)
        held: dict[date, tuple[float, float]] = {}
        gross: dict[date, float] = {}
        for ex, amount in dividends[ticker]:
            per_share = fx.normalize(fx.ticker_currency(ticker, {}), amount)[1]
            if per_share is None:
                continue
            held[ex] = (_held_before(txs, ticker, ex), _held_before(txs + synthetic, ticker, ex))
            gross[ex] = per_share
        recorded = dividend_book.pair(
            [
                dividend_book.Suggestion(ticker, ex, real, gross[ex], real * gross[ex], currency)
                for ex, (real, _) in held.items() if real > EPS
            ],
            [t for t in txs if t.type == TxType.DIVIDEND and t.ticker == ticker],
        )
        for ex, (real, shadow) in held.items():
            extra = shadow - real
            record = recorded.get(ex)
            if abs(extra) <= EPS or (extra < 0 and record is None):
                continue
            per_share = record.price / real if record is not None else gross[ex]
            out.append(ShadowTx(
                ticker=ticker, type=TxType.DIVIDEND, date=record.date if record is not None else ex,
                quantity=0.0, price=extra * per_share, notes="shadow book: dividend",
            ))
    return out


def _pct_over(points: list, key: str, since: date) -> float | None:
    """Return of an indexed series from the first point on/after ``since``
    to the last, in %."""
    vals = [(p.date, getattr(p, key)) for p in points if getattr(p, key) is not None]
    tail = [v for d, v in vals if d >= since]
    if len(tail) < 2 or tail[0] <= EPS:
        return None
    return (tail[-1] / tail[0] - 1) * 100


def build(db: Session, base: str, benchmark: str) -> ShadowBookResponse:
    txs = list(db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all())
    rows, _, overall = advice.shared_scorecard(db)
    if overall is None or overall.record_since is None or not txs:
        return ShadowBookResponse(
            summary="No calls on record yet — the shadow book starts with the first call.",
            benchmark=benchmark,
        )
    # Both books are read on the REAL log's basis: with the synthetic trades
    # in it, a split typed as extra shares would no longer look like one.
    basis = stored_basis.load(txs, db)
    book = basis.trades(txs)
    applied_basis = basis.already_applied()
    frame = engine._market_frame(
        [t for t in book if t.type != TxType.DIVIDEND], benchmark, base,
        with_cost=False, dividends=basis.dividends,
    )
    synthetic, applied, skipped = synthetic_trades(rows, book, frame, basis)
    actual = engine.build_performance(book, benchmark, base, applied_basis)
    shadow = actual
    if synthetic:
        paid = synthetic_dividends(book, synthetic, basis.dividends)
        shadow = engine.build_performance(book + synthetic + paid, benchmark, base, applied_basis)
    shadow_by = {p.date: p.portfolio for p in shadow}
    points = [
        ShadowPoint(date=p.date, portfolio=p.portfolio, shadow=shadow_by.get(p.date), benchmark=p.benchmark)
        for p in actual
    ]
    since = overall.record_since
    actual_pct = _pct_over(points, "portfolio", since)
    shadow_pct = _pct_over(points, "shadow", since)
    bench_pct = _pct_over(points, "benchmark", since)
    n = len(rows)
    if not applied:
        summary = (
            f"No call could be applied to a shadow book yet ({n} on record"
            + (f": {skipped[0].reason}" if len(skipped) == 1 else "")
            + ")."
        )
    elif actual_pct is None or shadow_pct is None:
        summary = f"The shadow book applied {len(applied)} of {n} calls — not enough closes since {since:%-d %b} to compare yet."
    else:
        reasons: dict[str, int] = {}
        for s in skipped:
            key = s.reason.split(" — ")[0].split(",")[0]
            reasons[key] = reasons.get(key, 0) + 1
        not_applied = (
            "; ".join(f"{v} {k}" for k, v in reasons.items()) if reasons else ""
        )
        summary = (
            f"With advice {shadow_pct:+.1f}% vs without {actual_pct:+.1f}% since {since:%-d %b}"
            + (f" ({benchmark} {bench_pct:+.1f}%)" if bench_pct is not None else "")
            + f" — the shadow book applied {len(applied)} of {n} calls at their stated size on the call day"
            + (f" ({not_applied})" if not_applied else "")
            + "."
        )
    return ShadowBookResponse(
        points=points,
        applied=applied,
        skipped=skipped,
        since=since,
        actual_pct=actual_pct,
        shadow_pct=shadow_pct,
        benchmark_pct=bench_pct,
        benchmark=benchmark,
        calls=n,
        summary=summary,
    )
