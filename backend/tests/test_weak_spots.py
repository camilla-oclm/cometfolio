"""The hardening of 2026-12-23: response headers, the size of a request, and
spreadsheet formulas in the CSV files."""
import csv
import io
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.main import MAX_BODY_BYTES, app
from app.models import CashFlow, Transaction, TxType
from app.routers.portfolio import export_csv
from app.services import csv_text, importer, tax

client = TestClient(app)


@pytest.mark.parametrize("path", ["/api/health", "/api/nothing-here", "/docs"])
def test_no_response_may_be_framed_or_sniffed(path):
    h = client.get(path).headers
    assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in h["content-security-policy"]


def test_the_pages_run_only_the_apps_own_scripts():
    policy = client.get("/api/health").headers["content-security-policy"]
    assert "default-src 'self'" in policy and "script-src" not in policy  # scripts follow the default
    assert "script" not in client.get("/docs").headers["content-security-policy"]  # FastAPI's page uses a CDN


def test_a_refused_write_carries_the_headers_too():
    r = client.post("/api/alerts/seen", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and r.headers["x-frame-options"] == "DENY"


def test_an_oversized_body_is_refused_before_it_is_read():
    r = client.post("/api/portfolio/import/preview", content=b"x" * (MAX_BODY_BYTES + 1))
    assert r.status_code == 413 and r.json() == {"detail": "Too large: the limit is 3 MB."}
    r = client.post("/api/portfolio/import/preview", content=iter([b"{}"]))  # sent in chunks, no length
    assert r.status_code == 411
    assert client.post("/api/portfolio/import/preview", json={"content": "a,b"}).status_code == 200


@pytest.mark.parametrize("text", ['=HYPERLINK("http://x")', "+1", "-5% dip", "@name", "'=already quoted", "'", "plain", ""])
def test_a_note_never_becomes_a_formula_and_reads_back_the_same(text):
    written = csv_text.write_text(text)
    assert not written.startswith(("=", "+", "-", "@"))
    assert csv_text.read_text(written) == text


def test_the_export_quotes_formulas_and_imports_back_unchanged(db_session, stub_market):
    note = '=HYPERLINK("http://evil.example","x")'
    db_session.add(Transaction(ticker="AAA", type=TxType.BUY, date=date(2025, 6, 2), quantity=1, price=10, fees=0, notes=note))
    db_session.add(CashFlow(date=date(2025, 6, 2), amount=-20, currency="USD", notes="-20 back", kind="withdrawal"))
    db_session.commit()
    text = export_csv(db_session).body.decode()
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [r["notes"] for r in rows] == ["'" + note, "'-20 back"]
    assert rows[1]["price"] == "-20.0"  # a negative number is a number, not a formula
    back = importer.parse_statement(text)
    assert back.rows[0].notes == note and back.cash_flows[0].notes == "-20 back"


def test_the_tax_file_quotes_text_and_leaves_numbers():
    assert tax._cell("=1+1") == "'=1+1"
    assert tax._cell(-1.5) == "-1.5" and tax._money_cell(-1.5) == "-1.50"
