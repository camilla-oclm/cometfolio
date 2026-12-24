"""The central Alpha Vantage gate: budget accounting, reserve, notices."""
import json
from datetime import date

import pytest

from app.models import Setting
from app.services import alphavantage as av


@pytest.fixture
def http_stub(monkeypatch):
    monkeypatch.setattr(av, "MIN_CALL_INTERVAL_SECONDS", 0.0)  # no pacing waits in tests
    state = {"calls": 0, "body": "data"}

    class Resp:
        def __init__(self):
            self.text = state["body"]

        def raise_for_status(self):
            pass

    def fake_get(url, params=None, timeout=None):
        state["calls"] += 1
        state["params"] = params
        return Resp()

    monkeypatch.setattr(av.httpx, "get", fake_get)
    return state


def key(db):
    db.add(Setting(key="alphavantage_api_key", value="k"))
    db.commit()


def test_no_key_is_a_silent_none(db_session, http_stub):
    assert av.get(db_session, {"function": "X"}, purpose="t") is None
    assert http_stub["calls"] == 0


def test_budget_counts_and_reserve_holds(db_session, http_stub):
    key(db_session)
    # Enrichment can spend everything except the reserved calendar call.
    for _ in range(av.DAILY_BUDGET - av.CALENDAR_RESERVE):
        assert av.get(db_session, {"function": "X"}, purpose="t") == "data"
    assert av.get(db_session, {"function": "X"}, purpose="t") is None  # refused
    # The reserved call still goes through for the calendar.
    assert (
        av.get(db_session, {"function": "CAL"}, purpose="cal", use_reserve=True)
        == "data"
    )
    assert av.get(  # and now the whole budget is truly gone
        db_session, {"function": "CAL"}, purpose="cal", use_reserve=True
    ) is None
    assert http_stub["calls"] == av.DAILY_BUDGET
    assert http_stub["params"]["apikey"] == "k"


def test_stale_budget_day_resets(db_session, http_stub):
    key(db_session)
    db_session.add(Setting(
        key=av.BUDGET_KEY,
        value=json.dumps({"day": "2000-01-01", "used": 99, "exhausted": True}),
    ))
    db_session.commit()
    assert av.remaining(db_session) == av.DAILY_BUDGET - av.CALENDAR_RESERVE
    assert av.get(db_session, {"function": "X"}, purpose="t") == "data"


def test_daily_cap_notice_exhausts_the_day(db_session, http_stub):
    key(db_session)
    http_stub["body"] = json.dumps(
        {"Information": "You have exceeded the rate limit of 25 requests per day"}
    )
    assert av.get(db_session, {"function": "X"}, purpose="t") is None
    assert av.budget_state(db_session)["exhausted"] is True
    assert av.remaining(db_session, use_reserve=True) == 0


def test_pacing_notice_does_not_exhaust(db_session, http_stub):
    """AV's burst notice ("spread requests out, 1 per second") is transient
    — it must not kill the day's remaining budget (the 2026-08-14 EBAY
    incident: call two of the day marked all 23 leftovers exhausted)."""
    key(db_session)
    http_stub["body"] = json.dumps({
        "Information": "Please consider spreading out your free API "
        "requests more sparingly (1 request per second)."
    })
    assert av.get(db_session, {"function": "X"}, purpose="t") is None
    assert av.budget_state(db_session)["exhausted"] is False
    http_stub["body"] = "data"
    assert av.get(db_session, {"function": "X"}, purpose="t") == "data"


def test_calls_are_paced(db_session, http_stub, monkeypatch):
    key(db_session)
    monkeypatch.setattr(av, "MIN_CALL_INTERVAL_SECONDS", 5.0)
    naps = []
    monkeypatch.setattr(av.time, "sleep", lambda s: naps.append(s))
    ticks = iter([100.0, 100.0, 101.0, 101.0, 110.0, 110.0])
    monkeypatch.setattr(av.time, "monotonic", lambda: next(ticks))
    av._last_call_at = 0.0
    av.get(db_session, {"function": "X"}, purpose="t")   # long idle: no nap
    av.get(db_session, {"function": "X"}, purpose="t")   # 1s later: naps ~4s
    assert len(naps) == 1 and naps[0] == pytest.approx(4.0)


def test_data_json_is_not_a_notice(db_session, http_stub):
    key(db_session)
    http_stub["body"] = json.dumps({"symbol": "IBM", "transcript": []})
    assert av.get(db_session, {"function": "X"}, purpose="t") == http_stub["body"]


def test_http_error_log_line_never_carries_the_key(db_session, http_stub, caplog):
    import logging

    import httpx

    key(db_session)

    class Boom:
        text = ""

        def raise_for_status(self):
            req = httpx.Request("GET", "https://www.alphavantage.co/query?function=X&apikey=k")
            raise httpx.HTTPStatusError(
                "Server error '503 Service Unavailable' for url "
                "'https://www.alphavantage.co/query?function=X&apikey=k'",
                request=req,
                response=httpx.Response(503, request=req),
            )

    def fake_get(url, params=None, timeout=None):
        return Boom()

    import app.services.alphavantage as mod

    caplog.set_level(logging.WARNING, logger=mod.log.name)
    mod.httpx.get = fake_get  # http_stub already patched the module attribute
    assert av.get(db_session, {"function": "X"}, purpose="t") is None
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "HTTP 503" in text
    assert "apikey" not in text and "k'" not in text
