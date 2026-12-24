"""Fixes from the 2026-12-24 usability tests: the dividend yield's unit, a
report's table row on the Playbook, unknown tickers, the buy zone's bell."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app
from app.models import Alert, AlertRule, Transaction, WatchlistItem
from app.services import insights, market_data, playbook, symbol_search

client = TestClient(app)


def _add(*rows) -> None:
    with database.SessionLocal() as db:
        db.add_all(rows)
        db.commit()


# ---------- the dividend yield ----------

@pytest.mark.parametrize(
    ("info", "pct"),
    [
        ({"dividendYield": 3.2, "marketState": "REGULAR", "trailingAnnualDividendYield": 0.031}, 3.2),
        ({"dividendYield": 0.032, "trailingAnnualDividendYield": 0.031}, 3.2),  # the quote did not answer
        ({"dividendYield": 0.004}, 0.4),
        ({"dividendYield": 0.4, "marketState": "CLOSED"}, 0.4),  # a small yield stays small
        ({"dividendYield": 0.032, "marketState": "CLOSED", "trailingAnnualDividendYield": 0.031}, 3.2),
        ({"dividendYield": 0.4, "marketState": "CLOSED", "trailingAnnualDividendYield": 0.0}, 0.4),
        ({"marketState": "CLOSED"}, None),
    ],
)
def test_the_yield_is_a_percentage_from_either_source(monkeypatch, info, pct):
    monkeypatch.setattr(market_data, "get_info", lambda t: info)
    assert insights.fundamentals("AAA")["dividend_yield_pct"] == pct


# ---------- the Playbook's line ----------

def test_a_table_row_loses_its_bars():
    text = "| Name | Weight | Move |\n|---|---|---|\n| **AAA** | 18% | Add on weakness |"
    assert playbook._mentions(text, "AAA") == "18% · Add on weakness"
    assert playbook._mentions("- **AAA**: hold | wait", "AAA") == "AAA: hold | wait"
    assert playbook._mentions(text, "BBB") is None


# ---------- unknown tickers ----------

@pytest.fixture
def yahoo(monkeypatch):
    """What the search finds per query; no quotes unless a test adds one."""
    found: dict[str, list[str]] = {}
    quotes: dict[str, dict] = {}
    monkeypatch.setattr(
        symbol_search, "search",
        lambda q: [
            {"symbol": s, "name": s, "exchange": "", "type": "FUTURE" if s.endswith("=F") else "EQUITY"}
            for s in found.get(q, [])
        ],
    )
    monkeypatch.setattr(market_data, "get_quotes", lambda ts, **kw: {t: quotes[t] for t in ts if t in quotes})
    return found, quotes


def _check(ticker: str) -> dict:
    return client.get("/api/search/check", params={"ticker": ticker}).json()


def test_a_company_name_is_not_a_ticker_and_gets_an_offer(yahoo):
    yahoo[0]["EXAMPLE"] = ["EXM", "EXM=F", "EXM.DE", "EXX", "EXY"]
    out = _check("example")
    assert out["known"] is False
    assert [s["symbol"] for s in out["suggestions"]] == ["EXM", "EXM.DE", "EXX"]


def test_a_listed_a_quoted_and_a_recorded_name_are_known(yahoo):
    yahoo[0]["EXM"] = ["EXM"]
    yahoo[0][symbol_search.PROBE] = [symbol_search.PROBE]
    yahoo[1]["ONLYQUOTED"] = {"price": 5.0}
    _add(Transaction(ticker="GONE", type="BUY", date=date(2020, 1, 2), quantity=1, price=1))
    _add(WatchlistItem(ticker="SEEN"))
    assert [_check(t)["known"] for t in ("EXM", "ONLYQUOTED", "GONE", "SEEN")] == [True] * 4


def test_nothing_found_is_unknown_only_while_yahoo_answers(yahoo):
    assert _check("QQZZ")["known"] is None  # the probe finds nothing either
    yahoo[0][symbol_search.PROBE] = [symbol_search.PROBE]
    assert _check("QQZZ")["known"] is False


# ---------- the buy zone's bell ----------

@pytest.fixture
def watched(monkeypatch):
    monkeypatch.setattr(market_data, "get_quotes", lambda ts, **kw: {})
    monkeypatch.setattr(market_data, "get_info", lambda t: {})
    from app.services import technicals

    monkeypatch.setattr(
        technicals, "quick_signals", lambda t: {"rsi14": None, "trend": None, "vs_sma200_pct": None}
    )
    return client.post("/api/watchlist", json={"ticker": "AAA", "zone_low": 90, "zone_high": 95}).json()["id"]


def _row() -> dict:
    return client.get("/api/watchlist/quotes").json()[0]


def _alerts() -> list[tuple[str, float]]:
    return [(a["rule"], a["threshold"]) for a in client.get("/api/alerts").json()]


def test_an_alert_at_the_top_of_the_zone_is_its_bell(watched):
    assert _row()["zone_alert_id"] is None
    _add(Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=80))  # another price
    _add(Alert(ticker="AAA", rule=AlertRule.PRICE_ABOVE, threshold=95))  # another direction
    assert _row()["zone_alert_id"] is None
    made = client.post("/api/alerts", json={"ticker": "AAA", "rule": "PRICE_BELOW", "threshold": 95}).json()
    assert _row()["zone_alert_id"] == made["id"]


def test_the_bell_follows_the_zone_and_goes_with_it(watched):
    client.post("/api/alerts", json={"ticker": "AAA", "rule": "PRICE_BELOW", "threshold": 95})
    client.post("/api/alerts", json={"ticker": "AAA", "rule": "PRICE_BELOW", "threshold": 50})
    client.patch(f"/api/watchlist/{watched}", json={"zone_low": 80, "zone_high": 85})
    assert sorted(_alerts()) == [("PRICE_BELOW", 50), ("PRICE_BELOW", 85)]
    client.patch(f"/api/watchlist/{watched}", json={"notes": "x"})
    assert _row()["zone_alert_id"] is not None
    client.patch(f"/api/watchlist/{watched}", json={"zone_low": None, "zone_high": None})
    assert _alerts() == [("PRICE_BELOW", 50)]


def test_a_single_price_is_a_zone(watched):
    client.patch(f"/api/watchlist/{watched}", json={"zone_low": 60, "zone_high": 60})
    assert (_row()["zone_low"], _row()["zone_high"]) == (60, 60)
