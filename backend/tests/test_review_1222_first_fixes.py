"""The first fixes of the 2026-12-22 code review: A3 (a page that redirects
nowhere stopped the news sweep), A4 (an impossible date broke the Advisor
page), A5 (weight shifts of themed holdings) and A6 (one odd stored row hid
the whole transactions list)."""
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import AdvisorReport, AdviceCall, Transaction, TxType
from app.services import advice, advisor, importer, llm_providers, news, news_sources, news_sweep
from app.services.llm_providers import ProviderError

client = TestClient(app)


# ---------- A3: a redirect without an address ----------


def _serve(monkeypatch, handler):
    monkeypatch.setattr(news_sources, "_transport", lambda vetted: httpx.MockTransport(handler))
    monkeypatch.setattr(news_sources, "_resolve", lambda host, port: ["93.184.216.34"])


@pytest.mark.parametrize("status", [300, 302, 304])
def test_a_redirect_without_an_address_is_a_failed_fetch(monkeypatch, status):
    _serve(monkeypatch, lambda req: httpx.Response(status))
    with pytest.raises(ProviderError, match=f"HTTP {status}"):
        news_sources.fetch("https://news.example.com/a")


def _sweep(monkeypatch, aggregate, tickers, workers=1):
    monkeypatch.setattr(news, "aggregate", aggregate)
    monkeypatch.setattr(news, "analyze", lambda db, t: {"analyzed": 0, "failed": 0, "remaining": 0})
    monkeypatch.setattr(llm_providers, "check_budget", lambda db: None)
    news_sweep._init_state(tickers, "m", "low", workers=workers)
    news_sweep._run_thread()
    return news_sweep.snapshot()


def test_one_tickers_surprise_does_not_stop_the_sweep(monkeypatch):
    def aggregate(db, ticker):
        if ticker == "AAA":
            raise KeyError("location")
        return {"found": 0, "added": 0}

    snap = _sweep(monkeypatch, aggregate, ["AAA", "BBB", "CCC"])
    assert snap["state"] == "done" and snap["completed"] == 3
    assert {t["ticker"]: t["stage"] for t in snap["tickers"]} == {
        "AAA": "error", "BBB": "done", "CCC": "done",
    }
    assert "KeyError" in snap["tickers"][0]["error"]
    assert "1 had errors" in snap["message"]


@pytest.mark.parametrize("workers", [1, 3])
def test_the_same_surprise_on_every_ticker_still_stops_it(monkeypatch, workers):
    """A fault in the app itself must not walk the whole list spending the plan."""
    tried = []

    def aggregate(db, ticker):
        tried.append(ticker)
        raise RuntimeError("no such column")

    tickers = [f"T{i}" for i in range(20)]
    snap = _sweep(monkeypatch, aggregate, tickers, workers)
    assert snap["state"] == "error" and "crashed unexpectedly" in snap["message"]
    assert len(tried) < news_sweep.MAX_UNEXPECTED_ERRORS + workers


# ---------- A4: a date that does not exist ----------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("trim to 5%, window to 2026-11-31", None),
        ("trim to 5% on 2026-02-29", None),
        # The impossible date is as good as not written: another one counts.
        ("trim to 5%, window to 2026-11-31, earnings 2026-12-10", date(2026, 12, 10)),
        ("trim to 5%, window to 2026-11-30", date(2026, 11, 30)),
    ],
)
def test_an_impossible_date_is_no_date(text, expected):
    assert advice._line_horizon(text, date(2026, 11, 2)) == expected


def test_a_report_with_an_impossible_date_is_extracted_and_listed(monkeypatch):
    from app.services import market_data

    import pandas as pd

    monkeypatch.setattr(market_data, "get_close_series", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(market_data, "get_quotes", lambda tickers, **k: {})
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add(Transaction(ticker="AAA", type=TxType.BUY, date=now.date() - timedelta(days=60),
                           quantity=10, price=100))
        for hours, tail in ((3, "window to 2026-11-31"), (1, "from cash")):
            db.add(AdvisorReport(
                kind="moves", created_at=now - timedelta(hours=hours), model="m", digest="d",
                content=f"## Bottom line\n- AAA (Alpha Corp) — trim to 5%, {tail}\n",
            ))
        db.commit()
        newest = db.query(AdvisorReport).order_by(AdvisorReport.created_at.desc()).first()
        assert advice.extract_in_order(db, newest) is True
        assert advice.remaining_unextracted(db) == 0
        assert [c.horizon_date for c in db.query(AdviceCall)] == [None]
    assert client.get("/api/advisor").status_code == 200


# ---------- A5: weight shifts of a themed holding ----------


def test_weight_shifts_read_a_holding_line_with_a_theme():
    line = "- AAA (Alpha (Holdings) Ltd) | Technology | {}weight 30.0% | 8.0000 @ avg 100.00"
    for theme in ("", "theme: chips | ", "theme: AI | data centres | "):
        found = advisor._PREV_WEIGHT.findall(line.format(theme))
        assert found == [("AAA", "30.0")], theme


# ---------- A6: one odd row must not hide the list ----------


CSV = "date,ticker,type,quantity,price,fees\n2026-01-05,BBB,BUY,10,20,-1.50\n"


def test_an_odd_stored_row_is_listed_and_can_be_deleted():
    with SessionLocal() as db:
        db.add_all([
            Transaction(ticker="AAA", type=TxType.BUY, date=date(2026, 1, 5), quantity=1, price=10),
            Transaction(ticker="BBB", type=TxType.BUY, date=date(2026, 1, 5), quantity=1, price=10,
                        fees=-1.5),
            Transaction(ticker="", type=TxType.BUY, date=date(2026, 1, 5), quantity=1, price=10),
            Transaction(ticker="A" * 30, type=TxType.BUY, date=date(2026, 1, 5), quantity=1, price=10),
        ])
        db.commit()
    res = client.get("/api/portfolio/transactions")
    assert res.status_code == 200
    rows = {r["ticker"]: r for r in res.json()}
    assert set(rows) == {"AAA", "BBB", "", "A" * 30} and rows["BBB"]["fees"] == -1.5
    assert client.delete(f"/api/portfolio/transactions/{rows['BBB']['id']}").status_code == 204


def test_a_negative_fee_in_a_csv_is_read_as_a_cost():
    result = importer.parse_statement(CSV)
    assert [r.fees for r in result.rows] == [1.5]
    assert any("fee" in w and "-1.5" in w for w in result.warnings)
    assert client.post("/api/portfolio/import", json={"content": CSV}).json()["imported"] == 1
    [row] = client.get("/api/portfolio/transactions").json()
    assert row["fees"] == 1.5
    # The same file again is still a duplicate.
    assert client.post("/api/portfolio/import", json={"content": CSV}).json()["imported"] == 0


@pytest.mark.parametrize("ticker", ["", "   "])
def test_a_blank_ticker_is_refused(ticker):
    res = client.post("/api/portfolio/transactions", json={
        "ticker": ticker, "type": "BUY", "date": "2026-01-05", "quantity": 1, "price": 10})
    assert res.status_code == 422


def test_an_import_mapping_must_be_a_ticker():
    res = client.post("/api/portfolio/import", json={"content": CSV, "mapping": {"BBB": "B" * 21}})
    assert res.status_code == 422 and "BBB" in res.json()["detail"]
    assert client.get("/api/portfolio/transactions").json() == []
