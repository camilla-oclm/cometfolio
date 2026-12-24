"""Dividends and splits from Yahoo's stored history (stage 9, E1 and E9):
the dividends to confirm, the Income panel and the split offers.

Every GET here reads the database only. The history comes from the daily
read in services/actions.py; a page never asks Yahoo for it.
"""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import DividendDecision, Transaction, TxType
from app.routers.portfolio import record_transaction
from app.routers.settings import get_setting
from app.schemas import (
    DividendConfirm,
    DividendDecisionResult,
    DividendKeys,
    DividendSuggestions,
    IncomeReport,
    SplitDismissedOut,
    SplitOfferKey,
    SplitOfferOut,
    SplitOffers,
    TransactionCreate,
    TransactionOut,
)
from app.services import actions, corporate_actions, dividends
from app.services import portfolio as engine

router = APIRouter(prefix="/api/portfolio", tags=["income"])


@router.get("/dividends/suggestions", response_model=DividendSuggestions)
def dividend_suggestions(db: Session = Depends(get_db)):
    """The dividends to confirm: every ex-date on which the book held shares
    and that no recorded dividend covers, newest first; the ones dismissed;
    and the tickers whose suggestions are waiting (a split to settle first,
    an unknown unit). Nothing here is a recorded trade."""
    book = dividends.build(db)
    return DividendSuggestions(
        suggestions=book.open,
        dismissed=book.dismissed,
        waiting=book.waiting,
        checked_at=actions.status(db)["last"],
    )


def _confirmed_transaction(db: Session, decision: DividendDecision) -> Transaction | None:
    if decision.status != "confirmed" or decision.transaction_id is None:
        return None
    return db.get(Transaction, decision.transaction_id)


@router.post("/dividends/confirm", response_model=TransactionOut, status_code=201)
def confirm_dividend(
    payload: DividendConfirm, response: Response, db: Session = Depends(get_db)
):
    """Record a suggested dividend: creates the DIVIDEND transaction through
    the same checks and code as the Add transaction form, and remembers that
    this suggestion is answered (linked to the transaction). ``amount``
    defaults to the gross suggestion, ``paid_on`` (the transaction's date)
    to the ex-date.

    Confirming the same suggestion again (a double click, a second tab)
    creates nothing: it answers 200 with the transaction the first one made."""
    ticker, ex_date = payload.ticker, payload.ex_date
    decision = dividends.decision_for(db, ticker, ex_date)
    if decision is not None:
        tx = _confirmed_transaction(db, decision)
        if tx is not None:
            response.status_code = 200
            return tx
        if decision.status == "dismissed":
            raise HTTPException(409, "This suggestion was dismissed. Restore it first.")
        # A confirmation whose transaction is gone: clear it and go on.
        db.delete(decision)
        db.commit()
    suggestion = next(
        (s for s in dividends.build(db).open if s.ticker == ticker and s.ex_date == ex_date),
        None,
    )
    if suggestion is None:
        # Another request may have confirmed it between the check above and
        # this read (a double tap, a second tab): answer with its transaction,
        # like the check above does, not with "nothing to confirm".
        decision = dividends.decision_for(db, ticker, ex_date)
        tx = _confirmed_transaction(db, decision) if decision is not None else None
        if tx is not None:
            response.status_code = 200
            return tx
        raise HTTPException(
            404,
            f"No dividend to confirm for {ticker} on {ex_date.isoformat()}: "
            "it may already be recorded.",
        )
    notes = payload.notes
    if notes is None:
        notes = (
            f"ex-date {ex_date.isoformat()}: {suggestion.shares:g} x "
            f"{suggestion.per_share:g} {suggestion.currency} gross"
        )
    tx_payload = TransactionCreate(
        ticker=ticker,
        type=TxType.DIVIDEND,
        date=payload.paid_on or ex_date,
        quantity=0,
        price=payload.amount if payload.amount is not None else suggestion.amount,
        fees=0,
        notes=notes,
    )

    def link(tx: Transaction) -> None:
        db.add(DividendDecision(
            ticker=ticker, ex_date=ex_date, status="confirmed", transaction_id=tx.id
        ))

    try:
        return record_transaction(db, tx_payload, before_commit=link)
    except IntegrityError:
        # Another request confirmed it between the check and the commit: the
        # unique key refused this one, and nothing of it was saved.
        db.rollback()
        decision = dividends.decision_for(db, ticker, ex_date)
        tx = _confirmed_transaction(db, decision) if decision is not None else None
        if tx is None:
            raise HTTPException(409, "This suggestion was answered a moment ago.")
        response.status_code = 200
        return tx


@router.post("/dividends/dismiss", response_model=DividendDecisionResult)
def dismiss_dividends(payload: DividendKeys, db: Session = Depends(get_db)):
    """Dismiss suggestions (remembered: they do not come back). Only what is
    open right now is dismissed; anything else in the list is skipped."""
    open_now = {(s.ticker, s.ex_date) for s in dividends.build(db).open}
    changed = 0
    for item in payload.items:
        if (item.ticker, item.ex_date) not in open_now:
            continue
        db.add(DividendDecision(ticker=item.ticker, ex_date=item.ex_date, status="dismissed"))
        try:
            db.commit()
            changed += 1
        except IntegrityError:  # answered in another tab a moment ago
            db.rollback()
    return DividendDecisionResult(changed=changed)


@router.post("/dividends/restore", response_model=DividendDecisionResult)
def restore_dividends(payload: DividendKeys, db: Session = Depends(get_db)):
    """Bring dismissed suggestions back."""
    slack = timedelta(days=dividends.DECISION_DATE_SLACK_DAYS)
    changed = 0
    for item in payload.items:
        rows = db.scalars(
            select(DividendDecision).where(
                DividendDecision.ticker == item.ticker,
                DividendDecision.status == "dismissed",
                # Yahoo may have moved the ex-date since the dismissal.
                DividendDecision.ex_date >= item.ex_date - slack,
                DividendDecision.ex_date <= item.ex_date + slack,
            )
        ).all()
        for row in rows:
            db.delete(row)
            changed += 1
    db.commit()
    return DividendDecisionResult(changed=changed)


@router.get("/income", response_model=IncomeReport)
def income(db: Session = Depends(get_db)):
    """Recorded dividends per month (24 months) and per year by ticker, the
    last 12 months, an estimate for the next 12 (today's shares x the last
    12 months' dividends per share) and the yield on cost per holding, in
    the base currency at each payment date's stored rate."""
    return dividends.income_report(db, get_setting(db, "base_currency"))


@router.get("/splits/offers", response_model=SplitOffers)
def split_offers(db: Session = Depends(get_db)):
    """The splits Yahoo lists that the book may not include yet, and the
    offers that were dismissed. Apply one with POST /api/portfolio/splits
    (ticker, ratio, effective_date = the offer's date)."""
    txs = list(db.scalars(select(Transaction)).all())
    held = {t.upper() for t in engine.open_positions(engine.replay(txs))}
    offers = corporate_actions.split_offers(db, txs)
    return SplitOffers(
        offers=[
            SplitOfferOut(
                ticker=o.ticker, date=o.date, ratio=o.ratio, label=o.label,
                state=o.state, reason=o.reason, trades=o.trades, held=o.ticker in held,
            )
            for o in offers
        ],
        dismissed=[
            SplitDismissedOut(
                ticker=d.ticker, date=d.effective_date, ratio=d.ratio,
                label=corporate_actions.split_label(d.ratio),
            )
            for d in corporate_actions.dismissed_offers(db)
        ],
    )


def _listed_ratio(db: Session, key: SplitOfferKey) -> float:
    """The stored ratio of the split the key names; 404 unless Yahoo lists
    it for the ticker."""
    for e in actions.splits_by_ticker(db).get(key.ticker, []):
        if e.date == key.date and abs(e.ratio / key.ratio - 1) < 1e-6:
            return e.ratio
    raise HTTPException(404, f"No such split is listed for {key.ticker}")


@router.post("/splits/offers/dismiss", response_model=DividendDecisionResult)
def dismiss_split_offer(key: SplitOfferKey, db: Session = Depends(get_db)):
    """Turn a split offer down (remembered). Changes no trade."""
    if key.date > date.today():
        raise HTTPException(422, "date cannot be in the future")
    ratio = _listed_ratio(db, key)
    changed = corporate_actions.set_offer_dismissed(db, key.ticker, key.date, ratio, True)
    return DividendDecisionResult(changed=int(changed))


@router.post("/splits/offers/restore", response_model=DividendDecisionResult)
def restore_split_offer(key: SplitOfferKey, db: Session = Depends(get_db)):
    """Bring a dismissed split offer back."""
    changed = corporate_actions.set_offer_dismissed(db, key.ticker, key.date, key.ratio, False)
    return DividendDecisionResult(changed=int(changed))
