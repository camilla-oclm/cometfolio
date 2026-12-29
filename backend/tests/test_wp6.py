"""WP6 — the product changes (2026-09-06 Advisor review M6 / M7 / M9 / U13): the shadow book, the per-holding
playbook, new-cash earmarking and the live conduct checks."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi import HTTPException

from app.models import AdvisorReport, PriceBar, Setting, Transaction, TxType, WatchlistItem
from app.routers.advisor import get_playbook, get_shadow_book, get_today
from app.routers.portfolio import conduct_report
from app.routers.settings import SettingsUpdate, update_settings
from app.services import advice, advisor, conduct, market_data, playbook, shadow_book
from app.services import portfolio as engine
from tests.test_advisor import seed_portfolio, seed_prev_report
from tests.test_decide_act import _call, closes_frame, hold, stub_closes


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


# ---------- the shadow book (M9) ----------


def test_parse_size_matches_the_frontend():
    assert shadow_book.parse_size("to ~8%") == ("weight", 8.0, "")
    assert shadow_book.parse_size("~1/3") == ("fraction", 1 / 3, "")
    assert shadow_book.parse_size("half") == ("fraction", 0.5, "")
    assert shadow_book.parse_size("full position") == ("fraction", 1.0, "")
    assert shadow_book.parse_size("~$100 staged") == ("amount", 100.0, "USD")
    assert shadow_book.parse_size("€1,200") == ("amount", 1200.0, "EUR")
    assert shadow_book.parse_size("5 shares") == ("shares", 5.0, "")
    assert shadow_book.parse_size("~3%") == ("unknown", None, "")
    assert shadow_book.parse_size("") == ("unknown", None, "")


def test_shadow_book_applies_unacted_calls_at_the_basis_price(db_session, monkeypatch):
    hold(db_session, "MRK", quantity=10)  # bought 2025-01-01 at 10
    hold(db_session, "MSFT", quantity=4)
    db_session.add(WatchlistItem(ticker="CSCO"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(60, {"MRK": (30.0, 27.0), "MSFT": (300.0, 310.0), "CSCO": (700.0, 770.0), "SPY": (100.0, 102.0)}))
    exit_call = _call(db_session, "MRK", "exit", days_ago=20, price_at_call=30.0, size_hint="full position", currency="USD")
    buy_call = _call(db_session, "CSCO", "buy", days_ago=15, price_at_call=700.0, size_hint="~$700 staged", currency="USD")
    trim_call = _call(db_session, "MSFT", "trim", days_ago=10, price_at_call=300.0, size_hint="~1/4", currency="USD")
    unsized = _call(db_session, "MSFT", "buy", days_ago=5, price_at_call=305.0, size_hint="", currency="USD")
    # A followed call is already in the book.
    followed = _call(db_session, "MRK", "trim", days_ago=3, price_at_call=27.5, size_hint="half", currency="USD")
    db_session.add(Transaction(ticker="MRK", type=TxType.SELL, date=date.today() - timedelta(days=2), quantity=2, price=27.4))
    db_session.commit()

    out = shadow_book.build(db_session, "USD", "SPY")

    by = {a.call_id: a for a in out.applied}
    assert by[exit_call.id].quantity == 10 and by[exit_call.id].price == 30.0
    assert by[buy_call.id].quantity == pytest.approx(1.0)  # $700 at 700
    assert by[trim_call.id].quantity == pytest.approx(1.0)  # a quarter of 4
    reasons = {s.call_id: s.reason for s in out.skipped}
    assert reasons[unsized.id] == "unsized buy"
    assert reasons[followed.id].startswith("followed")
    assert out.calls == 5 and len(out.applied) == 3
    assert out.since == advice.local_date_of_utc(exit_call.created_at)
    assert out.points and out.points[-1].shadow is not None and out.points[-1].portfolio is not None
    assert out.summary.startswith("With advice ") and "3 of 5 calls" in out.summary
    # The route serves the same object.
    db_session.add(Setting(key="base_currency", value="USD"))
    db_session.commit()
    assert get_shadow_book(db_session).summary == out.summary


def test_shadow_book_without_calls_says_so(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    out = shadow_book.build(db_session, "USD", "SPY")
    assert out.points == [] and out.summary.startswith("No calls on record yet")


# ---------- the playbook (M6) ----------


def test_playbook_reads_stance_level_event_and_last_review(db_session, stub_market):
    seed_portfolio(db_session, stub_market)  # AAPL + MSFT held, NVDA watched
    moves = seed_prev_report(
        db_session, "moves", datetime.now(timezone.utc) - timedelta(days=1),
        content="## Take\nprose\n\n## Bottom line\n- AAPL (Apple) — trim to 6% — stretched\n- MSFT (Microsoft) — hold; no add before the print\n",
    )
    review = seed_prev_report(db_session, "review", datetime.now(timezone.utc), content="## Bottom line\nagree: MSFT hold\n")
    call = _call(db_session, "AAPL", "trim", days_ago=2, level=190.0, name="Apple")
    print_day = date.today() + timedelta(days=30)  # a passed event is not the next one
    db_session.add(WatchlistItem(ticker="MSFT", invalidation=280.0, next_event="Q1 print", next_event_date=print_day))
    db_session.commit()

    out = get_playbook(db_session)
    rows = {r.ticker: r for r in out.rows}
    assert out.moves_report_id == moves.id
    aapl = rows["AAPL"]
    assert aapl.stance == "trim" and aapl.stance_text.startswith("AAPL (Apple) — trim to 6%")
    assert aapl.level_kind == "anchor" and aapl.level == 190.0
    assert aapl.open_call_id == call.id and aapl.open_call_action == "trim" and aapl.act_by is not None
    assert aapl.last_review_kind == "moves"  # the review did not name AAPL
    msft = rows["MSFT"]
    assert msft.stance == "hold" and msft.level_kind == "invalidation" and msft.level == 280.0
    assert msft.next_event == "Q1 print" and msft.next_event_date == print_day
    assert msft.last_review_kind == "review" and msft.last_review_at == review.created_at
    assert msft.open_call_id is None


def test_playbook_is_empty_without_holdings(db_session):
    assert playbook.build(db_session, "USD").rows == []


# ---------- new-cash earmarking (M7) ----------


def test_today_carries_the_next_deposit_and_its_earmarks(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    assert get_today(db_session).next_cash is None  # no plan set
    db_session.add(Setting(key="goal_monthly_contribution", value="500"))
    db_session.add(Setting(key="goal_target_amount", value="100000"))
    db_session.commit()
    _call(db_session, "NVDA", "buy", days_ago=1, size_hint="~$100 staged", rationale="from the next deposit")
    out = get_today(db_session)
    assert out.next_cash is not None
    assert out.next_cash.planned_monthly == 500.0 and out.next_cash.currency == "USD"
    assert out.next_cash.this_month_remaining == 500.0  # nothing deposited this month
    assert [e.ticker for e in out.next_cash.earmarks] == ["NVDA"]
    assert out.next_cash.earmarks[0].size_hint == "~$100 staged"
    digest = advisor.build_digest(db_session, "moves")
    assert "NEW CASH (the client's deposit plan" in digest
    assert "the plan deposits 500.00 USD a month; 500.00 USD still due this month" in digest
    assert "say what the next deposit buys first" in advisor.MOVES_SYSTEM


# ---------- conduct checks, live (U13) ----------


def _tx(db, ticker, kind, day, qty, price, fees=0.0):
    t = Transaction(ticker=ticker, type=kind, date=day, quantity=qty, price=price, fees=fees)
    db.add(t)
    db.commit()
    return t


def test_conduct_checks_read_the_habits_from_the_log(db_session, stub_market):
    today = date.today()
    stub_market["quotes"] = {"ADS.DE": {"price": 100.0, "prev_close": 99.0}, "AMGN": {"price": 80.0, "prev_close": 81.0}, "LOSS": {"price": 50.0, "prev_close": 50.0}}
    stub_market["info"] = {"ADS.DE": {"currency": "USD"}, "AMGN": {"currency": "USD"}, "LOSS": {"currency": "USD"}}
    db_session.add(Setting(key="base_currency", value="USD"))
    db_session.add(Setting(key="conduct_min_trade_amount", value="200"))
    db_session.add(Setting(key="trade_slots_per_month", value="2"))
    db_session.commit()
    # A round trip: sold ADS.DE, bought it back 12 days later — and three small adds.
    _tx(db_session, "ADS.DE", TxType.BUY, today - timedelta(days=100), 10, 90.0)  # before the window
    _tx(db_session, "ADS.DE", TxType.SELL, today - timedelta(days=40), 10, 110.0, fees=1.0)  # a winner sold
    _tx(db_session, "ADS.DE", TxType.BUY, today - timedelta(days=28), 1, 100.0)  # round trip + small add
    _tx(db_session, "ADS.DE", TxType.BUY, today - timedelta(days=20), 1, 100.0)  # small add
    _tx(db_session, "ADS.DE", TxType.BUY, today - timedelta(days=10), 1, 100.0)  # small add, 3rd add
    _tx(db_session, "AMGN", TxType.BUY, today - timedelta(days=70), 5, 70.0)
    _tx(db_session, "AMGN", TxType.SELL, today - timedelta(days=45), 5, 75.0)  # another winner, 39 days before the re-buy
    _tx(db_session, "LOSS", TxType.BUY, today - timedelta(days=60), 10, 60.0)  # held below cost
    _tx(db_session, "LOSS", TxType.BUY, today - timedelta(days=50), 10, 58.0)
    # A chase: bought after a +15% run over five sessions.
    for i, close in enumerate([80.0, 82.0, 85.0, 88.0, 90.0, 92.0]):
        db_session.add(PriceBar(ticker="AMGN", date=today - timedelta(days=12 - i), close=close))
    db_session.commit()
    _tx(db_session, "AMGN", TxType.BUY, today - timedelta(days=6), 3, 92.0)

    report = conduct_report(db_session)
    by = {c.key: c for c in report.checks}
    assert by["round_trip"].level == "warn" and "ADS.DE sold" in by["round_trip"].detail
    assert by["round_trip"].tickers == ["ADS.DE"]
    assert by["small_adds"].level == "warn" and by["small_adds"].detail.startswith("3 buys under the 200 USD minimum")
    assert by["chasing"].level == "notice" and by["chasing"].detail.startswith("AMGN bought")
    assert by["disposition"].level == "notice"
    assert by["churn"].level == "warn" and "ADS.DE ×3" in by["churn"].detail
    assert by["fee_drag"].level == "ok"
    assert report.min_trade_amount == 200.0 and report.currency == "USD"
    assert "a buy now would be add #4 to ADS.DE this quarter" in report.next_trade_flags["ADS.DE"]
    assert any("chasing" in f for f in report.next_trade_flags["AMGN"])
    lines = "\n".join(conduct.digest_lines(report))
    assert lines.startswith("\nCONDUCT CHECKS (live, from the last 90 days")
    assert "- Round trips [warn]: ADS.DE sold" in lines
    assert "Next-trade flags:" in lines and "AMGN —" in lines and "ADS.DE — a buy now would be add #4" in lines
    assert "Soft minimum per trade: 200 USD" in lines
    # The moves and journal digests carry it; the review does not.
    seed_portfolio(db_session, stub_market)
    assert "CONDUCT CHECKS" in advisor.build_digest(db_session, "moves")
    assert "CONDUCT CHECKS" in advisor.build_digest(db_session, "journal")
    assert "CONDUCT CHECKS" not in advisor.build_digest(db_session, "review")
    assert "never repeat a habit silently" in advisor.MOVES_SYSTEM
    assert "start the audit from it" in advisor.JOURNAL_SYSTEM


def test_conduct_is_quiet_on_a_clean_log_and_the_setting_validates(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    report = conduct.build(db_session, "USD")
    assert all(c.level == "ok" for c in report.checks)
    assert report.min_trade_amount is None
    assert "no soft minimum set" in {c.key: c for c in report.checks}["small_adds"].detail
    assert conduct.digest_lines(report) == []  # nothing flagged, nothing to say
    out = update_settings(SettingsUpdate(conduct_min_trade_amount="1,500"), db_session)
    assert out.conduct_min_trade_amount == "1500"
    assert update_settings(SettingsUpdate(conduct_min_trade_amount="0"), db_session).conduct_min_trade_amount == ""
    with pytest.raises(HTTPException) as exc:
        update_settings(SettingsUpdate(conduct_min_trade_amount="lots"), db_session)
    assert exc.value.status_code == 422


def test_a_stance_line_carries_no_markdown():
    text = "- **AAA — trim** about 2 shares\n- **BBB** — hold."
    assert playbook._mentions(text, "AAA") == "AAA — trim about 2 shares"
    assert playbook._mentions(text, "BBB") == "BBB — hold."
