"""The Transactions list's since-% must compare like with like: stored
closes are vendor units (pence for London listings), entries are GBP."""
from datetime import date

import pytest

from app.models import PriceBar, Transaction, TxType
from app.routers.portfolio import list_transactions
from app.services import fx


def test_since_pct_for_a_london_listing_uses_pounds(db_session):
    db_session.add(Transaction(ticker="VOD.L", type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=10, price=0.75))
    db_session.add(PriceBar(ticker="VOD.L", date=date(2026, 2, 1), close=80.0))  # pence
    db_session.commit()
    # Unit unknown (no info this process, nothing stored): no figure.
    row = list_transactions(db_session)[0]
    assert row.currency == "GBP" and row.since_pct is None
    # Yahoo reported pence earlier in the process: the list uses it offline.
    fx.ticker_currency("VOD.L", {"currency": "GBp"})
    row = list_transactions(db_session)[0]
    assert row.currency == "GBP"
    assert row.since_pct == pytest.approx((0.80 / 0.75 - 1) * 100, abs=0.01)
