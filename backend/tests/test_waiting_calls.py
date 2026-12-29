"""A call that waits is no order yet (2026-12-29): "buy ~$100 after the print,
only if …" was shown as an order at market with two weeks to act, both of them
before the print. What the line waits for, its condition and its reason are
read from its own wording; the journal no longer stands a moves call down."""
from datetime import date, timedelta

import pandas as pd
import pytest

from app.models import AdviceCall, Alert, Setting, TxType, WatchlistItem
from app.routers.advisor import get_today
from app.services import advice, advisor, market_data, playbook, shadow_book
from app.services import portfolio as engine
from tests.test_advice import make_report, stub_chat  # noqa: F401  (a fixture)
from tests.test_review_1222_advisor import REPORT_DAY, TODAY, line, moves, trade


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})
    monkeypatch.setattr(market_data, "get_history", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(market_data, "get_close_series", lambda tickers, start: pd.DataFrame())
    monkeypatch.setattr(market_data, "get_quotes", lambda tickers: {})


@pytest.fixture()
def watched(db_session):
    db_session.add(WatchlistItem(ticker="AAA"))
    db_session.commit()
    return db_session


def weekday(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


PRINT = weekday(TODAY + timedelta(days=24))
AFTER = f"- AAA (Alpha) — buy ~$100 after the {PRINT} print, only if sales grow 8% or better, from USD cash"


def extract(db, bottom: str, days_ago: float = 0):
    report = moves(db, bottom, days_ago)
    advice.extract_in_order(db, report)
    return report


def rows(db):
    return advice.scorecard(db)[0]


# ---------- reading the line ----------


@pytest.mark.parametrize(
    "rest, waits",
    [
        ("buy ~$100 after the 2026-12-10 print", (date(2026, 12, 10), date(2026, 12, 11))),
        # The first day it can be done is a trading day.
        ("buy ~$100 after the 2026-12-11 print", (date(2026, 12, 11), date(2026, 12, 14))),
        ("buy ~$100 after the Dec 10 print", (date(2026, 12, 10), date(2026, 12, 11))),
        ("buy ~$100 after the Jan 12 print", (date(2027, 1, 12), date(2027, 1, 13))),
        # Restated the day after: the print that just was, not next year's.
        ("buy ~$100 after the Nov 30 print", (date(2026, 11, 30), date(2026, 12, 1))),
        ("buy ~$100 after the first-quarter print on 2026-12-10", (date(2026, 12, 10), date(2026, 12, 11))),
        # "Not before" a day allows the day, "not before the print" does not.
        ("buy ~$100, not before 2026-12-10", (date(2026, 12, 10), date(2026, 12, 10))),
        ("buy ~$100, not before the 2026-12-10 print", (date(2026, 12, 10), date(2026, 12, 11))),
        ("buy ~$100 after the 2026-12-10 print; window to 2026-12-18", (date(2026, 12, 10), date(2026, 12, 11))),
        # An earlier date beside it is a remark, not a deadline.
        ("buy ~$100 after the 2026-12-10 print, behind the 2026-12-08 vote", (date(2026, 12, 10), date(2026, 12, 11))),
        # Looked at again after the date, or one of two ways in.
        ("buy ~$100 toward sup 39.50 from cash; reassessed after the 2026-12-10 results", None),
        ("buy ~$100 in the 38-40 zone or after the 2026-12-10 print", None),
        # A leg for now, or a deadline: an order today.
        ("buy ~$200, half now toward sup 39.50, half after the 2026-12-10 print", None),
        ("trim to 5%, one half now, the other after the 2026-12-10 print", None),
        ("trim to 5% before the 2026-12-10 print", None),
        ("buy ~$100 toward sup 39.50 by 2026-12-10", None),
        ("buy ~$100, from cash", None),
        # A date that belongs to the reason is evidence.
        ("buy ~$100, from cash — because orders doubled after the 2026-11-05 print", None),
    ],
)
def test_what_a_line_waits_for(rest, waits):
    call = line(rest)
    assert advice.wait_of(call["rationale"], REPORT_DAY) == waits
    assert call["waits_for"] == (waits[0] if waits else None)


@pytest.mark.parametrize(
    "rest, conditional",
    [
        ("buy ~$100 after the 2026-12-10 print, only if sales grow 8%", True),
        ("buy ~$100, provided the dividend stands", True),
        ("trim to 5% if it closes under 39.50", True),
        ("buy ~$100 from cash, void if the 12.00 level breaks first", False),
        ("buy ~$100 toward sup 39.50 if offered, from cash", False),
        ("buy ~$100 from cash, or from a sale if that fills first", False),
        ("buy ~$100, from cash — because it pays even if rates fall", False),
        ("buy ~$100, from cash", False),
    ],
)
def test_a_condition_is_seen(rest, conditional):
    assert advice.is_conditional(line(rest)["rationale"]) is conditional


def test_the_reason_is_kept_apart_from_the_terms():
    call = line(
        "buy ~$100 toward sup 39.50 by 2026-12-10, funded by the next deposit — because orders "
        "grew 12%, cash covers the debt and it trades at 11 times earnings since 2026-11-05."
    )
    assert (call["size"], call["level"], call["horizon"]) == ("~$100", 39.50, date(2026, 12, 10))
    terms, reason = advice.split_reason(call["rationale"])
    assert terms == "toward sup 39.50 by 2026-12-10, funded by the next deposit"
    assert reason.startswith("orders grew 12%") and reason.endswith("since 2026-11-05")
    assert advice.funding_of(call["rationale"]) == "next deposit"
    # Without other terms the reason still reads as one.
    assert advice.split_reason(line("exit — because the thesis broke")["rationale"]) == ("", "the thesis broke")
    # A price or an amount in the reason is no anchor and no size.
    bare = line("buy, from cash — because it fell to $40 at 39.50")
    assert (bare["size"], bare["level"]) == ("", None)


def test_the_moves_desk_is_asked_for_the_reason():
    assert "'— because …'" in advisor.MOVES_SYSTEM
    assert "'— because …'" not in advisor.REVIEW_SYSTEM + advisor.JOURNAL_SYSTEM


# ---------- the row on the Today table ----------


def test_a_waiting_call_gets_its_days_after_the_date(watched, stub_chat):
    extract(watched, AFTER)
    [row] = get_today(watched).calls
    first = weekday(PRINT + timedelta(days=1))
    assert (row.waits_for, row.act_from) == (PRINT, first)
    assert row.act_by == first + timedelta(days=14)
    assert (row.status, row.outcome, row.conditional) == ("open", "waiting", True)
    assert row.note.startswith("Waits for ")
    assert row.terms == f"after the {PRINT} print, only if sales grow 8% or better, from USD cash"
    assert advisor.open_book_line(watched) == f"AAA buy (waits for {PRINT})"
    overall = advice.scorecard(watched)[2]
    assert (overall.open_calls, overall.not_acting_calls) == (1, 0)  # waiting costs nothing
    assert f"WAITS for {PRINT}, not an order yet" in "\n".join(
        advisor._standing_calls_sections(watched, "moves")
    )


def test_once_the_day_is_past_it_is_an_ordinary_open_call(watched, stub_chat):
    print_day = weekday(TODAY - timedelta(days=5))
    extract(watched, f"- AAA (Alpha) — buy ~$100 after the {print_day} print, from cash", 1)
    [row] = rows(watched)
    assert row.act_from <= TODAY and row.outcome == "unacted"


def test_a_date_kept_from_older_wording_is_no_deadline(watched, stub_chat):
    """Rows stored before the change carry the old deadline and price."""
    call = AdviceCall(
        report_id=1, kind="moves", created_at=advisor.datetime.now(advisor.timezone.utc),
        ticker="AAA", action="buy", size_hint="~$100",
        rationale=f"after the {PRINT} print, from cash", horizon_date=PRINT - timedelta(days=20),
    )
    watched.add(call)
    watched.commit()
    [row] = rows(watched)
    assert row.horizon_date is None
    assert row.act_by > PRINT


def test_a_new_date_to_wait_for_drops_the_old_price_and_deadline(watched, stub_chat, monkeypatch):
    monkeypatch.setattr(advice, "_validated_level", lambda ticker, level, *a, **k: level)
    soon = weekday(TODAY + timedelta(days=5))
    extract(watched, f"- AAA (Alpha) — buy ~$100 toward sup 39.50 by {soon}, from cash", 2)
    [before] = rows(watched)
    assert (before.level, before.horizon_date) == (39.50, soon)
    extract(watched, AFTER, 1)
    call = watched.query(AdviceCall).one()  # still the same call
    assert (call.level, call.horizon_date, call.times_affirmed) == (None, None, 2)
    # Restating it with a price keeps that price.
    extract(watched, AFTER.replace("only if", "at 41.00, only if"))
    extract(watched, AFTER)
    assert watched.query(AdviceCall).one().level == 41.00


def test_no_alert_and_no_offer_before_the_date(watched, stub_chat, monkeypatch):
    monkeypatch.setattr(advice, "_validated_level", lambda ticker, level, *a, **k: level)
    extract(watched, AFTER.replace("only if", "at 41.00, only if"))
    advice.sync_level_alerts(watched)
    assert watched.query(Alert).count() == 0
    call = watched.query(AdviceCall).one()
    bars = [(TODAY, 40.0, 42.0, 41.0)]
    assert advice._level_offered(call, bars, TODAY) is False
    assert advice._level_offered(call, [(PRINT + timedelta(days=5), 40.0, 42.0, 41.0)], PRINT + timedelta(days=9))


@pytest.mark.parametrize(
    "rest, level",
    [
        ("buy ~$100 at 41.00, from cash", 41.00),
        ("buy ~$100 at 41.00. Smaller than before", 41.00),
        ("buy ~$100 at 1,318.40, from cash", 1318.40),
        ("buy ~$100 with the yield at 3.5%, from cash", None),
    ],
)
def test_a_price_before_a_comma_is_a_price(rest, level):
    assert line(rest)["level"] == level


# ---------- the second half of a staged buy ----------


def test_the_half_that_waits_is_a_call_of_its_own(watched, stub_chat):
    extract(watched, "- AAA (Alpha) — buy ~$200, from cash", 6)
    trade(watched, "AAA", TxType.BUY, 5, quantity=1)
    extract(watched, "- AAA (Alpha) — buy ~$200, from cash", 4)  # restating what was done
    assert watched.query(AdviceCall).count() == 1
    extract(watched, AFTER, 3)
    done, waiting = sorted(rows(watched), key=lambda r: r.id)
    assert (done.status, waiting.status, waiting.waits_for) == ("followed", "open", PRINT)
    extract(watched, AFTER, 1)  # and it folds into that one from then on
    assert watched.query(AdviceCall).count() == 2
    assert [c.id for c in get_today(watched).calls] == [waiting.id]


def test_restating_a_buy_made_after_the_print_opens_nothing(watched, stub_chat):
    print_day = weekday(TODAY - timedelta(days=6))
    text = f"- AAA (Alpha) — buy ~$100 after the {print_day} print, from cash"
    extract(watched, text, 9)
    trade(watched, "AAA", TxType.BUY, (TODAY - print_day).days - 1, quantity=1)
    extract(watched, text, 0)
    [row] = rows(watched)
    assert row.status == "followed"


# ---------- the journal ----------


def test_the_journal_stands_nothing_down(watched, stub_chat):
    extract(watched, AFTER, 1)
    letter = make_report(
        watched, kind="journal", days_ago=0,
        content="## Bottom line\nOne habit to fix.\n\n- AAA (Alpha) — hold (standing buy stood down)",
    )
    advice.extract_in_order(watched, letter)
    [row] = rows(watched)
    assert (row.status, row.superseded_at) == ("open", None)
    assert letter.calls_extracted_at is not None
    assert stub_chat["calls"] == []  # and no model is asked to read it


# ---------- the money ----------


@pytest.mark.parametrize(
    "text, funding, deposit",
    [
        ("from USD cash", "USD cash", False),
        ("from existing USD cash", "existing USD cash", False),
        ("from cash", "cash", False),
        ("from the MRK exit proceeds", "MRK exit proceeds", False),
        ("funded by the next deposit", "next deposit", True),
        ("from fresh cash", "fresh cash", True),
        ("toward sup 39.50", "", True),
    ],
)
def test_which_buys_the_next_deposit_is_for(text, funding, deposit):
    assert advice.funding_of(text) == funding
    assert advice.waits_for_deposit(funding) is deposit


def test_the_deposit_line_names_only_those(watched, stub_chat, monkeypatch):
    watched.add_all([WatchlistItem(ticker="BBB"), Setting(key="goal_monthly_contribution", value="500")])
    watched.commit()
    monkeypatch.setattr(
        "app.routers.advisor.goal_service.build_goal", lambda db, base: {"plan_tracking": {"planned_monthly": 500.0}}
    )
    extract(watched, AFTER + f"\n- BBB (Beta) — buy ~$50 after the {PRINT} print, funded by the next deposit")
    [mark] = get_today(watched).next_cash.earmarks
    assert (mark.ticker, mark.waits_for) == ("BBB", PRINT)


# ---------- the Adviser's view of each share ----------


def test_the_view_of_a_share_knows_what_its_suggestion_waits_for(watched, stub_chat):
    trade(watched, "AAA", TxType.BUY, 40, quantity=1)
    extract(watched, AFTER)
    holdings = engine.build_holdings(list(watched.query(advice.Transaction)), "USD")
    [row] = playbook.build(watched, "USD", holdings).rows
    assert (row.stance, row.open_call_action, row.waits_for) == ("add", "buy", PRINT)
    assert row.act_from > PRINT and row.act_by > row.act_from


# ---------- the change list and the what-if book ----------


def test_the_change_list_names_a_new_date_to_wait_for():
    before, _ = advice.parse_bottom_line("- AAA — buy ~$100, from cash", REPORT_DAY)
    after, _ = advice.parse_bottom_line("- AAA — buy ~$100 after the 2026-12-10 print, from cash", REPORT_DAY)
    [item], unchanged = advice.diff_calls(before, after)
    assert (item.change, item.note, unchanged) == ("changed", "waits for — → 10 Dec", 0)
    assert advice.diff_calls(after, after) == ([], 1)


def test_the_what_if_book_does_not_buy_early(watched, stub_chat):
    extract(watched, AFTER)
    synthetic, _, skipped = shadow_book.synthetic_trades(rows(watched), [], None)
    assert synthetic == [] and skipped[0].reason.startswith("waits for ")
