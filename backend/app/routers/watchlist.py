from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Alert, Theme, WatchlistItem
from app.schemas import AlertOut, WatchlistCreate, WatchlistOut, WatchlistUpdate
from app.services import alerts as alert_engine
from app.services import earnings, market_data, technicals, watchlist_zones
from app.services import news as news_service
from app.services import themes as themes_service
from app.services.quotes import close_state, extended_state, pct_to_level, quote_state

# The entry-discipline columns (0028): patchable individually; an explicit
# null clears one (a zone clears as a pair).
_ZONE_FIELDS = ("zone_low", "zone_high", "invalidation", "next_event", "next_event_date")

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


@router.get("", response_model=list[WatchlistOut])
def list_items(db: Session = Depends(get_db)):
    return list(db.scalars(select(WatchlistItem).order_by(WatchlistItem.ticker)).all())


@router.post("", response_model=WatchlistOut, status_code=201)
def add_item(payload: WatchlistCreate, db: Session = Depends(get_db)):
    exists = db.scalar(select(WatchlistItem).where(WatchlistItem.ticker == payload.ticker))
    if exists:
        raise HTTPException(409, f"{payload.ticker} is already on the watchlist")
    fields = payload.model_dump()
    fields["next_event"] = (fields.get("next_event") or "").strip()
    theme_id = fields.pop("theme_id", None)
    if theme_id is not None:
        # The theme belongs to the ticker (0033): set it on the way in.
        if db.get(Theme, theme_id) is None:
            raise HTTPException(404, "Theme not found")
        themes_service.assign(db, payload.ticker, theme_id)
    item = WatchlistItem(**fields)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.patch("/{item_id}", response_model=WatchlistOut)
def update_item(item_id: int, payload: WatchlistUpdate, db: Session = Depends(get_db)):
    """Partial update. Omitted fields stay unchanged; an explicit null
    target_price clears the target (hence fields_set, not is-None checks)."""
    item = db.get(WatchlistItem, item_id)
    if item is None:
        raise HTTPException(404, "Watchlist item not found")
    if "target_price" in payload.model_fields_set:
        changed = item.target_price != payload.target_price
        item.target_price = payload.target_price
        if changed:
            # A linked bell alert follows the target (no-op without one).
            alert_engine.sync_target(db, item)
    if payload.notes is not None:
        item.notes = payload.notes
    zone_bell = alert_engine.zone_alerts(db, [item]).get(item.id)
    for field in _ZONE_FIELDS:
        if field in payload.model_fields_set:
            value = getattr(payload, field)
            setattr(item, field, (value or "").strip() if field == "next_event" else value)
    if (item.zone_low is None) != (item.zone_high is None):
        # A half-cleared zone is no zone: the pair goes together.
        item.zone_low = item.zone_high = None
    alert_engine.sync_zone(db, zone_bell, item.zone_high)
    db.commit()
    db.refresh(item)
    return item


@router.delete("/{item_id}", status_code=204)
def remove_item(item_id: int, db: Session = Depends(get_db)):
    item = db.get(WatchlistItem, item_id)
    if item is None:
        raise HTTPException(404, "Watchlist item not found")
    alert_engine.disarm_target(db, item.id)  # the bell dies with the item
    db.delete(item)
    db.commit()


@router.post("/{item_id}/alert", response_model=AlertOut)
def arm_target_alert(item_id: int, db: Session = Depends(get_db)):
    """Arm (or re-arm) the "notify me at target" bell for this item. The
    server picks the direction from the live price at arm time."""
    item = db.get(WatchlistItem, item_id)
    if item is None:
        raise HTTPException(404, "Watchlist item not found")
    if item.target_price is None:
        raise HTTPException(409, f"{item.ticker} has no target price to arm")
    alert = alert_engine.arm_target(db, item)
    if alert is None:
        raise HTTPException(
            409,
            f"No live quote for {item.ticker} — can't pick the alert "
            "direction; try again shortly",
        )
    db.commit()
    db.refresh(alert)
    return alert


@router.delete("/{item_id}/alert", status_code=204)
def disarm_target_alert(item_id: int, db: Session = Depends(get_db)):
    """Turn the bell off. Idempotent: no linked alert is a no-op, so a stale
    click (alert already deleted from the Alerts page) never errors."""
    if db.get(WatchlistItem, item_id) is None:
        raise HTTPException(404, "Watchlist item not found")
    alert_engine.disarm_target(db, item_id)
    db.commit()


@router.get("/quotes")
def quotes(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Watchlist rows enriched with live quote + quick technical snapshot."""
    items = list(db.scalars(select(WatchlistItem).order_by(WatchlistItem.ticker)).all())
    if not items:
        return []
    q = market_data.get_quotes([i.ticker for i in items])
    news_material = news_service.material(db, [i.ticker for i in items])
    edates = earnings.next_earnings(db, [i.ticker for i in items])
    bells = {
        a.watchlist_item_id: a
        for a in db.scalars(
            select(Alert).where(Alert.watchlist_item_id.in_([i.id for i in items]))
        )
    }
    zone_bells = alert_engine.zone_alerts(db, items)
    rows = []
    for item in items:
        quote = q.get(item.ticker, {})
        sig = technicals.quick_signals(item.ticker)
        info = market_data.get_info(item.ticker)
        ccy, price, day_pct = quote_state(item.ticker, quote, info)
        last_close, session = close_state(item.ticker, quote, info)
        m = news_material[item.ticker]
        rollup = m["rollup"]
        bell = bells.get(item.id)
        zone_bell = zone_bells.get(item.id)
        rows.append({
            "id": item.id,
            "ticker": item.ticker,
            "name": info.get("shortName") or info.get("longName") or "",
            "currency": ccy,
            "price": price,
            "last_close": last_close,
            "session": session,
            "extended": extended_state(quote),
            "day_change_pct": day_pct,
            "target_price": item.target_price,
            "to_target_pct": pct_to_level(item.target_price, price),
            # The bell: the alert linked to this item's target, if armed.
            "alert_id": bell.id if bell else None,
            "alert_rule": bell.rule if bell else None,
            "alert_triggered_at": bell.triggered_at if bell else None,
            # The same for the buy zone: an alert at its top.
            "zone_alert_id": zone_bell.id if zone_bell else None,
            "zone_alert_triggered_at": zone_bell.triggered_at if zone_bell else None,
            "rsi14": sig["rsi14"],
            "trend": sig["trend"],
            "vs_sma200_pct": sig["vs_sma200_pct"],
            # Next known report date from the earnings-calendar cache
            # (Setting read only — null when unknown).
            "next_earnings": edates.get(item.ticker.upper()),
            "notes": item.notes,
            # The entry discipline as numbers (2026-09-06 review, U12) with
            # its live read against the price: in the zone, how far the
            # zone sits, invalidation breached.
            "zone_low": item.zone_low,
            "zone_high": item.zone_high,
            "invalidation": item.invalidation,
            "next_event": item.next_event,
            "next_event_date": item.next_event_date,
            **watchlist_zones.zone_state(price, item.zone_low, item.zone_high, item.invalidation),
            # Explicit flatten: the response shape is pinned here, not by
            # whatever news.material happens to return.
            "sentiment_label": rollup["label"] if rollup else None,
            "sentiment_avg": rollup["avg_score"] if rollup else None,
            "sentiment_analyzed": rollup["analyzed"] if rollup else 0,
            "latest_news_at": m["latest_news_at"],
            "articles_7d": m["articles_7d"],
            "prev_sentiment_label": m["prev_label"],
            "sentiment_flipped": m["flipped"],
            "latest_brief_at": m["latest_brief_at"],
        })
    return rows
