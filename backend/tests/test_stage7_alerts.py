"""Stage 7 (alerts): repeat day-move alerts, "regular session only", alerts
measured from the average cost, the earnings reminder, and the migration that
adds the columns. Every ticker here is made up."""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.database import Base, SessionLocal
from app.main import app
from app.models import Alert, AlertRule, Setting, Transaction, TxType
from app.services import alerts as alert_engine
from app.services import earnings, maintenance, notify

client = TestClient(app)
BACKEND = Path(__file__).resolve().parent.parent
WEBHOOK = "https://discord.com/api/webhooks/123/abc"

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
TOMORROW = TODAY + timedelta(days=1)


def utc_at(day: date, hour: int = 12) -> datetime:
    """A naive-UTC stamp that falls on `day` on the local clock too."""
    return datetime(day.year, day.month, day.day, hour, 0)


def make(db, ticker="AAA", rule=AlertRule.DAY_GAIN, threshold=5.0, **kw):
    alert = Alert(ticker=ticker, rule=rule, threshold=threshold, **kw)
    db.add(alert)
    db.commit()
    return alert


def buy(db, ticker="AAA", qty=10.0, price=100.0, day=None):
    db.add(
        Transaction(
            ticker=ticker, type=TxType.BUY, quantity=qty, price=price,
            date=day or date(2026, 1, 5),
        )
    )
    db.commit()


@pytest.fixture
def sent(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "send", lambda url, content: calls.append((url, content)))
    return calls


@pytest.fixture
def app_db():
    """A session on the app's own (per-test) database: the push worker stamps
    pushed_at there, from its own thread, so push tests need this one."""
    with SessionLocal() as db:
        yield db


def configure_discord(db, enabled=True):
    db.add(Setting(key="discord_webhook_url", value=WEBHOOK))
    if enabled:
        db.add(Setting(key="discord_alerts_enabled", value="1"))
    db.commit()


# ---------------------------------------------------------------- repeat (4.2)


def quote(price, prev=100.0, session="regular", session_date=None, close=None):
    q = {"price": price, "prev_close": prev, "session": session, "close": close}
    if session_date is not None:
        q["session_date"] = session_date.isoformat() if hasattr(session_date, "isoformat") else session_date
    return q


def test_repeat_fires_once_per_session_then_again_next_session(db_session, stub_market):
    alert = make(db_session, repeat=True)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    assert alert_engine.evaluate(db_session) == [alert]
    assert alert.triggered_session == YESTERDAY
    first_at = alert.triggered_at

    # Same session, still above: silent. A weekend (Friday's move) is the same case.
    assert alert_engine.evaluate(db_session) == []
    assert alert.triggered_at == first_at

    # The next session's first print: fires again, trigger fields overwritten.
    alert.seen_at = datetime.now(timezone.utc).replace(tzinfo=None)
    alert.pushed_at = alert.triggered_at
    alert.push_attempts = 2
    db_session.commit()
    stub_market["quotes"]["AAA"] = quote(107.0, session_date=TODAY)
    assert alert_engine.evaluate(db_session) == [alert]
    assert alert.triggered_session == TODAY
    assert alert.triggered_price == 107.0
    assert alert.triggered_at > first_at
    assert alert.seen_at is None
    assert alert.pushed_at is None
    # Pushed (or not) like a new trigger: with Discord off no attempt was made.
    assert alert.push_attempts == 0


def test_repeat_next_session_without_the_condition_stays_fired(db_session, stub_market):
    alert = make(db_session, repeat=True)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    alert_engine.evaluate(db_session)
    stub_market["quotes"]["AAA"] = quote(101.0, session_date=TODAY)
    assert alert_engine.evaluate(db_session) == []
    assert alert.triggered_at is not None
    assert alert.triggered_session == YESTERDAY


def test_non_repeat_alert_is_still_one_shot(db_session, stub_market):
    alert = make(db_session)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    assert alert_engine.evaluate(db_session) == [alert]
    stub_market["quotes"]["AAA"] = quote(110.0, session_date=TODAY)
    assert alert_engine.evaluate(db_session) == []


def test_repeat_quote_without_session_date_uses_the_local_day(db_session, stub_market):
    alert = make(db_session, repeat=True)
    stub_market["quotes"]["AAA"] = {"price": 106.0, "prev_close": 100.0}  # no session keys
    assert alert_engine.evaluate(db_session) == [alert]
    assert alert.triggered_session is None  # unknown: the stamp's local day is used
    assert alert_engine.evaluate(db_session) == []  # same local day

    alert.triggered_at = utc_at(YESTERDAY)  # fired a day ago
    db_session.commit()
    assert alert_engine.evaluate(db_session) == [alert]


def test_repeat_fired_before_the_switch_uses_the_local_day_of_the_stamp(db_session, stub_market):
    # Fired as a one-shot yesterday (no triggered_session), repeat switched on since.
    alert = make(db_session, repeat=True, triggered_at=utc_at(YESTERDAY), triggered_price=106.0)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    assert alert_engine.evaluate(db_session) == []  # that session is the one it fired in
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=TODAY)
    assert alert_engine.evaluate(db_session) == [alert]


def test_rearm_makes_a_repeat_alert_eligible_at_once_even_in_the_same_session(stub_market):
    with SessionLocal() as db:
        alert_id = make(db, repeat=True).id
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=TODAY)
    with SessionLocal() as db:
        assert [a.id for a in alert_engine.evaluate(db)] == [alert_id]
        assert alert_engine.evaluate(db) == []
    res = client.post(f"/api/alerts/{alert_id}/rearm")
    assert res.status_code == 200 and res.json()["repeat"] is True
    with SessionLocal() as db:
        assert db.get(Alert, alert_id).triggered_session is None
        assert [a.id for a in alert_engine.evaluate(db)] == [alert_id]


def test_two_concurrent_callers_cannot_fire_a_repeat_alert_twice(stub_market):
    import threading

    with SessionLocal() as db:
        make(db, repeat=True)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=TODAY)
    results: list[int] = []

    def run():
        with SessionLocal() as db:
            results.append(len(alert_engine.evaluate(db)))

    threads = [threading.Thread(target=run) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [0, 0, 0, 0, 0, 1]


def test_repeat_refire_is_pushed_like_a_new_trigger(app_db, stub_market, sent):
    configure_discord(app_db)
    alert = make(app_db, repeat=True)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    alert_engine.evaluate(app_db)
    app_db.refresh(alert)
    assert len(sent) == 1 and alert.pushed_at is not None and alert.push_attempts == 1
    stub_market["quotes"]["AAA"] = quote(108.0, session_date=TODAY)
    alert_engine.evaluate(app_db)
    app_db.refresh(alert)
    assert len(sent) == 2
    assert alert.push_attempts == 1  # counted afresh for the new trigger
    assert alert.pushed_at is not None


def test_a_stamp_for_the_old_trigger_does_not_mark_the_refire_pushed(db_session, stub_market):
    alert = make(db_session, repeat=True)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    alert_engine.evaluate(db_session)
    old_trigger = alert.triggered_at
    stub_market["quotes"]["AAA"] = quote(108.0, session_date=TODAY)
    alert_engine.evaluate(db_session)
    notify._write_stamps(db_session, {alert.id: (old_trigger, datetime.now(timezone.utc))})
    db_session.refresh(alert)
    assert alert.pushed_at is None


def test_failed_repeat_push_is_retried_by_the_check(app_db, stub_market, monkeypatch):
    configure_discord(app_db)
    alert = make(app_db, repeat=True)
    calls = []

    def flaky(url, content):
        calls.append(content)
        if len(calls) == 2:  # the refire's first POST fails
            raise RuntimeError("down")

    monkeypatch.setattr(notify, "send", flaky)
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=YESTERDAY)
    alert_engine.evaluate(app_db)
    stub_market["quotes"]["AAA"] = quote(108.0, session_date=TODAY)
    alert_engine.evaluate(app_db)
    app_db.refresh(alert)
    assert alert.pushed_at is None and alert.push_attempts == 1
    assert notify.retry_unpushed(app_db) == [alert.id]
    app_db.refresh(alert)
    assert alert.pushed_at is not None and "(delayed)" in calls[-1]


# ------------------------------------------------------ session only (4.3)


def test_post_market_print_fires_an_ordinary_alert_not_a_session_only_one(db_session, stub_market):
    ordinary = make(db_session, rule=AlertRule.PRICE_ABOVE, threshold=110)
    strict = make(db_session, rule=AlertRule.PRICE_ABOVE, threshold=110, session_only=True)
    stub_market["quotes"]["AAA"] = quote(111.0, session="post", close=105.0)
    assert alert_engine.evaluate(db_session) == [ordinary]
    assert strict.triggered_at is None


def test_pre_market_print_never_fires_a_session_only_day_move(db_session, stub_market):
    strict = make(db_session, session_only=True)
    stub_market["quotes"]["AAA"] = quote(108.0, session="pre", close=100.0)
    assert alert_engine.evaluate(db_session) == []
    assert strict.triggered_at is None


def test_weekend_stale_print_does_not_fire_a_session_only_price_alert(db_session, stub_market):
    strict = make(db_session, rule=AlertRule.PRICE_ABOVE, threshold=110, session_only=True)
    ordinary = make(db_session, rule=AlertRule.PRICE_ABOVE, threshold=110)
    # Friday's after-hours print crossed the level; the official close did not.
    stub_market["quotes"]["AAA"] = quote(112.0, session="closed", close=108.0)
    assert alert_engine.evaluate(db_session) == [ordinary]
    assert strict.triggered_at is None


def test_closed_session_close_that_crossed_fires_a_session_only_alert(db_session, stub_market):
    strict = make(db_session, rule=AlertRule.PRICE_ABOVE, threshold=110, session_only=True)
    stub_market["quotes"]["AAA"] = quote(109.0, session="closed", close=111.0)
    assert alert_engine.evaluate(db_session) == [strict]
    assert strict.triggered_price == 111.0  # the close, not the stale print


def test_closed_session_day_move_is_measured_to_the_close(db_session, stub_market):
    gain = make(db_session, session_only=True)  # +5%
    stub_market["quotes"]["AAA"] = quote(112.0, session="closed", close=103.0)  # print +12%, close +3%
    assert alert_engine.evaluate(db_session) == []
    stub_market["quotes"]["AAA"] = quote(112.0, session="closed", close=106.0)
    assert alert_engine.evaluate(db_session) == [gain]


def test_closed_session_without_a_close_never_fires_a_session_only_alert(db_session, stub_market):
    make(db_session, session_only=True)
    stub_market["quotes"]["AAA"] = quote(112.0, session="closed", close=None)
    assert alert_engine.evaluate(db_session) == []


def test_regular_session_fires_a_session_only_alert_as_usual(db_session, stub_market):
    strict = make(db_session, rule=AlertRule.PRICE_BELOW, threshold=90, session_only=True)
    stub_market["quotes"]["AAA"] = quote(89.0, session="regular", close=95.0)
    assert alert_engine.evaluate(db_session) == [strict]
    assert strict.triggered_price == 89.0


def test_no_session_info_judges_a_session_only_alert_like_an_ordinary_one(db_session, stub_market):
    strict = make(db_session, session_only=True)
    stub_market["quotes"]["AAA"] = {"price": 106.0, "prev_close": 100.0}
    assert alert_engine.evaluate(db_session) == [strict]


# ------------------------------------------------------------ from cost (4.4)


def test_cost_above_and_below_follow_the_average_cost(db_session, stub_market):
    buy(db_session, price=100.0)
    above = make(db_session, rule=AlertRule.COST_ABOVE, threshold=20)  # 120
    below = make(db_session, rule=AlertRule.COST_BELOW, threshold=20)  # 80
    stub_market["quotes"]["AAA"] = quote(119.9)
    assert alert_engine.evaluate(db_session) == []
    stub_market["quotes"]["AAA"] = quote(120.0)
    assert alert_engine.evaluate(db_session) == [above]
    stub_market["quotes"]["AAA"] = quote(80.0)
    assert alert_engine.evaluate(db_session) == [below]


def test_a_later_buy_moves_the_trigger_price(db_session, stub_market):
    buy(db_session, price=100.0)
    alert = make(db_session, rule=AlertRule.COST_ABOVE, threshold=10)  # 110
    buy(db_session, qty=10.0, price=120.0, day=date(2026, 2, 1))  # avg 110 -> 121
    stub_market["quotes"]["AAA"] = quote(115.0)
    assert alert_engine.evaluate(db_session) == []
    stub_market["quotes"]["AAA"] = quote(122.0)
    assert alert_engine.evaluate(db_session) == [alert]


def test_cost_alert_on_a_ticker_no_longer_held_stays_armed(db_session, stub_market):
    alert = make(db_session, rule=AlertRule.COST_BELOW, threshold=20)
    stub_market["quotes"]["AAA"] = quote(1.0)
    assert alert_engine.evaluate(db_session) == []
    assert alert.triggered_at is None


def test_cost_alert_without_a_price_never_fires(db_session, stub_market):
    buy(db_session)
    make(db_session, rule=AlertRule.COST_BELOW, threshold=20)
    stub_market["quotes"]["AAA"] = {"price": None, "prev_close": None}
    assert alert_engine.evaluate(db_session) == []


def test_cost_alert_can_be_session_only(db_session, stub_market):
    buy(db_session)
    alert = make(db_session, rule=AlertRule.COST_ABOVE, threshold=10, session_only=True)
    stub_market["quotes"]["AAA"] = quote(115.0, session="post", close=105.0)
    assert alert_engine.evaluate(db_session) == []
    stub_market["quotes"]["AAA"] = quote(112.0, session="regular", close=105.0)
    assert alert_engine.evaluate(db_session) == [alert]


def test_transactions_are_replayed_once_per_evaluate_and_only_for_cost_alerts(
    db_session, stub_market, monkeypatch
):
    from app.services import portfolio

    buy(db_session, "AAA")
    buy(db_session, "BBB")
    calls = []
    real = portfolio.replay
    monkeypatch.setattr(portfolio, "replay", lambda txs: calls.append(1) or real(txs))

    make(db_session, rule=AlertRule.PRICE_ABOVE, threshold=500)
    alert_engine.evaluate(db_session)
    assert calls == []  # no cost alert among the candidates

    make(db_session, "AAA", rule=AlertRule.COST_ABOVE, threshold=50)
    make(db_session, "BBB", rule=AlertRule.COST_BELOW, threshold=50)
    alert_engine.evaluate(db_session)
    assert calls == [1]


def test_discord_wording_for_the_cost_rules(db_session, stub_market, sent):
    configure_discord(db_session)
    buy(db_session)
    make(db_session, rule=AlertRule.COST_ABOVE, threshold=20)
    stub_market["quotes"]["AAA"] = quote(125.0)
    alert_engine.evaluate(db_session)
    assert "20% above your cost" in sent[0][1]
    assert "triggered at 125.00 USD" in sent[0][1]


# ---------------------------------------------------------- endpoints (4.4, 4.6)


def post(body):
    return client.post("/api/alerts", json=body)


def test_old_payload_gets_todays_behaviour_and_the_new_fields_default_off():
    res = post({"ticker": "aaa", "rule": "PRICE_ABOVE", "threshold": 100, "notes": "x"})
    assert res.status_code == 201
    body = res.json()
    assert body["repeat"] is False and body["session_only"] is False
    assert body["ticker"] == "AAA" and body["notes"] == "x"


def test_create_with_the_switches():
    res = post({"ticker": "AAA", "rule": "DAY_LOSS", "threshold": 4, "repeat": True, "session_only": True})
    assert res.status_code == 201
    assert res.json()["repeat"] is True and res.json()["session_only"] is True


@pytest.mark.parametrize("rule", ["PRICE_ABOVE", "PRICE_BELOW", "COST_ABOVE", "COST_BELOW"])
def test_repeat_is_refused_on_other_rules(rule):
    with SessionLocal() as db:
        buy(db)
    res = post({"ticker": "AAA", "rule": rule, "threshold": 10, "repeat": True})
    assert res.status_code == 422


def test_cost_alert_on_a_ticker_not_held_is_refused_with_a_plain_message():
    res = post({"ticker": "ZZZ", "rule": "COST_ABOVE", "threshold": 10})
    assert res.status_code == 422
    assert "don't hold ZZZ" in res.json()["detail"]


def test_cost_alert_is_created_for_a_held_ticker_and_below_must_be_under_100():
    with SessionLocal() as db:
        buy(db)
    assert post({"ticker": "AAA", "rule": "COST_ABOVE", "threshold": 250}).status_code == 201
    assert post({"ticker": "AAA", "rule": "COST_BELOW", "threshold": 100}).status_code == 422
    assert post({"ticker": "AAA", "rule": "COST_BELOW", "threshold": 99}).status_code == 201


def test_duplicate_check_counts_the_switches_and_fired_repeat_alerts():
    body = {"ticker": "AAA", "rule": "DAY_GAIN", "threshold": 5, "repeat": True}
    assert post(body).status_code == 201
    assert post(body).status_code == 409
    assert post({**body, "repeat": False}).status_code == 201
    with SessionLocal() as db:  # the repeat one fires: still a duplicate
        a = db.query(Alert).filter(Alert.repeat.is_(True)).one()
        a.triggered_at = utc_at(YESTERDAY)
        db.commit()
    assert post(body).status_code == 409


def test_patch_switches():
    alert_id = post({"ticker": "AAA", "rule": "DAY_GAIN", "threshold": 5}).json()["id"]
    res = client.patch(f"/api/alerts/{alert_id}", json={"repeat": True, "session_only": True})
    assert res.status_code == 200
    assert res.json()["repeat"] is True and res.json()["session_only"] is True
    res = client.patch(f"/api/alerts/{alert_id}", json={"repeat": False})
    assert res.json()["repeat"] is False and res.json()["session_only"] is True


def test_patch_errors():
    assert client.patch("/api/alerts/999", json={"repeat": True}).status_code == 404
    price_id = post({"ticker": "AAA", "rule": "PRICE_ABOVE", "threshold": 5}).json()["id"]
    assert client.patch(f"/api/alerts/{price_id}", json={"repeat": True}).status_code == 422
    assert client.patch(f"/api/alerts/{price_id}", json={"session_only": True}).status_code == 200
    with SessionLocal() as db:
        bell = make(db, rule=AlertRule.PRICE_ABOVE, threshold=9, watchlist_item_id=3)
        call = make(db, rule=AlertRule.PRICE_BELOW, threshold=9, advice_call_id=4)
        bell_id, call_id = bell.id, call.id
    assert client.patch(f"/api/alerts/{bell_id}", json={"session_only": True}).status_code == 409
    assert client.patch(f"/api/alerts/{call_id}", json={"session_only": True}).status_code == 409


def test_list_gives_a_cost_alert_its_trigger_and_distance(stub_market):
    with SessionLocal() as db:
        buy(db, price=100.0)
        buy(db, "GONE", price=50.0)
    stub_market["quotes"]["AAA"] = quote(100.0)
    stub_market["quotes"]["GONE"] = quote(50.0)
    post({"ticker": "AAA", "rule": "COST_ABOVE", "threshold": 20})
    post({"ticker": "GONE", "rule": "COST_BELOW", "threshold": 10})
    with SessionLocal() as db:  # GONE is sold out
        db.add(Transaction(ticker="GONE", type=TxType.SELL, quantity=10, price=50, date=date(2026, 2, 1)))
        db.commit()
    rows = {r["ticker"]: r for r in client.get("/api/alerts").json()}
    a = rows["AAA"]
    assert a["held"] is True and a["avg_cost"] == 100.0
    assert a["trigger_price"] == pytest.approx(120.0)
    assert a["to_trigger_pct"] == pytest.approx(20.0)
    g = rows["GONE"]
    assert g["held"] is False and g["avg_cost"] is None
    assert g["trigger_price"] is None and g["to_trigger_pct"] is None
    # An ordinary alert row says nothing about holdings.
    post({"ticker": "AAA", "rule": "PRICE_ABOVE", "threshold": 130})
    price_row = next(r for r in client.get("/api/alerts").json() if r["rule"] == "PRICE_ABOVE")
    assert price_row["held"] is None and price_row["trigger_price"] is None


def test_summary_counts_a_fired_repeat_alert_as_fired_until_seen(stub_market):
    stub_market["quotes"]["AAA"] = quote(106.0, session_date=TODAY)
    post({"ticker": "AAA", "rule": "DAY_GAIN", "threshold": 5, "repeat": True})
    s = client.get("/api/alerts/summary").json()
    assert (s["armed"], s["triggered"], s["unseen"]) == (0, 1, 1)
    client.post("/api/alerts/seen")
    assert client.get("/api/alerts/summary").json()["unseen"] == 0
    stub_market["quotes"]["AAA"] = quote(107.0, session_date=TOMORROW)  # next session
    s = client.get("/api/alerts/summary").json()
    assert s["unseen"] == 1  # the badge comes back with the new trigger


# ------------------------------------------------------- earnings reminder (4.5)


def now_at(hour, day=TODAY, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute)


def set_calendar(db, events):
    db.add(Setting(key="earnings_calendar", value=json.dumps({"events": events})))
    db.commit()


def enable_reminder(db, on=True):
    if on:
        db.add(Setting(key="earnings_reminder_enabled", value="1"))
    db.commit()


def record(db):
    row = db.get(Setting, "earnings_reminders_sent")
    return json.loads(row.value) if row else {}


@pytest.fixture
def rig(db_session):
    configure_discord(db_session)
    enable_reminder(db_session)
    buy(db_session, "AAA")
    buy(db_session, "BBB")
    return db_session


def test_reminder_sends_once_and_only_once(rig, sent):
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(rig, now_at(9)) == ["AAA"]
    assert len(sent) == 1 and sent[0][0] == WEBHOOK
    assert sent[0][1] == "📅 Earnings tomorrow: AAA"
    assert earnings.send_reminders(rig, now_at(9, minute=15)) == []
    assert earnings.send_reminders(rig, now_at(17)) == []
    assert len(sent) == 1
    assert record(rig) == {TOMORROW.isoformat(): ["AAA"]}


def test_reminder_waits_for_nine_local(rig, sent):
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(rig, now_at(8, minute=45)) == []
    assert sent == []
    assert earnings.send_reminders(rig, now_at(9)) == ["AAA"]


def test_reminder_off_when_the_setting_or_discord_is_off(db_session, sent):
    buy(db_session, "AAA")
    configure_discord(db_session)
    set_calendar(db_session, {"AAA": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(db_session, now_at(10)) == []  # setting off
    enable_reminder(db_session)
    db_session.get(Setting, "discord_alerts_enabled").value = ""
    db_session.commit()
    assert earnings.send_reminders(db_session, now_at(10)) == []  # Discord off
    assert sent == []


def test_reminder_with_no_webhook_sends_nothing(db_session, sent):
    buy(db_session, "AAA")
    db_session.add(Setting(key="discord_alerts_enabled", value="1"))
    enable_reminder(db_session)
    set_calendar(db_session, {"AAA": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(db_session, now_at(10)) == []
    assert sent == []


def test_two_holdings_go_in_one_message(rig, sent):
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()], "BBB": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(rig, now_at(9)) == ["AAA", "BBB"]
    assert len(sent) == 1
    assert sent[0][1] == "📅 Earnings tomorrow: AAA, BBB"


def test_failed_post_is_retried_later_that_day_then_recorded(rig, monkeypatch):
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()]})
    calls = []

    def send(url, content):
        calls.append(content)
        if len(calls) == 1:
            raise RuntimeError(f"boom {url}")

    monkeypatch.setattr(notify, "send", send)
    assert earnings.send_reminders(rig, now_at(9)) == []
    assert record(rig) == {}
    assert earnings.send_reminders(rig, now_at(9, minute=15)) == ["AAA"]
    assert record(rig) == {TOMORROW.isoformat(): ["AAA"]}
    assert earnings.send_reminders(rig, now_at(9, minute=30)) == []
    assert len(calls) == 2
    # The next day the report is today: nothing, however the record stands.
    assert earnings.send_reminders(rig, now_at(9, day=TOMORROW)) == []
    assert len(calls) == 2


def test_failed_post_never_logs_the_webhook(rig, monkeypatch, caplog):
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()]})

    def send(url, content):
        raise RuntimeError(f"failed {url}")

    monkeypatch.setattr(notify, "send", send)
    with caplog.at_level("DEBUG"):
        earnings.send_reminders(rig, now_at(9))
    assert "abc" not in caplog.text and "webhooks" not in caplog.text


def test_nothing_for_a_report_today_past_or_two_days_out(rig, sent):
    set_calendar(
        rig,
        {
            "AAA": [TODAY.isoformat(), YESTERDAY.isoformat()],
            "BBB": [(TODAY + timedelta(days=2)).isoformat()],
        },
    )
    assert earnings.send_reminders(rig, now_at(10)) == []
    assert sent == []


def test_nothing_for_a_ticker_no_longer_held(rig, sent):
    rig.add(Transaction(ticker="AAA", type=TxType.SELL, quantity=10, price=1, date=date(2026, 2, 1)))
    rig.commit()
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()], "BBB": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(rig, now_at(9)) == ["BBB"]
    assert sent[0][1] == "📅 Earnings tomorrow: BBB"


def test_the_record_is_pruned_of_past_dates(rig, sent):
    rig.add(
        Setting(
            key="earnings_reminders_sent",
            value=json.dumps({YESTERDAY.isoformat(): ["AAA"], TOMORROW.isoformat(): ["BBB"]}),
        )
    )
    rig.commit()
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()], "BBB": [TOMORROW.isoformat()]})
    assert earnings.send_reminders(rig, now_at(9)) == ["AAA"]  # BBB was already sent
    assert record(rig) == {TOMORROW.isoformat(): ["AAA", "BBB"]}
    # Pruned even when there is nothing to send.
    later = TOMORROW + timedelta(days=3)
    assert earnings.send_reminders(rig, now_at(9, day=later)) == []
    assert record(rig) == {}


def test_reminder_never_touches_the_network(rig, sent, monkeypatch):
    set_calendar(rig, {"AAA": [TOMORROW.isoformat()]})

    def boom(*a, **k):
        raise AssertionError("fetched")

    monkeypatch.setattr(earnings, "ensure_fresh", boom)
    monkeypatch.setattr(earnings, "_refresh", boom)
    assert earnings.send_reminders(rig, now_at(9)) == ["AAA"]


def test_check_alerts_runs_the_reminder_and_never_raises(monkeypatch):
    seen = []
    monkeypatch.setattr(earnings, "send_reminders", lambda db, now=None: seen.append(1) or [])
    maintenance.check_alerts()
    assert seen == [1]

    def boom(db, now=None):
        raise RuntimeError("x")

    monkeypatch.setattr(earnings, "send_reminders", boom)
    maintenance.check_alerts()  # no exception


def test_settings_switch_in_and_out():
    assert client.get("/api/settings").json()["earnings_reminder_enabled"] is False
    res = client.put("/api/settings", json={"earnings_reminder_enabled": True})
    assert res.status_code == 200
    assert client.get("/api/settings").json()["earnings_reminder_enabled"] is True
    client.put("/api/settings", json={"earnings_reminder_enabled": False})
    assert client.get("/api/settings").json()["earnings_reminder_enabled"] is False


# ---------------------------------------------------------------- migration (4.1)


