"""A call's size is stated in the currency its name is quoted in (2026-11-25).

"buy ~$100" on SAP.DE (quoted in EUR) sized nothing: the order ticket and
the shadow book turn an amount into shares only when the size's currency
is the quote's. The lenses are told to size in the name's own currency and
given the rates; a size that still names another currency is restated at
the basis day's rate before it is stored.
"""
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from app.models import AdviceCall, WatchlistItem
from app.services import advice, advisor, fx, market_data, shadow_book
from tests.test_advice import closes_frame, make_report, stub_closes


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


# ---------- restating a size ----------


def test_a_size_in_another_currency_is_restated_in_the_quote_currency(monkeypatch):
    rates = {("USD", "EUR"): 0.86, ("EUR", "USD"): 1.16, ("USD", "CHF"): 0.8}
    monkeypatch.setattr(advice, "_rate_on", lambda a, b, day: rates.get((a, b)))
    day = date(2026, 11, 22)
    assert advice.size_in_currency("~$100 staged", "EUR", day) == "~€86 staged"
    assert advice.size_in_currency("$1.5k", "EUR", day) == "~€1,290"
    assert advice.size_in_currency("~€200", "USD", day) == "~$232"
    assert advice.size_in_currency("~$100", "CHF", day) == "~CHF 80"
    assert advice.size_in_currency("~$5", "EUR", day) == "~€4.3"
    # Already in the quote currency, no amount, or no rate: unchanged.
    assert advice.size_in_currency("~€100", "EUR", day) == "~€100"
    assert advice.size_in_currency("~$100", "USD", day) == "~$100"
    assert advice.size_in_currency("to 6%", "EUR", day) == "to 6%"
    assert advice.size_in_currency("~$100", "JPY", day) == "~$100"


def test_the_rate_is_the_basis_days_close_else_the_live_one(monkeypatch):
    idx = pd.to_datetime(["2026-11-20", "2026-11-21", "2026-11-24"])
    monkeypatch.setattr(
        fx, "get_rate_series", lambda a, b, start: pd.Series([0.85, 0.86, 0.9], index=idx)
    )
    monkeypatch.setattr(fx, "get_rate", lambda a, b: 0.95)
    assert advice._rate_on("USD", "EUR", date(2026, 11, 23)) == pytest.approx(0.86)
    assert advice._rate_on("USD", "EUR", date(2026, 11, 19)) == pytest.approx(0.95)
    monkeypatch.setattr(fx, "get_rate_series", lambda a, b, start: None)
    monkeypatch.setattr(fx, "get_rate", lambda a, b: None)
    assert advice._rate_on("USD", "EUR", date(2026, 11, 23)) is None


def test_a_size_may_name_its_currency_by_code():
    calls, _ = advice.parse_bottom_line(
        "- NESN.SW (Nestle) — buy ~CHF 100, funded by cash", date(2026, 11, 25)
    )
    assert calls[0]["size"] == "~CHF 100"
    assert shadow_book.parse_size("~CHF 100") == ("amount", 100.0, "CHF")
    assert shadow_book.parse_size("~100 chf") == ("amount", 100.0, "CHF")
    assert shadow_book.parse_size("~€86 staged") == ("amount", 86.0, "EUR")


# ---------- extraction ----------


LINE = "- SAP.DE (SAP SE) — buy {size}, funded by existing cash"


def test_a_dollar_size_on_a_euro_name_is_stored_in_euros(db_session, monkeypatch):
    """The stored row reads euros, and a later
    report restating the dollar figure does not put it back."""
    db_session.add(WatchlistItem(ticker="SAP.DE"))
    db_session.commit()
    # get_close_series answers both the name and the FX pair from one frame.
    stub_closes(monkeypatch, closes_frame(10, {"SAP.DE": (250.0, 260.0), "USDEUR=X": (0.86, 0.86)}))

    content = "## Bottom line\n" + LINE.format(size="~$100 staged")
    assert advice.extract_for_report(db_session, make_report(db_session, content=content)) == 1
    call = db_session.query(AdviceCall).one()
    assert (call.currency, call.size_hint) == ("EUR", "~€86 staged")

    advice.extract_for_report(db_session, make_report(db_session, content=content))
    db_session.refresh(call)
    assert call.size_hint == "~€86 staged"

    content = "## Bottom line\n" + LINE.format(size="~€90")
    advice.extract_for_report(db_session, make_report(db_session, content=content))
    db_session.refresh(call)
    assert call.size_hint == "~€90"


def test_a_size_with_no_known_rate_is_kept_as_written(db_session, monkeypatch):
    db_session.add(WatchlistItem(ticker="SAP.DE"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"SAP.DE": (250.0, 260.0)}))
    monkeypatch.setattr(fx, "get_rate", lambda a, b: None)

    content = "## Bottom line\n" + LINE.format(size="~$100")
    advice.extract_for_report(db_session, make_report(db_session, content=content))
    call = db_session.query(AdviceCall).one()
    assert (call.currency, call.size_hint) == ("EUR", "~$100")


# ---------- the digest ----------


def test_the_digest_gives_the_rates_of_the_other_currencies_in_use(db_session, monkeypatch):
    db_session.add(WatchlistItem(ticker="NESN.SW"))
    db_session.commit()
    monkeypatch.setattr(fx, "get_rate", lambda a, b: {"EUR": 1.16, "CHF": 1.25}.get(a))
    holdings = [SimpleNamespace(currency="EUR"), SimpleNamespace(currency="USD")]
    cash = SimpleNamespace(positions=[SimpleNamespace(currency="USD")])
    (line,) = advisor._fx_rate_lines(db_session, holdings, cash, "USD")
    assert line.endswith(": 1 CHF = 1.2500 USD | 1 EUR = 1.1600 USD")


def test_no_rates_line_when_everything_is_in_the_base(db_session, monkeypatch):
    monkeypatch.setattr(fx, "get_rate", lambda a, b: pytest.fail("no rate needed"))
    holdings = [SimpleNamespace(currency="USD")]
    cash = SimpleNamespace(positions=[])
    assert advisor._fx_rate_lines(db_session, holdings, cash, "USD") == []


def test_the_contract_asks_for_the_names_own_currency():
    assert "'~€100' for a EUR name" in advisor._REPORT_CONTRACT
    assert "FX RATES" in advisor._REPORT_CONTRACT
