import csv
import io
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from fastapi.responses import PlainTextResponse

from app.database import get_db
from app.models import AdviceCall, CashFlow, PriceBar, Transaction, TxType, WatchlistItem
from app.schemas import (
    ConductReport,
    ContributionReport,
    DepositSplit,
    AllocationSlice,
    CashReport,
    HistoryPoint,
    Holding,
    ImportPreview,
    ImportRequest,
    ImportResult,
    ImportRow,
    KnownTickers,
    PastCloseOut,
    PerformancePoint,
    PortfolioSummary,
    QuoteOut,
    QuoteRefreshResult,
    ShareCardData,
    SplitRequest,
    SplitResult,
    TransactionCreate,
    TransactionOut,
)
from app.routers.settings import get_setting
from app.services import deposit_split as deposit_split_service
from app.services import (
    cash,
    corporate_actions,
    csv_text,
    dividends,
    earnings,
    fx,
    importer,
    market_data,
    price_moves,
    risk,
)
from app.services import orders as orders_service
from app.services.quotes import display_currency, quote_state
from app.services import conduct
from app.services import portfolio as engine

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])

# Nothing real is older than this; a mistyped year (0026, 1926) is refused.
MIN_DATE = date(1970, 1, 1)


def _csv_num(value: float) -> str:
    """Full-precision number for the CSV export. repr() round-trips a float;
    its exponent form (1e-05) is not read back by the importer, so a plain
    decimal is written for those."""
    text = repr(float(value))
    if "e" in text or "E" in text:
        text = format(Decimal(text), "f")
    return text


def _all_transactions(db: Session) -> list[Transaction]:
    return list(db.scalars(select(Transaction)).all())


@router.get("/transactions", response_model=list[TransactionOut])
def list_transactions(db: Session = Depends(get_db)):
    """The full log, each row carrying its display currency and P&L —
    realized for sells (average-cost replay), price-move-since for buys
    (vs the last STORED close; offline, so exited names still price).
    Deliberately no live quotes: this list must render instantly."""
    txs = list(
        db.scalars(
            select(Transaction).order_by(Transaction.date.desc(), Transaction.id.desc())
        ).all()
    )
    buy_tickers = {t.ticker for t in txs if t.type in (TxType.BUY, TxType.RSU)}
    last_closes: dict[str, float] = {}
    if buy_tickers:
        newest = (
            select(
                PriceBar.ticker,
                func.max(PriceBar.date).label("d"),
            )
            .where(PriceBar.ticker.in_(buy_tickers))
            .group_by(PriceBar.ticker)
            .subquery()
        )
        last_closes = {
            t: c
            for t, c in db.execute(
                select(PriceBar.ticker, PriceBar.close).join(
                    newest,
                    (PriceBar.ticker == newest.c.ticker)
                    & (PriceBar.date == newest.c.d),
                )
            )
        }
    # Stored closes are raw vendor units (pence for a London listing quoted
    # in pence) while transaction prices are entered in main units —
    # normalise before comparing. Offline: the stored currency, else the
    # suffix guess; a London close whose unit is unknown gives no figure.
    normalized = {
        t: fx.normalize(fx.ticker_currency(t, {}), c)[1] for t, c in last_closes.items()
    }
    last_closes = {t: c for t, c in normalized.items() if c is not None}
    outcomes = engine.transaction_outcomes(txs, last_closes)
    out = []
    for t in txs:
        row = TransactionOut.model_validate(t)
        # Stored currency, else the suffix guess — offline.
        row.currency = display_currency(t.ticker, {})
        for k, v in outcomes.get(t.id, {}).items():
            setattr(row, k, v)
        out.append(row)
    return out


def _validate_transaction(payload: TransactionCreate) -> None:
    if payload.type.value in ("BUY", "SELL", "RSU") and (payload.quantity <= 0 or payload.price <= 0):
        raise HTTPException(422, "BUY/SELL/RSU requires positive quantity and price")
    if payload.type.value == "DIVIDEND" and payload.price <= 0:
        raise HTTPException(422, "DIVIDEND requires a positive total amount in price")
    # A future trade date skews history/XIRR; cashflows already rejects it.
    if payload.date > date.today():
        raise HTTPException(422, "date cannot be in the future")
    if payload.date < MIN_DATE:
        raise HTTPException(422, "date cannot be before 1970-01-01")


def _refuse_oversell(
    db: Session, payload: TransactionCreate, row_id: int | None = None
) -> None:
    """A SELL larger than what the log says is held at its place in the
    replay is almost always a typo or a missing earlier buy: say so, unless
    the caller opts in. ``row_id`` is the row being edited."""
    if payload.type != TxType.SELL or payload.allow_oversell:
        return
    txs = _all_transactions(db)

    def fits(held: float) -> bool:
        return payload.quantity <= held + engine.OVERSELL_TOLERANCE

    held = engine.quantity_held_on(txs, payload.ticker, payload.date, row_id)
    if fits(held):
        return
    # The form offers "record it anyway" for an answer that starts this way.
    message = (
        f"You hold {held:g} of {payload.ticker} on that date, but this sells "
        f"{payload.quantity:g}. "
    )
    others = [t for t in txs if t.id != row_id]
    if row_id is not None and fits(
        engine.quantity_held_on(others, payload.ticker, payload.date)
    ):
        raise HTTPException(
            422,
            message + "A buy of that day entered later than this sale doesn't count: "
            "trades of one day are read in the order they were entered. Delete the "
            "sale and add it again to put it after the buy.",
        )
    raise HTTPException(
        422,
        message + "Check the quantity, or record it anyway if earlier buys are "
        "missing from the log.",
    )


def _validate_call_link(db: Session, payload: TransactionCreate) -> None:
    """The Filled button names the call it answers (2026-09-10): the link
    must point at a real call on the same name and side, or it is a stale
    click — the same rule the Placed button's order link follows."""
    if payload.advice_call_id is None:
        return
    call = db.get(AdviceCall, payload.advice_call_id)
    want = TxType.BUY if call is not None and call.action == "buy" else TxType.SELL
    if call is None or call.ticker != payload.ticker or payload.type != want:
        raise HTTPException(422, "advice_call_id must name a call on this ticker and side")


def record_transaction(
    db: Session, payload: TransactionCreate, before_commit=None
) -> Transaction:
    """The one way a single transaction is created: the checks, the row, the
    commit, the order link. The Add transaction form and a confirmed
    dividend suggestion both come through here, so both are held to the same
    rules and read the same everywhere after (cash, XIRR, the list).
    ``before_commit(tx)`` runs with the row flushed (it has its id) and not
    yet committed: what it adds is saved with the row or not at all."""
    _validate_transaction(payload)
    _validate_call_link(db, payload)
    _refuse_oversell(db, payload)
    tx = Transaction(**payload.model_dump(exclude={"order_id", "allow_oversell"}))
    db.add(tx)
    if before_commit is not None:
        db.flush()
        before_commit(tx)
    db.commit()
    db.refresh(tx)
    # The named order (✓ flow) or, failing that, the one order resting on
    # this ticker+side that day just filled — link it.
    if orders_service.note_fill(
        db, tx.ticker, tx.type, tx.id, order_id=payload.order_id, traded_on=tx.date
    ):
        db.commit()
    return tx


@router.post("/transactions", response_model=TransactionOut, status_code=201)
def create_transaction(payload: TransactionCreate, db: Session = Depends(get_db)):
    return record_transaction(db, payload)


@router.put("/transactions/{tx_id}", response_model=TransactionOut)
def update_transaction(
    tx_id: int, payload: TransactionCreate, db: Session = Depends(get_db)
):
    tx = db.get(Transaction, tx_id)
    if tx is None:
        raise HTTPException(404, "Transaction not found")
    _validate_transaction(payload)
    _validate_call_link(db, payload)
    _refuse_oversell(db, payload, row_id=tx_id)
    # A dividend confirmed from a suggestion stays that suggestion's answer
    # through any edit of its date, amount or notes. Turned into another
    # type or moved to another ticker it no longer is that dividend.
    if tx.type == TxType.DIVIDEND and (
        payload.type != TxType.DIVIDEND or payload.ticker != tx.ticker
    ):
        dividends.forget_transaction(db, tx.id)
    moved = payload.ticker != tx.ticker or payload.type != tx.type
    fields = payload.model_dump(exclude={"order_id", "allow_oversell"})
    if "advice_call_id" not in payload.model_fields_set:
        # The edit form doesn't send the link: not sent is not changed, or a
        # corrected note took the trade away from its call. A link is to a
        # call on one ticker and side, so moving off either drops it.
        fields["advice_call_id"] = None if moved else tx.advice_call_id
    for field, value in fields.items():
        setattr(tx, field, value)
    if moved:
        # The order it had filled is resting again, and the trade may be the
        # fill of one on the new ticker and side. Flushed in between: the
        # match reads the table.
        orders_service.unlink_fill(db, tx.id)
        db.flush()
        orders_service.note_fill(
            db, tx.ticker, tx.type, tx.id, order_id=payload.order_id, traded_on=tx.date
        )
    db.commit()
    db.refresh(tx)
    return tx


@router.delete("/transactions/{tx_id}", status_code=204)
def delete_transaction(tx_id: int, db: Session = Depends(get_db)):
    tx = db.get(Transaction, tx_id)
    if tx is None:
        raise HTTPException(404, "Transaction not found")
    # The order this transaction filled goes back to resting: a deleted
    # fill is usually a wrong entry about to be re-recorded, and a "filled"
    # order with no transaction kept the scorecard counting the call as
    # acted on with no trade behind it. Cancel it by hand if it is gone.
    orders_service.unlink_fill(db, tx.id)
    # A dividend confirmed from a suggestion: with its transaction gone the
    # suggestion is open again (dismiss it there if it should stay away).
    dividends.forget_transaction(db, tx.id)
    db.delete(tx)
    db.commit()


@router.post("/splits", response_model=SplitResult)
def apply_split(payload: SplitRequest, db: Session = Depends(get_db)):
    """Apply a stock split to every stored per-share figure on a ticker
    dated before the effective day — trades, resting orders, price alerts,
    the watchlist target, the scorecard's anchors — and purge its price
    history for a refetch on the adjusted basis. One transaction; the
    counts say what moved. The apply is recorded: the same split (ticker,
    day, ratio) a second time is refused with 409 and changes nothing, and
    a split Yahoo lists is no longer offered once it is applied here."""
    if payload.effective_date > date.today():
        raise HTTPException(422, "effective_date cannot be in the future")
    try:
        return corporate_actions.apply_split(
            db, payload.ticker, payload.ratio, payload.effective_date
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except corporate_actions.AlreadyApplied as exc:
        raise HTTPException(409, str(exc))


@router.get("/tickers", response_model=KnownTickers)
def known_tickers(db: Session = Depends(get_db)):
    """Open-position and watchlist tickers, for autocomplete. No market data."""
    state = engine.replay(_all_transactions(db))
    holdings = sorted(engine.open_positions(state))
    watchlist = sorted(
        w.ticker for w in db.scalars(select(WatchlistItem)).all()
    )
    return KnownTickers(holdings=holdings, watchlist=watchlist)


@router.get("/quote/{ticker}", response_model=QuoteOut)
def quote(ticker: str):
    """Current price for one ticker (native currency), e.g. to prefill forms."""
    t = ticker.strip().upper()
    info = market_data.get_info(t)
    raw = market_data.get_quotes([t]).get(t, {})
    ccy, price, _ = quote_state(t, raw, info)
    return QuoteOut(
        ticker=t,
        price=round(price, 4) if price is not None else None,
        currency=ccy,
        name=info.get("shortName") or info.get("longName") or "",
    )


@router.get("/close/{ticker}", response_model=PastCloseOut)
def past_close(ticker: str, day: date, db: Session = Depends(get_db)):
    """What a share closed at on a past day (native currency), to prefill a
    trade of that day: the price as it traded then, on the share count the
    book uses for that day. Nulls when Yahoo has no close near it."""
    t = ticker.strip().upper()
    info = market_data.get_info(t)
    out = PastCloseOut(ticker=t, currency=display_currency(t, info))
    found = market_data.get_past_close(t, day) if day >= MIN_DATE else None
    if found is None:
        return out
    close, undone, kept = corporate_actions.price_on_book_count(
        db, t, day, found["close"], found["splits"]
    )
    _, price = fx.normalize(fx.ticker_currency(t, info), close)
    if price is None:  # a London listing whose unit is unknown: no guess
        return out
    out.day = found["date"]
    out.price = round(price, 4)
    out.before_splits = [corporate_actions.split_label(r) for r in undone]
    out.after_splits = [corporate_actions.split_label(r) for r in kept]
    return out


def _clean_mapping(mapping: dict[str, str]) -> dict[str, str]:
    return {k.upper(): v.strip().upper() for k, v in mapping.items() if v.strip()}


_NEW_ROW_ID = 10**12  # statement rows sort after stored rows of the same date


def _match_statement(db: Session, result, tickers: dict[str, str]):
    """(the statement rows not stored yet, as light rows with a sort id; the
    stored rows no statement row stands for; the applied splits). The preview
    and the import both start here, so they agree on what is new. ``tickers``
    maps the broker's symbols to ours."""
    rows = [
        SimpleNamespace(
            id=_NEW_ROW_ID + i, ticker=tickers.get(row.ticker, row.ticker), type=row.type,
            date=row.date, quantity=row.quantity, price=row.price, fees=row.fees,
            notes=row.notes,
        )
        for i, row in enumerate(result.rows)
    ]
    stored = _all_transactions(db)
    splits = corporate_actions.applied_splits(db, stored)
    fresh, unmatched = importer.match_stored(rows, stored, splits)
    return fresh, unmatched, splits


def _statement_oversells(db: Session, fresh: list) -> list:
    """Statement rows that sell more than the stored log plus the statement
    rows the commit would actually add (mapped, not already stored) hold."""
    stored = _all_transactions(db)
    return [t for t, _ in engine.oversold_sells(stored + fresh) if t.id >= _NEW_ROW_ID]


def _confirmed_dividend_note(row) -> str:
    return (
        f"{row.date.isoformat()} DIVIDEND {row.ticker} {row.price:g}: skipped, you "
        "already confirmed this dividend from a suggestion."
    )


@router.post("/import/preview", response_model=ImportPreview)
def import_preview(payload: ImportRequest, db: Session = Depends(get_db)):
    result = importer.parse_statement(payload.content)
    counts: dict[str, int] = {}
    for tx in result.rows:
        counts[tx.type.value] = counts.get(tx.type.value, 0) + 1
    # A statement that starts mid-history sells shares it never shows buying.
    # Still imported (the commit does not refuse); the user just gets told.
    warnings = list(result.warnings)
    fresh, unmatched, splits = _match_statement(
        db, result, {**result.suggested_mapping, **_clean_mapping(payload.mapping)}
    )
    for t in _statement_oversells(db, fresh):
        warnings.append(
            f"{t.date.isoformat()} SELL {t.ticker}: sells more than the recorded "
            "position: are earlier buys missing?"
        )
    # A dividend already confirmed from a suggestion (stage 9): the commit
    # skips the statement's row for it.
    confirmed = dividends.statement_duplicates(db, fresh)
    for i in sorted(confirmed):
        warnings.append(_confirmed_dividend_note(fresh[i]))
    adding = [row for i, row in enumerate(fresh) if i not in confirmed]
    warnings.extend(importer.lookalike_warnings(adding, unmatched, splits))
    warnings.extend(importer.before_split_warnings(adding, splits))
    return ImportPreview(
        transactions=[
            ImportRow(ticker=t.ticker, type=t.type, date=t.date, quantity=t.quantity,
                      price=t.price, fees=t.fees, currency=t.currency)
            for t in result.rows
        ],
        counts=counts,
        cash_flow_count=len(result.cash_flows),
        warnings=warnings,
        suggested_mapping=result.suggested_mapping,
    )


@router.post("/import", response_model=ImportResult)
def import_commit(payload: ImportRequest, db: Session = Depends(get_db)):
    result = importer.parse_statement(payload.content)
    if not result.rows and not result.cash_flows:
        raise HTTPException(422, "No importable transactions found in the file")

    mapping = _clean_mapping(payload.mapping)
    for theirs, ours in mapping.items():
        if len(ours) > importer.MAX_TICKER_LENGTH:
            raise HTTPException(
                422, f"The Yahoo ticker given for {theirs} is longer than "
                f"{importer.MAX_TICKER_LENGTH} characters"
            )
    fresh, _, _ = _match_statement(db, result, mapping)
    skipped = len(result.rows) - len(fresh)
    imported = 0
    # A dividend the owner already confirmed from a suggestion (stage 9): the
    # statement's row for the same payment has another date and usually the
    # net amount, so the exact check above lets it through. Skipped here, or
    # the payment would be in the book twice.
    confirmed = dividends.statement_duplicates(db, fresh)
    warnings = list(result.warnings)
    for i, item in enumerate(fresh):
        if i in confirmed:
            skipped += 1
            warnings.append(_confirmed_dividend_note(item))
            continue
        db.add(Transaction(
            ticker=item.ticker, type=item.type, date=item.date, quantity=item.quantity,
            price=item.price, fees=item.fees, notes=item.notes,
        ))
        # Imported fills close their resting order too (unlinked — the bulk
        # path has no per-row id before the flush, and the link is a nicety).
        orders_service.note_fill(db, item.ticker, item.type, traded_on=item.date)
        imported += 1

    # Deposits/withdrawals feed the goal tracker — same multiset dedup.
    existing_flows: dict[tuple, int] = {}
    for flow in db.scalars(select(CashFlow)).all():
        k = (flow.date.isoformat(), round(flow.amount, 2), flow.currency)
        existing_flows[k] = existing_flows.get(k, 0) + 1

    imported_flows = 0
    skipped_flows = 0
    # An exchange's two rows share a label in the file: both are imported under
    # one new pair_id, or (when either is already stored) both are skipped.
    pair_rows: dict[str, list] = {}
    for cf in result.cash_flows:
        if cf.kind == "exchange":
            pair_rows.setdefault(cf.pair, []).append(cf)
            continue
        k = (cf.date.isoformat(), round(cf.amount, 2), cf.currency)
        if existing_flows.get(k, 0) > 0:
            existing_flows[k] -= 1
            skipped_flows += 1
            continue
        db.add(CashFlow(date=cf.date, amount=cf.amount, currency=cf.currency,
                        notes=cf.notes, kind=cf.kind))
        imported_flows += 1
    next_pair = (db.scalar(select(func.max(CashFlow.pair_id))) or 0) + 1
    for rows in pair_rows.values():
        keys = [(r.date.isoformat(), round(r.amount, 2), r.currency) for r in rows]
        if any(existing_flows.get(k, 0) > 0 for k in keys):
            for k in keys:
                if existing_flows.get(k, 0) > 0:
                    existing_flows[k] -= 1
            skipped_flows += len(rows)
            continue
        for r in rows:
            db.add(CashFlow(date=r.date, amount=r.amount, currency=r.currency,
                            notes=r.notes, kind="exchange", pair_id=next_pair))
        next_pair += 1
        imported_flows += len(rows)

    db.commit()

    return ImportResult(
        imported=imported,
        skipped_duplicates=skipped,
        imported_cash_flows=imported_flows,
        skipped_duplicate_flows=skipped_flows,
        warnings=warnings,
    )


@router.get("/holdings", response_model=list[Holding])
def holdings(db: Session = Depends(get_db)):
    base = get_setting(db, "base_currency")
    rows = engine.build_holdings(_all_transactions(db), base_currency=base)
    # Known report dates from the earnings-calendar cache — a Setting read,
    # never a network call, so this endpoint stays instant.
    edates = earnings.next_earnings(db, [h.ticker for h in rows])
    for h in rows:
        h.next_earnings = edates.get(h.ticker.upper())
    # 1W / 1M / YTD price moves: stored closes only, never the network.
    moves = price_moves.period_moves(db, [h.ticker for h in rows])
    for h in rows:
        m = moves.get(h.ticker.upper(), {})
        h.return_1w, h.return_1m, h.return_ytd = m.get("1w"), m.get("1m"), m.get("ytd")
    return rows


@router.get("/summary", response_model=PortfolioSummary)
def summary(db: Session = Depends(get_db)):
    base = get_setting(db, "base_currency")
    s = engine.build_summary(_all_transactions(db), base_currency=base)
    report = cash.build_cash_positions(db, base_currency=base)
    s.cash_total = report.total_base if report.has_flows else None
    return s


@router.post("/refresh", response_model=QuoteRefreshResult)
def refresh_quotes(db: Session = Depends(get_db)):
    """Force a live quote pull for everything the app tracks — the
    dashboard's ↻ button. Reads are otherwise served from the per-ticker
    quote cache, kept warm by the 15-minute background refresh (the feed
    itself is ~15 min delayed, so that cadence loses nothing)."""
    from app.services import price_store
    from app.services.maintenance import tracked_symbols

    symbols, pairs, start = tracked_symbols(db)
    if symbols:
        quotes = market_data.get_quotes(symbols + pairs, fresh=True)
        if start:
            # Same cross-check the 15-minute warmer runs: the button doubles
            # as the manual "re-examine the price store" lever.
            price_store.verify_against_quotes(quotes, start, session=db)
    return QuoteRefreshResult(refreshed=len(symbols) + len(pairs))


def _benchmark(db: Session, override: str | None) -> str:
    """Query-param override, else the stored benchmark setting."""
    return (override or get_setting(db, "benchmark")).upper()


@router.get("/history", response_model=list[HistoryPoint])
def history(benchmark: str | None = None, db: Session = Depends(get_db)):
    base = get_setting(db, "base_currency")
    return engine.build_history(
        _all_transactions(db),
        benchmark=_benchmark(db, benchmark),
        base_currency=base,
        cash_flows=list(db.scalars(select(CashFlow)).all()),
    )


@router.get("/performance", response_model=list[PerformancePoint])
def performance(benchmark: str | None = None, db: Session = Depends(get_db)):
    base = get_setting(db, "base_currency")
    return engine.build_performance(
        _all_transactions(db), benchmark=_benchmark(db, benchmark), base_currency=base
    )


@router.get("/share-card", response_model=ShareCardData)
def share_card(
    period: str = "ytd", benchmark: str | None = None, db: Session = Depends(get_db)
):
    """Data for the shareable performance card (both tiers; the percent
    tier's redaction happens in the card template, which never reads the
    euro fields)."""
    if period not in engine.PERIOD_LABELS:
        raise HTTPException(422, "period must be one of 1m, ytd, 1y, max")
    base = get_setting(db, "base_currency")
    card = engine.build_share_card(
        _all_transactions(db),
        period=period,
        benchmark=_benchmark(db, benchmark),
        base_currency=base,
    )
    if card is None:
        raise HTTPException(404, "No priced history to build a card from")
    return card


@router.get("/contribution", response_model=ContributionReport)
def contribution(
    period: str = "1mo",
    since: date | None = None,
    benchmark: str | None = None,
    db: Session = Depends(get_db),
):
    """What moved the portfolio: each ticker's contribution (percentage
    points, dividends included, closed positions included) to the period's
    time-weighted return, which is also the report's total. The window is
    the Dashboard chart's: `since` is its exact cutoff date (it wins when
    sent); without it the pill's own rule applies (today minus the pill's
    days, in UTC). No AI; every read is from stored prices."""
    if period not in engine.CONTRIBUTION_PERIODS:
        raise HTTPException(422, "period must be one of 1mo, 3mo, 6mo, 1y, all")
    cutoff = since if since is not None else engine.contribution_cutoff(period)
    return engine.build_contribution(
        _all_transactions(db),
        since=cutoff,
        benchmark=_benchmark(db, benchmark),
        base_currency=get_setting(db, "base_currency"),
    )


@router.get("/deposit-split", response_model=DepositSplit)
def deposit_split(
    amount: float = Query(..., gt=0, le=deposit_split_service.MAX_AMOUNT, allow_inf_nan=False),
    db: Session = Depends(get_db),
):
    """Where a deposit of `amount` (base currency) would go if it filled the
    themes furthest below their caps first. Arithmetic from the caps, not
    advice; the 'before' weights are the Risk page's own."""
    base = get_setting(db, "base_currency")
    return deposit_split_service.build_deposit_split(
        engine.build_holdings(_all_transactions(db), base),
        risk.themes_config(db),
        amount,
        base,
    )


@router.get("/allocation", response_model=list[AllocationSlice])
def allocation(by: str = "ticker", db: Session = Depends(get_db)):
    if by not in ("ticker", "sector"):
        raise HTTPException(422, "by must be 'ticker' or 'sector'")
    base = get_setting(db, "base_currency")
    return engine.build_allocation(_all_transactions(db), by=by, base_currency=base)


@router.get("/cash", response_model=CashReport)
def cash_positions(db: Session = Depends(get_db)):
    """Uninvested cash per currency, derived from cash flows and trades."""
    base = get_setting(db, "base_currency")
    return cash.build_cash_positions(db, base_currency=base)


@router.get("/conduct", response_model=ConductReport)
def conduct_report(db: Session = Depends(get_db)):
    """The journal's conduct audit as live checks (2026-09-06 review U13):
    round trips, small adds, chasing, the disposition effect, churn and
    fee drag over the last 90 days of the trade log, plus what the next
    trade on each name would trigger. No LLM; the only network is the
    quote cache the holdings read."""
    base = get_setting(db, "base_currency").strip().upper() or "USD"
    return conduct.build(db, base)


@router.get("/risk")
def risk_report(benchmark: str | None = None, db: Session = Depends(get_db)):
    base = get_setting(db, "base_currency")
    return risk.build_risk(
        _all_transactions(db),
        base_currency=base,
        benchmark=_benchmark(db, benchmark),
        themes=risk.themes_config(db),
    )


@router.get("/export.csv", response_class=PlainTextResponse)
def export_csv(db: Session = Depends(get_db)):
    """The whole book in the app's generic CSV format (re-importable): the
    transactions, then the cash rows (DEPOSIT, WITHDRAWAL, INTEREST, REWARD,
    EXCHANGE: the signed amount in `price`, the currency, and for an exchange
    a `pair` label shared by its two rows). A transaction's `currency` is
    informational; the import ignores it (it follows the ticker). It is the
    ticker's stored quote currency, else the suffix guess: no network."""
    # Use csv.writer so notes with commas, quotes or newlines are quoted/escaped
    # correctly — the importer reads with csv.reader, so the round-trip holds.
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["date", "ticker", "type", "quantity", "price", "fees", "notes",
                     "currency", "pair"])
    for t in sorted(_all_transactions(db), key=lambda t: (t.date, t.id or 0)):
        writer.writerow([
            t.date.isoformat(), csv_text.write_text(t.ticker), t.type.value,
            _csv_num(t.quantity), _csv_num(t.price), _csv_num(t.fees), csv_text.write_text(t.notes or ""),
            display_currency(t.ticker, {}), "",
        ])
    flows = db.scalars(select(CashFlow).order_by(CashFlow.date, CashFlow.id)).all()
    for f in flows:
        writer.writerow([
            f.date.isoformat(), "", f.kind.upper(), "", _csv_num(f.amount), "",
            csv_text.write_text(f.notes or ""), f.currency,
            f.pair_id if f.kind == "exchange" and f.pair_id is not None else "",
        ])
    return PlainTextResponse(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=transactions.csv"},
    )
