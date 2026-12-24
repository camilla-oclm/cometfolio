"""The "notify me at target" bell: alerts linked to watchlist items."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.models import Alert, AlertRule, WatchlistItem
from app.routers.alerts import create_alert
from app.routers.watchlist import (
    arm_target_alert,
    disarm_target_alert,
    quotes,
    remove_item,
    update_item,
)
from app.schemas import AlertCreate, WatchlistUpdate
from app.services import alerts as alert_engine
from app.services import market_data


def make_item(db, ticker="NVDA", target=100.0):
    item = WatchlistItem(ticker=ticker, target_price=target)
    db.add(item)
    db.commit()
    return item


def set_price(stub_market, ticker, price):
    stub_market["quotes"][ticker] = {"price": price, "prev_close": None}


# --- service level ---------------------------------------------------------


def test_arm_picks_above_when_target_over_price(db_session, stub_market):
    item = make_item(db_session, target=120.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = alert_engine.arm_target(db_session, item)
    db_session.commit()
    assert alert.rule == AlertRule.PRICE_ABOVE
    assert alert.threshold == 120.0
    assert alert.watchlist_item_id == item.id
    assert alert.triggered_at is None


def test_arm_picks_below_at_or_under_price(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    assert alert_engine.arm_target(db_session, item).rule == AlertRule.PRICE_BELOW
    # Equality counts as "waiting for a dip" — the alert legitimately fires
    # on the next evaluate; arming at a reached level is an honest trigger.
    item.target_price = 100.0
    assert alert_engine.arm_target(db_session, item).rule == AlertRule.PRICE_BELOW


def test_arm_without_quote_creates_nothing(db_session, stub_market):
    item = make_item(db_session)
    assert alert_engine.arm_target(db_session, item) is None
    assert db_session.query(Alert).count() == 0


def test_rearm_reuses_the_row_and_may_flip_direction(db_session, stub_market):
    item = make_item(db_session, target=95.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = alert_engine.arm_target(db_session, item)
    db_session.commit()
    assert alert.rule == AlertRule.PRICE_BELOW

    set_price(stub_market, "NVDA", 94.0)  # dips through the target
    assert alert_engine.evaluate(db_session) == [alert]
    assert alert.triggered_at is not None

    # Re-arm while under the target: same row, trigger cleared, and the bell
    # now waits for the price to come back UP to the target.
    rearmed = alert_engine.arm_target(db_session, item)
    db_session.commit()
    assert rearmed.id == alert.id
    assert db_session.query(Alert).count() == 1
    assert rearmed.triggered_at is None and rearmed.triggered_price is None
    assert rearmed.rule == AlertRule.PRICE_ABOVE


def test_generic_rearm_endpoint_flips_bell_direction(db_session, stub_market):
    """The Alerts page's generic /rearm on a bell-linked row must re-derive the
    direction from a live quote (like Watchlist arming), not keep the stale side
    and instantly re-fire on the next read."""
    from app.routers.alerts import rearm

    item = make_item(db_session, target=95.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = alert_engine.arm_target(db_session, item)
    db_session.commit()
    assert alert.rule == AlertRule.PRICE_BELOW

    set_price(stub_market, "NVDA", 94.0)  # dips through the target and fires
    assert alert_engine.evaluate(db_session) == [alert]

    # Re-arm via the generic endpoint while still under the target.
    out = rearm(alert.id, db_session)
    assert out.triggered_at is None
    # Direction flipped to wait for recovery — it does NOT re-fire at 94.
    assert out.rule == AlertRule.PRICE_ABOVE
    assert alert_engine.evaluate(db_session) == []


def test_generic_rearm_endpoint_leaves_plain_alert_unchanged(db_session, stub_market):
    """A non-bell alert still just clears its trigger state on re-arm."""
    from app.routers.alerts import rearm

    alert = Alert(ticker="AAPL", rule=AlertRule.PRICE_BELOW, threshold=50.0)
    db_session.add(alert)
    db_session.commit()
    alert.triggered_at = datetime.now(timezone.utc)
    db_session.commit()

    out = rearm(alert.id, db_session)
    assert out.triggered_at is None
    assert out.rule == AlertRule.PRICE_BELOW  # unchanged; no live-price re-derivation


def test_evaluate_fires_linked_alert_like_any_other(db_session, stub_market):
    item = make_item(db_session, target=110.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = alert_engine.arm_target(db_session, item)
    db_session.commit()

    set_price(stub_market, "NVDA", 111.0)
    fired = alert_engine.evaluate(db_session)
    assert fired == [alert]
    assert alert.triggered_price == 111.0
    assert alert.watchlist_item_id == item.id  # link survives the trigger


def test_sync_retunes_threshold_rule_and_rearms(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = alert_engine.arm_target(db_session, item)
    db_session.commit()

    item.target_price = 130.0
    alert_engine.sync_target(db_session, item)
    db_session.commit()
    assert alert.threshold == 130.0
    assert alert.rule == AlertRule.PRICE_ABOVE  # re-derived: now above price
    assert alert.triggered_at is None


def test_sync_without_quote_keeps_direction(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = alert_engine.arm_target(db_session, item)
    db_session.commit()

    stub_market["quotes"].clear()  # quote outage at edit time
    item.target_price = 130.0
    alert_engine.sync_target(db_session, item)
    db_session.commit()
    assert alert.threshold == 130.0
    assert alert.rule == AlertRule.PRICE_BELOW  # old side kept, never guessed


def test_sync_clear_target_deletes_the_bell(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    alert_engine.arm_target(db_session, item)
    db_session.commit()

    item.target_price = None
    alert_engine.sync_target(db_session, item)
    db_session.commit()
    assert db_session.query(Alert).count() == 0


def test_sync_without_bell_never_fetches_a_quote(db_session, monkeypatch):
    item = make_item(db_session, target=90.0)

    def boom(tickers):
        raise AssertionError("quote fetch should not happen")

    monkeypatch.setattr(market_data, "get_quotes", boom)
    alert_engine.sync_target(db_session, item)  # no bell -> instant no-op


def test_disarm_is_idempotent(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    alert_engine.arm_target(db_session, item)
    db_session.commit()

    alert_engine.disarm_target(db_session, item.id)
    db_session.commit()
    assert db_session.query(Alert).count() == 0
    alert_engine.disarm_target(db_session, item.id)  # second call: no-op
    db_session.commit()


# --- router level ----------------------------------------------------------


def test_arm_endpoint_404_and_409s(db_session, stub_market):
    with pytest.raises(HTTPException) as exc:
        arm_target_alert(999, db_session)
    assert exc.value.status_code == 404

    item = make_item(db_session, target=None)
    with pytest.raises(HTTPException) as exc:  # no target to arm
        arm_target_alert(item.id, db_session)
    assert exc.value.status_code == 409

    item.target_price = 100.0
    db_session.commit()
    with pytest.raises(HTTPException) as exc:  # no live quote
        arm_target_alert(item.id, db_session)
    assert exc.value.status_code == 409
    assert db_session.query(Alert).count() == 0


def test_manual_twin_coexists_both_ways(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    linked = arm_target_alert(item.id, db_session)
    assert linked.watchlist_item_id == item.id

    # A manual identical alert is not blocked by the linked one...
    manual = create_alert(
        AlertCreate(ticker="NVDA", rule=AlertRule.PRICE_BELOW, threshold=90.0),
        db_session,
    )
    assert manual.watchlist_item_id is None
    assert db_session.query(Alert).count() == 2

    # ...but a second manual twin still is (guard unchanged for manuals).
    with pytest.raises(HTTPException) as exc:
        create_alert(
            AlertCreate(ticker="NVDA", rule=AlertRule.PRICE_BELOW, threshold=90.0),
            db_session,
        )
    assert exc.value.status_code == 409


def test_update_item_skips_quotes_when_not_needed(db_session, monkeypatch):
    item = make_item(db_session, target=90.0)

    def boom(tickers):
        raise AssertionError("quote fetch should not happen")

    monkeypatch.setattr(market_data, "get_quotes", boom)
    update_item(item.id, WatchlistUpdate(target_price=90.0), db_session)  # unchanged
    update_item(item.id, WatchlistUpdate(notes="hi"), db_session)  # notes only


def test_update_item_retunes_and_clears_the_bell(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    alert = arm_target_alert(item.id, db_session)

    update_item(item.id, WatchlistUpdate(target_price=130.0), db_session)
    assert alert.threshold == 130.0
    assert alert.rule == AlertRule.PRICE_ABOVE

    update_item(item.id, WatchlistUpdate(target_price=None), db_session)
    assert db_session.query(Alert).count() == 0


def test_remove_item_deletes_linked_alert_only(db_session, stub_market):
    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    arm_target_alert(item.id, db_session)
    manual = create_alert(
        AlertCreate(ticker="NVDA", rule=AlertRule.PRICE_ABOVE, threshold=150.0),
        db_session,
    )

    remove_item(item.id, db_session)
    assert [a.id for a in db_session.query(Alert).all()] == [manual.id]


def test_disarm_endpoint_idempotent_and_404(db_session, stub_market):
    with pytest.raises(HTTPException) as exc:
        disarm_target_alert(999, db_session)
    assert exc.value.status_code == 404

    item = make_item(db_session, target=90.0)
    set_price(stub_market, "NVDA", 100.0)
    arm_target_alert(item.id, db_session)
    disarm_target_alert(item.id, db_session)
    assert db_session.query(Alert).count() == 0
    disarm_target_alert(item.id, db_session)  # stale click after external delete


def test_quotes_rows_carry_bell_fields(db_session, stub_market, stub_signals):
    armed = make_item(db_session, ticker="NVDA", target=90.0)
    make_item(db_session, ticker="AMD", target=50.0)
    set_price(stub_market, "NVDA", 100.0)
    arm_target_alert(armed.id, db_session)

    rows = {r["ticker"]: r for r in quotes(db_session)}
    assert rows["NVDA"]["alert_id"] is not None
    assert rows["NVDA"]["alert_rule"] == AlertRule.PRICE_BELOW
    assert rows["NVDA"]["alert_triggered_at"] is None
    assert rows["AMD"]["alert_id"] is None
    assert rows["AMD"]["alert_rule"] is None
    assert rows["AMD"]["alert_triggered_at"] is None
