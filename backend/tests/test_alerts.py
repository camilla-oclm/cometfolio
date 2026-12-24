from app.models import Alert, AlertRule
from app.services import alerts


def make_alert(db, ticker="AAPL", rule=AlertRule.PRICE_ABOVE, threshold=100.0):
    alert = Alert(ticker=ticker, rule=rule, threshold=threshold)
    db.add(alert)
    db.commit()
    return alert


def test_price_above_triggers_once(db_session, stub_market):
    alert = make_alert(db_session, threshold=100)

    stub_market["quotes"]["AAPL"] = {"price": 99.5, "prev_close": 98.0}
    assert alerts.evaluate(db_session) == []
    assert alert.triggered_at is None

    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}
    fired = alerts.evaluate(db_session)
    assert fired == [alert]
    assert alert.triggered_price == 101.0
    assert alert.triggered_at is not None

    # One-shot: still above the level, but already triggered.
    assert alerts.evaluate(db_session) == []


def test_price_below_triggers_at_or_under_threshold(db_session, stub_market):
    alert = make_alert(db_session, rule=AlertRule.PRICE_BELOW, threshold=90)
    stub_market["quotes"]["AAPL"] = {"price": 90.0, "prev_close": 95.0}
    assert alerts.evaluate(db_session) == [alert]
    assert alert.triggered_price == 90.0


def test_day_gain_and_loss_rules(db_session, stub_market):
    gain = make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_GAIN, threshold=5)
    loss = make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_LOSS, threshold=5)

    stub_market["quotes"]["NVDA"] = {"price": 105.9, "prev_close": 100.0}  # +5.9%
    assert alerts.evaluate(db_session) == [gain]

    stub_market["quotes"]["NVDA"] = {"price": 94.0, "prev_close": 100.0}  # -6.0%
    assert alerts.evaluate(db_session) == [loss]


def test_small_move_does_not_fire_day_rules(db_session, stub_market):
    make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_GAIN, threshold=5)
    make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_LOSS, threshold=5)
    stub_market["quotes"]["NVDA"] = {"price": 101.0, "prev_close": 100.0}  # +1%
    assert alerts.evaluate(db_session) == []


def test_missing_data_never_triggers(db_session, stub_market):
    # No quote at all: even "price below 1000" must not fire on a None price.
    make_alert(db_session, rule=AlertRule.PRICE_BELOW, threshold=1000)
    # Price without prev_close: day rules have no day change to compare.
    make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_LOSS, threshold=1)
    stub_market["quotes"]["NVDA"] = {"price": 50.0, "prev_close": None}
    assert alerts.evaluate(db_session) == []


def test_gbp_pence_normalized_before_compare(db_session, stub_market):
    # Threshold is in GBP (what the user sees); Yahoo quotes London in pence.
    alert = make_alert(db_session, ticker="VUSA.L", threshold=90)
    stub_market["info"]["VUSA.L"] = {"currency": "GBp"}
    stub_market["quotes"]["VUSA.L"] = {"price": 9100.0, "prev_close": 9000.0}
    assert alerts.evaluate(db_session) == [alert]
    assert alert.triggered_price == 91.0  # stored in GBP, not pence


def test_rearmed_alert_fires_again(db_session, stub_market):
    alert = make_alert(db_session, threshold=100)
    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}
    assert alerts.evaluate(db_session) == [alert]

    alert.triggered_at = None
    alert.triggered_price = None
    db_session.commit()
    assert alerts.evaluate(db_session) == [alert]


def test_call_linked_alert_does_not_block_a_manual_twin(db_session, stub_market):
    """WP2: an alert watching an advisor call's anchor lives in its own
    namespace (like the watchlist bell) — a manual identical alert may
    coexist, the manual-vs-manual guard stands, and the list rows say
    which alert is which."""
    import pytest
    from fastapi import HTTPException

    from app.routers.alerts import create_alert, list_alerts
    from app.schemas import AlertCreate

    linked = Alert(ticker="NVDA", rule=AlertRule.PRICE_BELOW, threshold=200.0,
                   notes="⚓ advisor buy call", advice_call_id=7)
    db_session.add(linked)
    db_session.commit()

    manual = create_alert(
        AlertCreate(ticker="NVDA", rule=AlertRule.PRICE_BELOW, threshold=200.0), db_session
    )
    assert manual.advice_call_id is None
    rows = {r.id: r for r in list_alerts(db_session)}
    assert rows[linked.id].advice_call_id == 7
    assert rows[manual.id].advice_call_id is None

    with pytest.raises(HTTPException) as exc:
        create_alert(
            AlertCreate(ticker="NVDA", rule=AlertRule.PRICE_BELOW, threshold=200.0),
            db_session,
        )
    assert exc.value.status_code == 409
