"""When the app opens on the welcome page (GET /api/settings `welcome`)."""
from datetime import date

from fastapi.testclient import TestClient

from app import database
from app.main import app
from app.models import CashFlow, Setting, Transaction

client = TestClient(app)


def _welcome() -> bool:
    return client.get("/api/settings").json()["welcome"]


def _add(row) -> None:
    with database.SessionLocal() as db:
        db.add(row)
        db.commit()


def test_a_new_book_opens_on_it():
    assert _welcome() is True


def test_a_trade_ends_it():
    _add(Transaction(ticker="AAPL", type="BUY", date=date(2024, 1, 2), quantity=1, price=100))
    assert _welcome() is False


def test_a_deposit_alone_ends_it():
    _add(CashFlow(date=date(2024, 1, 2), amount=100, currency="USD"))
    assert _welcome() is False


def test_closing_it_is_remembered_and_can_be_undone():
    out = client.put("/api/settings", json={"welcome_done": True}).json()
    assert out["welcome"] is False
    assert _welcome() is False
    assert client.put("/api/settings", json={"welcome_done": False}).json()["welcome"] is True
    with database.SessionLocal() as db:  # the default is stored as no row
        assert db.get(Setting, "welcome_done") is None


def test_setting_things_up_does_not_end_it():
    client.put("/api/settings", json={"base_currency": "EUR", "benchmark": "URTH", "alphavantage_api_key": "k"})
    assert _welcome() is True
