"""GET /api/search (E10): Yahoo symbol search by company name, cached."""
import pytest
import yfinance as yf
from fastapi.testclient import TestClient

from app.main import app
from app.services import symbol_search

client = TestClient(app)

QUOTES = [
    {"symbol": "ACME.DE", "shortname": "Acme Corp", "exchDisp": "XETRA", "quoteType": "EQUITY"},
    {"symbol": "ACME", "longname": "Acme Corporation", "exchange": "NYQ", "quoteType": "EQUITY"},
    {"symbol": "ACME.DE", "shortname": "Acme dup", "quoteType": "EQUITY"},
    {"symbol": "", "shortname": "No symbol", "quoteType": "EQUITY"},
    {"symbol": "ACME240119C00100000", "shortname": "Acme call", "quoteType": "OPTION"},
    {"symbol": "ACMX", "shortname": "Acme ETF", "exchDisp": "NYSE Arca", "quoteType": "ETF"},
]


class FakeSearch:
    calls: list[dict] = []
    fail = False

    def __init__(self, query, **kwargs):
        FakeSearch.calls.append({"query": query, **kwargs})
        if FakeSearch.fail:
            raise RuntimeError("Yahoo is down")
        self.quotes = QUOTES


@pytest.fixture(autouse=True)
def stub(monkeypatch):
    FakeSearch.calls = []
    FakeSearch.fail = False
    symbol_search._cache.clear()
    monkeypatch.setattr(yf, "Search", FakeSearch)
    yield
    symbol_search._cache.clear()


def test_returns_cleaned_rows_quotes_only():
    r = client.get("/api/search", params={"q": " acme "})
    assert r.status_code == 200
    assert r.json() == [
        {"symbol": "ACME.DE", "name": "Acme Corp", "exchange": "XETRA", "type": "EQUITY"},
        {"symbol": "ACME", "name": "Acme Corporation", "exchange": "NYQ", "type": "EQUITY"},
        {"symbol": "ACMX", "name": "Acme ETF", "exchange": "NYSE Arca", "type": "ETF"},
    ]
    call = FakeSearch.calls[0]
    assert call["query"] == "acme" and call["news_count"] == 0


def test_short_or_empty_query_makes_no_call():
    for q in ("", " ", "a", " a "):
        assert client.get("/api/search", params={"q": q}).json() == []
    assert client.get("/api/search").json() == []
    assert FakeSearch.calls == []


def test_long_query_is_cut_and_results_capped(monkeypatch):
    many = [{"symbol": f"S{i}", "shortname": "x", "quoteType": "EQUITY"} for i in range(30)]
    monkeypatch.setattr(FakeSearch, "__init__", lambda self, q, **kw: (FakeSearch.calls.append({"query": q}), setattr(self, "quotes", many))[0])
    out = client.get("/api/search", params={"q": "z" * 150}).json()
    assert len(out) == symbol_search.MAX_RESULTS
    assert len(FakeSearch.calls[0]["query"]) == symbol_search.MAX_QUERY


def test_cache_holds_ten_minutes(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(symbol_search.time, "monotonic", lambda: now[0])
    client.get("/api/search", params={"q": "Acme"})
    now[0] += 599
    client.get("/api/search", params={"q": "  ACME "})  # same normalised key
    assert len(FakeSearch.calls) == 1
    now[0] += 2
    client.get("/api/search", params={"q": "acme"})
    assert len(FakeSearch.calls) == 2


def test_yahoo_failure_gives_empty_200_and_is_cached_briefly(monkeypatch, caplog):
    now = [1000.0]
    monkeypatch.setattr(symbol_search.time, "monotonic", lambda: now[0])
    FakeSearch.fail = True
    with caplog.at_level("WARNING"):
        r = client.get("/api/search", params={"q": "acme"})
    assert r.status_code == 200 and r.json() == []
    assert "symbol search failed" in caplog.text
    # Yahoo comes back: the failure is not remembered for ten minutes.
    FakeSearch.fail = False
    client.get("/api/search", params={"q": "acme"})
    assert len(FakeSearch.calls) == 1  # still inside the short window
    now[0] += symbol_search.FAILURE_SECONDS + 1
    assert client.get("/api/search", params={"q": "acme"}).json() != []
    assert len(FakeSearch.calls) == 2


def test_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(symbol_search, "CACHE_MAX", 10)
    for i in range(40):
        client.get("/api/search", params={"q": f"name{i}"})
    assert len(symbol_search._cache) <= 10
