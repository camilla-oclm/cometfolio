"""Research-page insights: vendor pence must not render as pounds."""
import pytest

from app.services import insights


def test_london_listing_prices_are_normalised_to_pounds(stub_market):
    stub_market["info"]["VOD.L"] = {
        "currency": "GBp",
        "fiftyTwoWeekLow": 6200.0,
        "fiftyTwoWeekHigh": 8100.0,
        "currentPrice": 7500.0,
        "targetMeanPrice": 9000.0,
        "targetLowPrice": 7000.0,
        "targetHighPrice": 11000.0,
    }
    f = insights.fundamentals("VOD.L")
    assert f["currency"] == "GBP"
    assert f["fifty_two_week_low"] == pytest.approx(62.0)
    assert f["fifty_two_week_high"] == pytest.approx(81.0)
    a = insights.analyst_view("VOD.L")
    assert a["current_price"] == pytest.approx(75.0)
    assert a["target_mean"] == pytest.approx(90.0)
    assert a["target_low"] == pytest.approx(70.0)
    assert a["target_high"] == pytest.approx(110.0)


def test_dollar_listing_is_untouched(stub_market):
    stub_market["info"]["AAPL"] = {"currency": "USD", "fiftyTwoWeekLow": 150.0, "targetMeanPrice": 250.0}
    assert insights.fundamentals("AAPL")["fifty_two_week_low"] == 150.0
    assert insights.analyst_view("AAPL")["target_mean"] == 250.0


def test_business_summary_is_passed_on_whole(stub_market):
    """The Research page used to cut the description at 600 characters with
    no way to read the rest — the panel collapses it itself now."""
    text = "Advanced Micro Devices operates as a semiconductor company. " * 20
    stub_market["info"]["AMD"] = {"currency": "USD", "longBusinessSummary": text}
    assert insights.fundamentals("AMD")["summary"] == text
    assert insights.fundamentals("NOPE")["summary"] == ""
