"""Stage 1 quick fixes: CSV export precision (A1), sells larger than the
position (A3), unknown /api paths (A5), the macro table (A6), /api/status
reading backups and snapshots from disk and DB (A7), and the 1970 date floor
(A11)."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.main import _unknown_api_path, app
from app.models import Snapshot
from app.services import calendar, maintenance

client = TestClient(app)


def _tx(ticker="KO", type_="BUY", day="2026-01-05", qty=10, price=60, **extra):
    body = {"ticker": ticker, "type": type_, "date": day, "quantity": qty,
            "price": price, "fees": 0, **extra}
    return client.post("/api/portfolio/transactions", json=body)


# ---------- A1 ----------

def test_export_keeps_full_precision_and_reimports_as_duplicates():
    assert _tx("NVDA", qty=6.123456, price=172.4321, fees=0.123457).status_code == 201
    csv_text = client.get("/api/portfolio/export.csv").text
    assert "2026-01-05,NVDA,BUY,6.123456,172.4321,0.123457," in csv_text
    res = client.post("/api/portfolio/import", json={"content": csv_text, "mapping": {}})
    assert res.status_code == 200
    body = res.json()
    assert body["imported"] == 0
    assert body["skipped_duplicates"] == 1


def test_export_writes_tiny_numbers_without_an_exponent():
    assert _tx("AAPL", qty=0.00001234, price=100).status_code == 201
    csv_text = client.get("/api/portfolio/export.csv").text
    assert "e-" not in csv_text
    res = client.post("/api/portfolio/import", json={"content": csv_text, "mapping": {}})
    assert res.json()["imported"] == 0


# ---------- A3 ----------

def test_oversell_is_refused_with_the_position_in_the_message():
    _tx("KO", qty=10)
    r = _tx("KO", "SELL", "2026-02-01", qty=11)
    assert r.status_code == 422
    assert r.json()["detail"].startswith("You hold 10 of KO on that date")


def test_sell_of_exactly_the_position_is_accepted():
    _tx("KO", qty=10)
    assert _tx("KO", "SELL", "2026-02-01", qty=10).status_code == 201


def test_oversell_checks_the_position_on_the_sell_date():
    _tx("KO", qty=10, day="2026-03-01")
    r = _tx("KO", "SELL", "2026-02-01", qty=5)  # bought later than the sale
    assert r.status_code == 422
    assert r.json()["detail"].startswith("You hold 0 of KO on that date")


def test_allow_oversell_records_it_and_flags_the_list_row():
    _tx("KO", qty=10)
    r = _tx("KO", "SELL", "2026-02-01", qty=15, allow_oversell=True)
    assert r.status_code == 201
    rows = client.get("/api/portfolio/transactions").json()
    sell = next(t for t in rows if t["type"] == "SELL")
    buy = next(t for t in rows if t["type"] == "BUY")
    assert sell["oversold_by"] == pytest.approx(5)
    assert buy["oversold_by"] is None


def test_update_leaves_out_the_edited_row():
    _tx("KO", qty=10)
    sell = _tx("KO", "SELL", "2026-02-01", qty=10).json()
    body = {"ticker": "KO", "type": "SELL", "date": "2026-02-01", "quantity": 10,
            "price": 61, "fees": 0}
    # Editing the price of a full sell must not count the row against itself.
    assert client.put(f"/api/portfolio/transactions/{sell['id']}", json=body).status_code == 200
    body["quantity"] = 12
    r = client.put(f"/api/portfolio/transactions/{sell['id']}", json=body)
    assert r.status_code == 422
    assert r.json()["detail"].startswith("You hold 10 of KO on that date")
    body["allow_oversell"] = True
    assert client.put(f"/api/portfolio/transactions/{sell['id']}", json=body).status_code == 200


MID_HISTORY = """\
date,ticker,type,quantity,price,fees,notes
2026-01-10,MSFT,SELL,5,400,0,
2026-01-11,MSFT,BUY,2,400,0,
"""


def test_import_warns_about_oversells_but_still_imports_them():
    prev = client.post("/api/portfolio/import/preview", json={"content": MID_HISTORY}).json()
    over = [w for w in prev["warnings"] if "sells more than the recorded position" in w]
    assert len(over) == 1 and "MSFT" in over[0]
    res = client.post("/api/portfolio/import", json={"content": MID_HISTORY, "mapping": {}})
    assert res.status_code == 200
    assert res.json()["imported"] == 2


HDR = "date,ticker,type,quantity,price,fees,notes\n"
BUY_SELL = HDR + "2026-01-10,MSFT,BUY,5,400,0,\n2026-02-10,MSFT,SELL,5,410,0,\n"


def _preview_over(content, mapping=None):
    prev = client.post("/api/portfolio/import/preview",
                       json={"content": content, "mapping": mapping or {}}).json()
    return [w for w in prev["warnings"] if "sells more than the recorded position" in w]


def _commit(content, mapping=None):
    return client.post("/api/portfolio/import",
                       json={"content": content, "mapping": mapping or {}}).json()


def test_preview_no_warning_for_a_statement_that_starts_at_the_first_buy():
    assert _preview_over(BUY_SELL) == []
    assert _commit(BUY_SELL)["imported"] == 2


def test_preview_counts_buys_already_stored():
    _tx("MSFT", qty=5, price=400, day="2026-01-10")
    sell_only = HDR + "2026-02-10,MSFT,SELL,5,410,0,\n"
    assert _preview_over(sell_only) == []
    assert _commit(sell_only)["imported"] == 1


def test_preview_warns_for_a_sell_with_no_buy_anywhere():
    sell_only = HDR + "2026-02-10,MSFT,SELL,5,410,0,\n"
    assert len(_preview_over(sell_only)) == 1
    assert _commit(sell_only)["imported"] == 1


def test_preview_of_a_fully_stored_statement_is_quiet_and_not_double_counted():
    assert _commit(BUY_SELL)["imported"] == 2
    assert _preview_over(BUY_SELL) == []
    res = _commit(BUY_SELL)
    assert res["imported"] == 0 and res["skipped_duplicates"] == 2
    held = client.get("/api/portfolio/holdings").json()
    assert not any(h["ticker"] == "MSFT" for h in held)


def test_preview_applies_the_ticker_mapping():
    _tx("ADS.DE", qty=2, price=500, day="2026-01-10")
    stmt = (
        "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
        "2026-02-10T10:00:00Z,ADS,SELL - MARKET,2,EUR 510,EUR 1020,EUR,1.0\n"
    )
    assert _preview_over(stmt) == []  # parser's suggestion ADS -> ADS.DE
    assert _preview_over(stmt, {"ADS": "ADS.DE"}) == []
    assert len(_preview_over(stmt, {"ADS": "OTHER.DE"})) == 1
    assert _commit(stmt, {"ADS": "ADS.DE"})["imported"] == 1


# ---------- A5 ----------

@pytest.mark.parametrize("path", ["api", "api/nope", "api/portfolio/nope/deeper"])
def test_unknown_api_paths_answer_404_json(path):
    r = _unknown_api_path(path)
    assert r.status_code == 404
    assert r.body == b'{"detail":"Not found"}'


@pytest.mark.parametrize("path", ["", "portfolio", "apiary", "assets/x.js", "calendar/api"])
def test_other_paths_fall_through_to_the_page(path):
    assert _unknown_api_path(path) is None


def test_real_api_route_unaffected():
    assert client.get("/api/health").json() == {"status": "ok"}


# ---------- A6 ----------

def test_macro_table_is_sorted_unique_and_well_formed():
    dates = [d for d, _ in calendar.MACRO_EVENTS]
    for d in dates:
        date.fromisoformat(d)
    assert dates == sorted(dates)
    assert len(set(calendar.MACRO_EVENTS)) == len(calendar.MACRO_EVENTS)
    assert any(d.startswith("2027-") for d in dates)
    assert calendar.macro_calendar_ends() == dates[-1]


def test_status_reports_where_the_macro_table_ends():
    assert client.get("/api/status").json()["macro_calendar_ends"] == calendar.macro_calendar_ends()


# ---------- A7 ----------

def test_status_reads_backup_and_snapshot_from_disk_and_db(tmp_path, monkeypatch, db_session):
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    s = client.get("/api/status").json()
    assert s["last_backup"] is None and s["last_snapshot"] is None

    backups = tmp_path / "backups"
    backups.mkdir()
    for name in ("portfolio-2026-11-01.db", "portfolio-2026-11-12.db", "portfolio-2026-11-03.db",
                 "portfolio-notes.db", "other-2027-01-01.db"):
        (backups / name).write_text("x")

    from app.database import SessionLocal
    with SessionLocal() as db:
        db.add(Snapshot(date=date(2026, 11, 2), currency="USD", total_value=1, cost_basis=1))
        db.add(Snapshot(date=date(2026, 11, 9), currency="USD", total_value=2, cost_basis=1))
        db.commit()

    s = client.get("/api/status").json()
    assert s["last_backup"] == "2026-11-12"
    assert s["last_snapshot"] == "2026-11-09"


# ---------- A10 ----------

def test_importer_docstring_does_not_claim_cash_rows_are_skipped():
    from app.services import importer

    assert "are skipped" not in importer.__doc__
    assert "cash flows" in importer.__doc__


def test_revolut_cash_rows_really_become_cash_flows():
    stmt = (
        "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
        "2026-01-08T10:00:00Z,,CASH TOP-UP,,,USD 1000,USD,1.0\n"
    )
    prev = client.post("/api/portfolio/import/preview", json={"content": stmt}).json()
    assert prev["cash_flow_count"] == 1


# ---------- A11 ----------

def test_transaction_before_1970_is_refused():
    r = _tx("KO", day="1969-12-31")
    assert r.status_code == 422
    assert "1970" in r.json()["detail"]
    assert _tx("KO", day="1970-01-01").status_code == 201


def test_cash_flow_before_1970_is_refused():
    r = client.post("/api/cashflows", json={"date": "0026-05-01", "amount": 100})
    assert r.status_code == 422
    assert "1970" in r.json()["detail"]
    assert client.post("/api/cashflows", json={"date": "2026-05-01", "amount": 100}).status_code == 201


def test_import_skips_pre_1970_rows_with_a_warning():
    content = (
        "date,ticker,type,quantity,price,fees,notes\n"
        "1926-01-10,KO,BUY,1,60,0,\n"
        "2026-01-10,KO,BUY,1,60,0,\n"
    )
    prev = client.post("/api/portfolio/import/preview", json={"content": content}).json()
    assert len(prev["transactions"]) == 1
    assert any("before 1970" in w for w in prev["warnings"])
