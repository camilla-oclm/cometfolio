import httpx
import pytest
from fastapi import HTTPException

from app.models import Alert, AlertRule, Setting
from app.routers.settings import (
    SettingsUpdate,
    discord_test,
    update_settings,
)
from app.services import alerts, notify

WEBHOOK = "https://discord.com/api/webhooks/123/abc"


@pytest.fixture
def sent(monkeypatch):
    """Capture notify.send calls instead of hitting Discord."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "send", lambda url, content: calls.append((url, content)))
    return calls


def configure(db, url=WEBHOOK, enabled=True):
    db.add(Setting(key="discord_webhook_url", value=url))
    if enabled:
        db.add(Setting(key="discord_alerts_enabled", value="1"))
    db.commit()


def make_alert(db, ticker="AAPL", rule=AlertRule.PRICE_ABOVE, threshold=100.0, notes=""):
    alert = Alert(ticker=ticker, rule=rule, threshold=threshold, notes=notes)
    db.add(alert)
    db.commit()
    return alert


def test_evaluate_pushes_fired_alerts(db_session, stub_market, sent):
    configure(db_session)
    make_alert(db_session, threshold=100, notes="earnings play")
    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}

    alerts.evaluate(db_session)

    assert len(sent) == 1
    url, content = sent[0]
    assert url == WEBHOOK
    assert "AAPL" in content
    assert "price above 100.00 USD" in content
    assert "triggered at 101.00 USD" in content
    assert "earnings play" in content

    # One-shot: the next evaluation fires nothing and pushes nothing.
    alerts.evaluate(db_session)
    assert len(sent) == 1


def test_no_push_when_disabled_or_unconfigured(db_session, stub_market, sent):
    make_alert(db_session, threshold=100)
    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}
    alerts.evaluate(db_session)  # nothing configured
    assert sent == []

    # URL stored but the toggle is off: still silent.
    configure(db_session, enabled=False)
    make_alert(db_session, threshold=90)
    alerts.evaluate(db_session)
    assert sent == []


def test_day_rule_message_uses_percent(db_session, stub_market, sent):
    configure(db_session)
    make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_LOSS, threshold=5)
    stub_market["quotes"]["NVDA"] = {"price": 94.0, "prev_close": 100.0}

    alerts.evaluate(db_session)

    (_, content), = sent
    assert "day loss ≥ 5%" in content
    assert "triggered at 94.00 USD" in content


def test_batch_goes_out_as_one_message(db_session, stub_market, sent):
    configure(db_session)
    make_alert(db_session, ticker="AAPL", threshold=100)
    make_alert(db_session, ticker="NVDA", rule=AlertRule.DAY_GAIN, threshold=5)
    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}
    stub_market["quotes"]["NVDA"] = {"price": 106.0, "prev_close": 100.0}

    alerts.evaluate(db_session)

    (_, content), = sent
    assert content.startswith("\U0001f514 Portfolio alerts")
    assert "AAPL" in content and "NVDA" in content


def test_push_failure_never_breaks_evaluation(db_session, stub_market, monkeypatch):
    configure(db_session)

    def boom(url, content):
        raise httpx.ConnectError("no route to Discord")

    monkeypatch.setattr(notify, "send", boom)
    alert = make_alert(db_session, threshold=100)
    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}

    fired = alerts.evaluate(db_session)

    assert fired == [alert]  # trigger stored despite the failed push
    assert alert.triggered_at is not None
    assert notify.last_error is not None


def test_push_error_never_leaks_webhook_url(db_session, stub_market, monkeypatch):
    """A Discord HTTP failure must not surface the webhook URL/token via last_error."""
    configure(db_session)

    def boom(url, content):
        request = httpx.Request("POST", url)
        response = httpx.Response(404, request=request)
        response.raise_for_status()  # httpx embeds the full URL in the message

    monkeypatch.setattr(notify, "send", boom)
    make_alert(db_session, threshold=100)
    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}

    alerts.evaluate(db_session)

    assert notify.last_error is not None
    assert WEBHOOK not in notify.last_error
    assert "abc" not in notify.last_error  # the secret token specifically
    assert "404" in notify.last_error      # the actionable status still shows


def test_discord_test_error_is_sanitized(db_session, monkeypatch):
    """The discord/test 502 detail must not echo the webhook URL either."""
    configure(db_session)

    def boom(url, content):
        request = httpx.Request("POST", url)
        response = httpx.Response(401, request=request)
        response.raise_for_status()

    monkeypatch.setattr(notify, "send", boom)
    with pytest.raises(HTTPException) as exc:
        discord_test(db_session)
    assert exc.value.status_code == 502
    assert WEBHOOK not in exc.value.detail
    assert "401" in exc.value.detail


def test_concurrent_evaluate_fires_and_pushes_once(stub_market, monkeypatch):
    """Two evaluators racing on the same one-shot alert (background loop + a
    polled read endpoint) must stamp and push exactly once, not twice."""
    import threading
    import time

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.database import Base
    from app.services import market_data

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    s0 = Session()
    s0.add(Setting(key="discord_webhook_url", value=WEBHOOK))
    s0.add(Setting(key="discord_alerts_enabled", value="1"))
    s0.add(Alert(ticker="AAPL", rule=AlertRule.PRICE_ABOVE, threshold=100.0))
    s0.commit()
    s0.close()

    stub_market["quotes"]["AAPL"] = {"price": 101.0, "prev_close": 98.0}
    sends: list[str] = []
    monkeypatch.setattr(notify, "send", lambda url, content: sends.append(content))

    real_quotes = market_data.get_quotes

    def slow_quotes(tickers):  # widen the claim window so an unlocked racer overlaps
        time.sleep(0.1)
        return real_quotes(tickers)

    monkeypatch.setattr(market_data, "get_quotes", slow_quotes)

    def worker():
        s = Session()
        try:
            alerts.evaluate(s)
        finally:
            s.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(sends) == 1  # one Discord push despite the race
    check = Session()
    triggered = list(check.scalars(select(Alert).where(Alert.triggered_at.is_not(None))).all())
    check.close()
    assert len(triggered) == 1


def test_settings_roundtrip_hides_url(db_session):
    out = update_settings(
        SettingsUpdate(discord_alerts_enabled=True, discord_webhook_url=WEBHOOK),
        db_session,
    )
    assert out.discord_alerts_enabled is True
    assert out.discord_configured is True
    assert WEBHOOK not in out.model_dump_json()  # the URL is never returned

    # Clearing the URL flips configured back off.
    out = update_settings(SettingsUpdate(discord_webhook_url=""), db_session)
    assert out.discord_configured is False


def test_settings_rejects_non_discord_url(db_session):
    with pytest.raises(HTTPException) as exc:
        update_settings(
            SettingsUpdate(discord_webhook_url="https://example.com/hook"), db_session
        )
    assert exc.value.status_code == 422


def test_discord_test_endpoint(db_session, sent):
    with pytest.raises(HTTPException) as exc:
        discord_test(db_session)
    assert exc.value.status_code == 400  # nothing configured yet

    configure(db_session)
    assert discord_test(db_session) == {"status": "sent"}
    url, content = sent[-1]
    assert url == WEBHOOK and "test message" in content


# ---------- notices (messages that belong to no alert) ----------


def test_notice_is_tried_again_then_given_up(monkeypatch):
    slept, tries = [], []
    monkeypatch.setattr(notify.time, "sleep", slept.append)
    monkeypatch.setattr(notify, "last_push", None)
    monkeypatch.setattr(notify, "last_error", None)

    def flaky(url, content):
        tries.append(content)
        if len(tries) < 3:
            raise httpx.ConnectError(f"no route to {url}")

    monkeypatch.setattr(notify, "send", flaky)
    assert notify.send_notice(WEBHOOK, "hello") is True
    assert tries == ["hello"] * 3 and slept == [30, 120]
    assert notify.last_push is not None and notify.last_error is None

    def down(url, content):
        raise httpx.ConnectError(f"no route to {url}")

    monkeypatch.setattr(notify, "send", down)
    assert notify.send_notice(WEBHOOK, "hello") is False
    assert notify.last_error == "Discord webhook error (ConnectError)"  # never the URL
