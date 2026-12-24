"""Money fields reject Infinity/NaN — `1e999` parses to inf and once
persisted, nulling every total that touched it."""
import math

import pytest
from pydantic import ValidationError

from app.schemas import OpenOrderCreate, TransactionCreate


@pytest.mark.parametrize("bad", [math.inf, -math.inf, math.nan])
def test_transaction_money_fields_must_be_finite(bad):
    with pytest.raises(ValidationError):
        TransactionCreate(ticker="AAPL", type="BUY", date="2026-01-05", quantity=1, price=bad)


def test_order_fields_must_be_finite():
    with pytest.raises(ValidationError):
        OpenOrderCreate(ticker="AAPL", side="BUY", order_type="limit", quantity=math.inf, limit_price=1.0)
