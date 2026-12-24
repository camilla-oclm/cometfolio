"""Cash-flow output serialization must tolerate any stored row.

Regression: CashFlowOut used to subclass CashFlowIn, so FastAPI re-ran the
strict input validators (3-letter alpha currency) against every ORM row when
building the response. One importer-written row with an odd currency (the CSV
importer only uppercases, it does not validate) then 500'd the ENTIRE
GET /api/cashflows list, hiding every cash flow instead of one.
"""
from datetime import date

import pytest

from app.models import CashFlow
from app.routers.cashflows import CashFlowIn, CashFlowOut


def test_output_model_serializes_odd_stored_currency():
    row = CashFlow(id=1, date=date(2026, 1, 5), amount=500.0, currency="USDT", notes="x")
    out = CashFlowOut.model_validate(row)  # from_attributes; must NOT raise
    assert out.currency == "USDT"
    assert out.id == 1 and out.amount == 500.0


def test_input_model_still_rejects_odd_currency():
    """The write path stays strict — only the output view is permissive."""
    with pytest.raises(ValueError):
        CashFlowIn(date=date(2026, 1, 5), amount=500.0, currency="USDT")
