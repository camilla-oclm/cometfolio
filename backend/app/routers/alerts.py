from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import COST_RULES, DAY_RULES, Alert, AlertRule, WatchlistItem
from app.schemas import (
    AlertCreate,
    AlertOut,
    AlertPatch,
    AlertRow,
    AlertSummary,
    TriggeredAlert,
)
from app.services import alerts as alert_engine
from app.services import market_data
from app.services.quotes import display_currency, pct_to_level, quote_state

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@router.get("", response_model=list[AlertRow])
def list_alerts(db: Session = Depends(get_db)):
    """All alerts with live market state, newest first. Evaluates armed
    alerts first, so the page is current between background refreshes."""
    alert_engine.evaluate(db)
    items = list(db.scalars(select(Alert).order_by(Alert.id.desc())).all())
    if not items:
        return []
    quotes = market_data.get_quotes(sorted({a.ticker for a in items}))
    # One replay for every cost alert's average cost, none without one.
    costs = (
        alert_engine.average_costs(db) if any(a.rule in COST_RULES for a in items) else {}
    )
    rows = []
    for a in items:
        ccy, price, day_pct = quote_state(a.ticker, quotes.get(a.ticker, {}))
        info = market_data.get_info(a.ticker)
        to_trigger = None
        held = avg_cost = trigger_price = None
        if a.rule in COST_RULES:
            avg_cost = costs.get(a.ticker)
            held = avg_cost is not None
            trigger_price = alert_engine.cost_trigger_price(a.rule, a.threshold, avg_cost)
        if a.triggered_at is None:
            if a.rule in (AlertRule.PRICE_ABOVE, AlertRule.PRICE_BELOW):
                to_trigger = pct_to_level(a.threshold, price)
            elif trigger_price is not None:
                to_trigger = pct_to_level(trigger_price, price)
        rows.append(
            AlertRow(
                id=a.id,
                ticker=a.ticker,
                name=info.get("shortName") or info.get("longName") or "",
                rule=a.rule,
                threshold=a.threshold,
                notes=a.notes,
                currency=ccy,
                price=price,
                day_change_pct=day_pct,
                to_trigger_pct=to_trigger,
                created_at=a.created_at,
                triggered_at=a.triggered_at,
                triggered_price=a.triggered_price,
                seen_at=a.seen_at,
                repeat=a.repeat,
                session_only=a.session_only,
                held=held,
                avg_cost=avg_cost,
                trigger_price=trigger_price,
                watchlist_item_id=a.watchlist_item_id,
                advice_call_id=a.advice_call_id,
            )
        )
    return rows


@router.get("/summary", response_model=AlertSummary)
def summary(db: Session = Depends(get_db)):
    """Lightweight poll target for the sidebar badge and notifications."""
    alert_engine.evaluate(db)
    items = list(db.scalars(select(Alert)).all())
    triggered = [a for a in items if a.triggered_at is not None]
    unseen = sorted(
        (a for a in triggered if a.seen_at is None),
        key=lambda a: a.triggered_at,
        reverse=True,
    )
    latest = [
        TriggeredAlert(
            id=a.id,
            ticker=a.ticker,
            rule=a.rule,
            threshold=a.threshold,
            triggered_price=a.triggered_price,
            currency=display_currency(a.ticker),
            triggered_at=a.triggered_at,
        )
        for a in unseen[:5]
    ]
    return AlertSummary(
        armed=len(items) - len(triggered),
        triggered=len(triggered),
        unseen=len(unseen),
        latest=latest,
    )


@router.post("", response_model=AlertOut, status_code=201)
def create_alert(payload: AlertCreate, db: Session = Depends(get_db)):
    if payload.rule in COST_RULES and payload.ticker not in alert_engine.average_costs(db):
        raise HTTPException(
            422,
            f"You don't hold {payload.ticker}, so there is no average cost to measure from",
        )
    dup = db.scalar(
        select(Alert).where(
            Alert.ticker == payload.ticker,
            Alert.rule == payload.rule,
            Alert.threshold == payload.threshold,
            Alert.repeat == payload.repeat,
            Alert.session_only == payload.session_only,
            # Armed, or a repeat alert that will come back by itself.
            or_(Alert.triggered_at.is_(None), Alert.repeat.is_(True)),
            # Bell-linked and call-linked alerts live in their own
            # namespaces: a manual alert may coexist with an identical
            # watchlist-target or advisor-anchor one.
            Alert.watchlist_item_id.is_(None),
            Alert.advice_call_id.is_(None),
        )
    )
    if dup:
        raise HTTPException(409, "An identical armed alert already exists")
    alert = Alert(**payload.model_dump())
    db.add(alert)
    db.commit()
    db.refresh(alert)
    return alert


@router.patch("/{alert_id}", response_model=AlertOut)
def update_alert(alert_id: int, payload: AlertPatch, db: Session = Depends(get_db)):
    """Change the two switches of a user-made alert. The watchlist bell and
    the advisor's anchor alerts are app-managed: they keep both switches off."""
    alert = db.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    if alert.watchlist_item_id is not None or alert.advice_call_id is not None:
        raise HTTPException(409, "This alert is managed by the app; its options can't be changed")
    if payload.repeat and alert.rule not in DAY_RULES:
        raise HTTPException(422, "Repeat is only for the day-move rules")
    if payload.repeat is not None:
        alert.repeat = payload.repeat
    if payload.session_only is not None:
        alert.session_only = payload.session_only
    db.commit()
    db.refresh(alert)
    return alert


@router.post("/seen")
def mark_seen(db: Session = Depends(get_db)) -> dict[str, int]:
    """Acknowledge all triggered alerts (clears the sidebar badge)."""
    now = datetime.now(timezone.utc)
    pending = db.scalars(
        select(Alert).where(Alert.triggered_at.is_not(None), Alert.seen_at.is_(None))
    ).all()
    for a in pending:
        a.seen_at = now
    db.commit()
    return {"marked": len(pending)}


@router.post("/{alert_id}/rearm", response_model=AlertOut)
def rearm(alert_id: int, db: Session = Depends(get_db)):
    """Clear the trigger so the alert can fire again (a repeat alert too: it is
    then eligible at once, even in the session it fired in).

    For a watchlist bell, re-derive the direction from a live quote (the same
    contract as arming from the Watchlist): after firing on a dip the bell must
    flip to PRICE_ABOVE and wait for recovery, not keep the stale PRICE_BELOW
    and re-fire instantly on the next read."""
    alert = db.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    if alert.watchlist_item_id is not None:
        item = db.get(WatchlistItem, alert.watchlist_item_id)
        if item is not None and item.target_price is not None:
            # arm_target re-derives rule/threshold and clears trigger state;
            # it changes nothing (returns None) when no live price is available,
            # so the plain clear below still applies as a fallback.
            alert_engine.arm_target(db, item)
    alert.triggered_at = None
    alert.triggered_price = None
    alert.triggered_session = None
    alert.seen_at = None
    # The push state goes with the trigger (as in alerts._reset_trigger).
    alert.pushed_at = None
    alert.push_attempts = 0
    db.commit()
    db.refresh(alert)
    return alert


@router.delete("/{alert_id}", status_code=204)
def delete_alert(alert_id: int, db: Session = Depends(get_db)):
    alert = db.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    db.delete(alert)
    db.commit()
