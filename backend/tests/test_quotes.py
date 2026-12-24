import pytest

from app.services.quotes import display_currency, pct_to_level, quote_state


def test_quote_state_normalizes_pence():
    ccy, price, day_pct = quote_state(
        "VUSA.L", {"price": 9100.0, "prev_close": 9000.0}, {"currency": "GBp"}
    )
    assert (ccy, price) == ("GBP", 91.0)
    assert day_pct == pytest.approx(100 / 90, abs=1e-3)


def test_quote_state_uses_get_info_when_info_omitted(stub_market):
    stub_market["info"]["VUSA.L"] = {"currency": "GBp"}
    ccy, price, _ = quote_state("VUSA.L", {"price": 9100.0, "prev_close": None})
    assert (ccy, price) == ("GBP", 91.0)


def test_quote_state_missing_data_gives_no_day_change(stub_market):
    assert quote_state("NVDA", {}) == ("USD", None, None)
    assert quote_state("NVDA", {"price": 90.0, "prev_close": None})[2] is None


def test_pct_to_level_sign_convention():
    # Positive when the level is above the price, negative when below.
    assert pct_to_level(120.0, 100.0) == pytest.approx(20.0)
    assert pct_to_level(100.0, 120.0) == pytest.approx(-100 / 6, abs=1e-3)


@pytest.mark.parametrize("level,price", [(None, 100.0), (100.0, None), (0, 100.0), (100.0, 0)])
def test_pct_to_level_missing_side_is_none(level, price):
    assert pct_to_level(level, price) is None


def test_display_currency(stub_market):
    stub_market["info"]["VUSA.L"] = {"currency": "GBp"}
    assert display_currency("VUSA.L") == "GBP"
    assert display_currency("NVDA") == "USD"  # no info, no suffix -> USD
    assert display_currency("ADS.DE") == "EUR"  # exchange-suffix fallback
