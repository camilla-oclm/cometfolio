"""Conduct checks, live (2026-09-06 review U13, WP6).

The journal's quarterly conduct audit is the most useful writing in the app
("stop round-tripping positions after selling them", "the small-increment
adds have repeated", "de minimis positions wasted trade slots") — and
nothing tracked it between letters. These are the same habits as
deterministic checks over the last WINDOW_DAYS of the trade log (and the
price store), each ok / notice / warn with its evidence, plus what the
NEXT trade on a name would trigger — shown on the Portfolio page, on the
Placed / Filled form before the write, and in the Moves and Journal digests
so the desk sizes around a habit instead of repeating it. No LLM, and no
network beyond the quote cache the holdings already read.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PriceBar, Transaction, TxType
from app.routers.settings import get_setting
from app.schemas import ConductCheck, ConductReport
from app.services import fx, trade_slots
from app.services import portfolio as engine

WINDOW_DAYS = 90
ROUND_TRIP_DAYS = 30   # a buy this soon after selling the same name
CHASE_SESSIONS = 5     # the run-up window before a buy
CHASE_PCT = 10.0       # …and how much of a run-up is chasing
REPEAT_ADDS = 3        # adds to one name in the window that read as nibbling
FEE_NOTICE_PCT = 0.5   # fees as % of traded value
FEE_WARN_PCT = 1.0
MIN_TRADE_KEY = "conduct_min_trade_amount"
EPS = 1e-9


def min_trade(db: Session) -> float | None:
    """The soft minimum per trade in the base currency (Settings → Conduct),
    None when unset."""
    raw = get_setting(db, MIN_TRADE_KEY).strip()
    try:
        value = float(raw) if raw else 0.0
    except ValueError:
        return None
    return value if value > 0 else None


def _to_base(ticker: str, amount: float, base: str) -> float | None:
    ccy, _ = fx.normalize(fx.ticker_currency(ticker), None)
    if ccy == base:
        return amount
    rate = fx.get_rate(ccy, base)
    return amount * rate if rate else None


def _run_up_before(db: Session, ticker: str, day: date) -> float | None:
    """The stored-close move over the CHASE_SESSIONS sessions before ``day``
    (exclusive), in %; None with too few bars."""
    bars = db.execute(
        select(PriceBar.close)
        .where(PriceBar.ticker == ticker, PriceBar.date < day)
        .order_by(PriceBar.date.desc())
        .limit(CHASE_SESSIONS + 1)
    ).all()
    closes = [b[0] for b in bars if b[0]]
    if len(closes) < CHASE_SESSIONS + 1 or closes[-1] <= EPS:
        return None
    return (closes[0] / closes[-1] - 1) * 100


def _fmt_day(day: date) -> str:
    return f"{day.day} {day:%b}"


def build(
    db: Session, base: str, holdings: list | None = None, today: date | None = None
) -> ConductReport:
    today = today or date.today()
    since = today - timedelta(days=WINDOW_DAYS)
    txs = sorted(
        db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all(),
        key=lambda t: (t.date, t.id or 0),
    )
    trades = [t for t in txs if t.type in (TxType.BUY, TxType.SELL)]
    recent = [t for t in trades if t.date >= since]
    buys = [t for t in recent if t.type == TxType.BUY]
    sells = [t for t in recent if t.type == TxType.SELL]
    checks: list[ConductCheck] = []

    # 1. Round trips: a buy within ROUND_TRIP_DAYS of selling the same name.
    sell_days: dict[str, list[date]] = defaultdict(list)
    for t in trades:
        if t.type == TxType.SELL:
            sell_days[t.ticker].append(t.date)
    trips: list[tuple[str, date, date]] = []
    for b in buys:
        prior = [d for d in sell_days[b.ticker] if d < b.date and (b.date - d).days <= ROUND_TRIP_DAYS]
        if prior:
            trips.append((b.ticker, max(prior), b.date))
    checks.append(
        ConductCheck(
            key="round_trip",
            label="Round trips",
            level="warn" if trips else "ok",
            detail=(
                "; ".join(
                    f"{t} sold {_fmt_day(s)}, bought back {_fmt_day(b)} ({(b - s).days} days)"
                    for t, s, b in trips
                )
                if trips
                else f"no name bought back within {ROUND_TRIP_DAYS} days of selling it"
            ),
            tickers=sorted({t for t, _, _ in trips}),
        )
    )

    # 2. Small adds: buys under the soft minimum.
    floor = min_trade(db)
    small: list[tuple[Transaction, float]] = []
    if floor is not None:
        for b in buys:
            amount = _to_base(b.ticker, b.quantity * b.price, base)
            if amount is not None and amount < floor:
                small.append((b, amount))
    checks.append(
        ConductCheck(
            key="small_adds",
            label="Small adds",
            level=("warn" if len(small) >= 2 else "notice" if small else "ok") if floor is not None else "ok",
            detail=(
                "no soft minimum set (Settings → Conduct)"
                if floor is None
                else (
                    f"{len(small)} buy{'s' if len(small) != 1 else ''} under the {floor:,.0f} {base} minimum: "
                    + ", ".join(f"{b.ticker} {amt:,.0f} on {_fmt_day(b.date)}" for b, amt in small)
                    if small
                    else f"every buy at or above the {floor:,.0f} {base} minimum"
                )
            ),
            tickers=sorted({b.ticker for b, _ in small}),
        )
    )

    # 3. Chasing: a buy after a CHASE_PCT run-up over the prior sessions.
    chased: list[tuple[Transaction, float]] = []
    for b in buys:
        pct = _run_up_before(db, b.ticker, b.date)
        if pct is not None and pct >= CHASE_PCT:
            chased.append((b, pct))
    checks.append(
        ConductCheck(
            key="chasing",
            label="Chasing",
            level="warn" if len(chased) >= 2 else "notice" if chased else "ok",
            detail=(
                "; ".join(
                    f"{b.ticker} bought {_fmt_day(b.date)} after +{pct:.0f}% in {CHASE_SESSIONS} sessions"
                    for b, pct in chased
                )
                if chased
                else f"no buy after a ≥{CHASE_PCT:.0f}% run-up over {CHASE_SESSIONS} sessions"
            ),
            tickers=sorted({b.ticker for b, _ in chased}),
        )
    )

    # 4. Disposition: winners sold while losers are held below cost.
    outcomes = engine.transaction_outcomes(txs)
    winners = [s for s in sells if outcomes.get(s.id or -1, {}).get("realized_pnl", 0) > 0]
    losers_sold = [s for s in sells if outcomes.get(s.id or -1, {}).get("realized_pnl", 0) < 0]
    if holdings is None:
        holdings = engine.build_holdings(txs, base) if txs else []
    losers_held = [h for h in holdings if (h.unrealized_pnl_pct or 0) < 0]
    disposition = len(winners) >= 2 and not losers_sold and len(losers_held) >= 2
    avg_loss = (
        sum(h.unrealized_pnl_pct or 0 for h in losers_held) / len(losers_held) if losers_held else 0.0
    )
    checks.append(
        ConductCheck(
            key="disposition",
            label="Disposition effect",
            level="notice" if disposition else "ok",
            detail=(
                f"sold {len(winners)} winner{'s' if len(winners) != 1 else ''} and "
                f"{len(losers_sold)} loser{'s' if len(losers_sold) != 1 else ''} in the window; "
                f"{len(losers_held)} position{'s' if len(losers_held) != 1 else ''} held below cost"
                + (f" (avg {avg_loss:.1f}%)" if losers_held else "")
            ),
            tickers=sorted({h.ticker for h in losers_held}) if disposition else [],
        )
    )

    # 5. Churn: repeated adds to one name, trades against the slot budget.
    adds_by: dict[str, int] = defaultdict(int)
    for b in buys:
        adds_by[b.ticker] += 1
    repeated = {t: n for t, n in adds_by.items() if n >= REPEAT_ADDS}
    budget = trade_slots.budget(db)
    months = WINDOW_DAYS / 30
    over_budget = bool(budget) and len(recent) > budget * months
    churn_bits = [f"{len(recent)} trade{'s' if len(recent) != 1 else ''} in {WINDOW_DAYS} days"]
    if budget:
        churn_bits.append(f"budget {budget}/period ≈ {budget * months:.0f}")
    if repeated:
        churn_bits.append(
            "repeated adds: " + ", ".join(f"{t} ×{n}" for t, n in sorted(repeated.items(), key=lambda x: -x[1]))
        )
    checks.append(
        ConductCheck(
            key="churn",
            label="Churn",
            level="warn" if repeated else "notice" if over_budget else "ok",
            detail=" · ".join(churn_bits),
            tickers=sorted(repeated),
        )
    )

    # 6. Fee drag: fees as % of traded value.
    traded = 0.0
    fees = 0.0
    for t in recent:
        value = _to_base(t.ticker, t.quantity * t.price, base)
        fee = _to_base(t.ticker, t.fees or 0.0, base)
        if value is not None:
            traded += value
        if fee is not None:
            fees += fee
    drag = fees / traded * 100 if traded > EPS else 0.0
    checks.append(
        ConductCheck(
            key="fee_drag",
            label="Fee drag",
            level="warn" if drag > FEE_WARN_PCT else "notice" if drag > FEE_NOTICE_PCT else "ok",
            detail=(
                f"{fees:,.2f} {base} of fees on {traded:,.0f} {base} traded ({drag:.2f}%)"
                if traded > EPS
                else "no trades in the window"
            ),
            tickers=[],
        )
    )

    # What the next trade on a name would trigger.
    flags: dict[str, list[str]] = {}
    names = {h.ticker for h in holdings} | {t.ticker for t in recent}
    for ticker in sorted(names):
        bits: list[str] = []
        n = adds_by.get(ticker, 0)
        if n >= REPEAT_ADDS - 1:
            bits.append(f"a buy now would be add #{n + 1} to {ticker} this quarter")
        last_sell = max((d for d in sell_days.get(ticker, []) if d <= today), default=None)
        if last_sell is not None and (today - last_sell).days <= ROUND_TRIP_DAYS:
            bits.append(f"sold {(today - last_sell).days} days ago — a buy would round-trip it")
        pct = _run_up_before(db, ticker, today + timedelta(days=1))
        if pct is not None and pct >= CHASE_PCT:
            bits.append(f"+{pct:.0f}% over {CHASE_SESSIONS} sessions — a buy now is chasing")
        if bits:
            flags[ticker] = bits

    return ConductReport(
        window_days=WINDOW_DAYS,
        since=since,
        trades=len(recent),
        currency=base,
        min_trade_amount=floor,
        checks=checks,
        next_trade_flags=flags,
    )


def digest_lines(report: ConductReport) -> list[str]:
    """The CONDUCT CHECKS digest section: every check with its level and
    evidence, then the next-trade flags — absent when nothing is flagged
    and no name carries a flag (the INVESTOR POLICY idiom)."""
    flagged = [c for c in report.checks if c.level != "ok"]
    if not flagged and not report.next_trade_flags:
        return []
    lines = [
        "",
        f"CONDUCT CHECKS (live, from the last {report.window_days} days of the trade log — "
        "apply them to today's orders)",
    ]
    for c in report.checks:
        lines.append(f"- {c.label} [{c.level}]: {c.detail}")
    if report.next_trade_flags:
        lines.append(
            "Next-trade flags: "
            + "; ".join(f"{t} — {' / '.join(b)}" for t, b in report.next_trade_flags.items())
        )
    if report.min_trade_amount:
        lines.append(
            f"Soft minimum per trade: {report.min_trade_amount:,.0f} {report.currency} — "
            "a smaller order is a habit the investor asked to be told about."
        )
    return lines
