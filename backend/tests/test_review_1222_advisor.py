"""The advisor group of the 2026-12-22 code review: order tickets and sizes
(A7), London names in pounds (B12), the deposit plan in the digest (C2), the
call record (D1, D2, D4 to D8), the daily brief (D3) and the low ones (G10 to
G12). The client's half of A7, B12 and G13 is tested beside its components."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.models import (
    AdviceCall,
    AdvisorReport,
    OpenOrder,
    PriceBar,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.services import advice, advisor, market_data, shadow_book
from tests.test_advice import (  # noqa: F401  (stub_chat is a fixture)
    closes_frame,
    enable_llm,
    hold,
    make_report,
    stub_chat,
    stub_closes,
)

TODAY = date.today()
REPORT_DAY = date(2026, 12, 1)


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})
    monkeypatch.setattr(market_data, "get_history", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(market_data, "get_close_series", lambda tickers, start: pd.DataFrame())


def ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def trade(db, ticker, tx_type, days_ago, quantity=10.0, price=100.0, **kw) -> Transaction:
    tx = Transaction(
        ticker=ticker, type=tx_type, date=TODAY - timedelta(days=days_ago),
        quantity=quantity, price=price, **kw,
    )
    db.add(tx)
    db.commit()
    return tx


def moves(db, bottom: str, days_ago: float = 0) -> AdvisorReport:
    return make_report(db, kind="moves", days_ago=days_ago, content="## Bottom line\n" + bottom)


def standing(db, ticker="AAA", action="trim", days_ago=5.0, size="to 5%", **kw) -> AdviceCall:
    call = AdviceCall(
        report_id=999, kind="moves", created_at=ago(days_ago), last_affirmed_at=ago(days_ago),
        ticker=ticker, action=action, size_hint=size, **kw,
    )
    db.add(call)
    db.commit()
    db.refresh(call)
    return call


def line(rest: str) -> dict:
    """The one call the line "- AAA (Alpha) — <rest>" parses to."""
    calls, left = advice.parse_bottom_line(f"- AAA (Alpha) — {rest}", REPORT_DAY)
    assert left == [] and len(calls) == 1, (calls, left)
    return calls[0]


# ---------- A7: what a sale's size makes of it, and sizes read right ----------


@pytest.mark.parametrize(
    "rest, action, size",
    [
        ("sell down to 5%", "trim", "to 5%"),
        ("sell ~$100", "trim", "~$100"),
        ("sell half", "trim", "half"),
        ("sell 1/3 into res 96.80", "trim", "1/3"),
        ("sell 4 shares", "trim", "4 shares"),
        ("sell a quarter now", "trim", "a quarter now"),
        ("sell half, fully valued here", "trim", "half"),
        ("sell ~$100 at the all-time high", "trim", "~$100"),
        ("sell ~30%", "trim", "~30%"),
        ("exit half at market", "trim", "half"),
        ("exit to 5%", "trim", "to 5%"),
        ("exit part of it", "trim", ""),
        ("sell", "exit", ""),
        ("sell at market", "exit", ""),
        ("sell the full position, ~$100", "exit", "full position"),
        ("sell all of it", "exit", "all of it"),
        ("sell all 4 shares", "exit", ""),
        ("exit the remaining half", "exit", ""),
        ("exit the ~8.5% position at market", "exit", "~8.5%"),
        ("exit into res 96.80 (+2.1%)", "exit", "2.1%"),
        ("exit entirely, half the thesis is gone", "exit", "entirely"),
        ("exit full position; half the thesis is gone", "exit", "full position"),
        ("exit to 0%", "exit", "to 0%"),
        ("exit half now, the rest after the print", "exit", "half now"),
        # The money a full exit frees is not its size.
        ("exit at market, freeing ~$310 for BBB", "exit", ""),
        ("exit, ~$310 of proceeds fund BBB", "exit", ""),
        ("exit (~$118) at market", "exit", ""),
        ("trim to 5%", "trim", "to 5%"),
        ("buy ~$100", "buy", "~$100"),
    ],
)
def test_a_sale_with_a_size_is_a_trim_and_without_one_an_exit(rest, action, size):
    call = line(rest)
    assert (call["action"], call["size"]) == (action, size)


def test_the_models_exit_with_a_partial_size_is_a_trim_too():
    answer = (
        '{"calls": [{"ticker": "AAA", "action": "exit", "size": "half"},'
        ' {"ticker": "BBB", "action": "exit", "size": "full position"},'
        ' {"ticker": "CCC", "action": "exit", "size": ""}]}'
    )
    assert [(c["ticker"], c["action"]) for c in advice._parse_calls(answer)] == [
        ("AAA", "trim"), ("BBB", "exit"), ("CCC", "exit"),
    ]


@pytest.mark.parametrize(
    "size, expected",
    [
        ("~$1.5k staged", ("amount", 1500.0, "USD")),
        ("€2k", ("amount", 2000.0, "EUR")),
        ("~CHF 1.2k", ("amount", 1200.0, "CHF")),
        ("~1.5k usd", ("amount", 1500.0, "USD")),
        ("1,200 shares", ("shares", 1200.0, "")),
        ("1.2k shares", ("shares", 1200.0, "")),
        ("three quarters", ("fraction", 0.75, "")),
        ("a quarter", ("fraction", 0.25, "")),
        ("$100 kept small", ("amount", 100.0, "USD")),
    ],
)
def test_sizes_in_thousands(size, expected):
    assert shadow_book.parse_size(size) == expected


def test_a_size_in_thousands_reaches_the_row_whole():
    assert line("buy ~$1.5k staged")["size"] == "~$1.5k staged"
    assert line("trim 1,200 shares")["size"] == "1,200 shares"


def test_the_shadow_book_sells_the_stated_part_of_an_exit(db_session):
    """A row stored as "exit" with a partial size, from before the parser
    called it a trim."""
    from app.schemas import AdviceCallOut

    trade(db_session, "AAA", TxType.BUY, 100)
    call = standing(db_session, action="exit", size="half", price_at_call=100.0)
    row = AdviceCallOut.model_validate(call)
    synthetic, _, _ = shadow_book.synthetic_trades(
        [row], list(db_session.query(Transaction)), None
    )
    assert [t.quantity for t in synthetic] == [5.0]


# ---------- D4: a date the call waits for is not its deadline ----------


@pytest.mark.parametrize(
    "rest, horizon",
    [
        ("buy ~$100 after the 2026-12-10 earnings print", None),
        ("buy ~$100 post the 2026-12-10 print", None),
        ("buy ~$100 following 2026-12-10 earnings", None),
        ("buy ~$100 once it reports on 2026-12-10", None),
        ("trim to 5%, one half now, the other after the 2026-12-10 print", None),
        ("buy ~$100, not before 2026-12-10", None),
        ("buy ~$100, not before the Dec 10 print", None),
        # Still deadlines.
        ("trim to 5% before the 2026-12-10 print", date(2026, 12, 10)),
        ("trim to 5% ahead of earnings 2026-12-10", date(2026, 12, 10)),
        ("buy ~$100 after the 2026-12-10 print; window to 2026-12-18", date(2026, 12, 18)),
        ("buy ~$100 after the pullback, by 2026-12-18", date(2026, 12, 18)),
        ("buy ~$100 after a dip into earnings 2026-12-10", date(2026, 12, 10)),
        ("trim to 5%, no later than 2026-12-10, not after", date(2026, 12, 10)),
        ("trim to 5%, not after 2026-12-10", date(2026, 12, 10)),
        ("trim to 5% before the Dec 10 print", date(2026, 12, 10)),
    ],
)
def test_a_date_the_call_waits_for_is_not_a_deadline(rest, horizon):
    assert line(rest)["horizon"] == horizon


def test_buying_after_the_print_as_told_is_following(db_session, stub_chat):
    db_session.add(WatchlistItem(ticker="AAA"))
    db_session.commit()
    print_day = TODAY - timedelta(days=3)
    advice.extract_in_order(
        db_session, moves(db_session, f"- AAA (Alpha) — buy ~$100 after the {print_day} earnings print", 6)
    )
    trade(db_session, "AAA", TxType.BUY, 2, quantity=1)
    [(call, judged)] = advice.judged_offline(db_session)
    assert call.horizon_date is None
    assert (judged.status, judged.followed) == ("followed", "yes")


# ---------- D7: wordings of the bottom line ----------


@pytest.mark.parametrize(
    "text",
    [
        "- **AAA (Alpha)** — buy ~$100, from cash",
        "- **AAA (Alpha) — buy ~$100**, from cash",
        "- **AAA** (Alpha) — buy ~$100, from cash",
        "- **AAA (Alpha):** buy ~$100, from cash",
        "- **AAA (Alpha)** — **buy ~$100**, from cash",
        "- __AAA (Alpha)__ — buy ~$100, from cash",
        "- `AAA` (Alpha) — buy ~$100, from cash",
        "1. **AAA (Alpha)** — buy ~$100, from cash",
        "- AAA (Alpha), buy ~$100, from cash",
    ],
)
def test_bold_and_punctuation_around_a_name_do_not_hide_the_call(text):
    calls, left = advice.parse_bottom_line(text, REPORT_DAY)
    assert left == []
    [call] = calls
    assert (call["ticker"], call["name"], call["action"], call["size"]) == ("AAA", "Alpha", "buy", "~$100")
    assert call["rationale"] == "from cash"
    # The lens's own memory of the line reads the same shape.
    assert advisor._memory_bottom_lines("moves", text)[1] == text


def test_a_name_with_its_own_parenthesis_and_the_prose_around_calls():
    calls, _ = advice.parse_bottom_line("- AAA (Alpha Inc. (Class B)) — trim to 5%", REPORT_DAY)
    assert (calls[0]["ticker"], calls[0]["name"]) == ("AAA", "Alpha Inc. (Class B)")
    calls, left = advice.parse_bottom_line("AAA — sell-side targets keep rising", REPORT_DAY)
    assert calls == [] and len(left) == 1


@pytest.mark.parametrize(
    "rest, size, value",
    [
        ("trim from 8.2% to 6%", "to 6%", 6.0),
        ("trim 8.2% to ~6%", "to ~6%", 6.0),
        ("trim from 8.2% → 6%", "to 6%", 6.0),
        ("trim from ~8.2% down to 6% weight", "to 6% weight", 6.0),
        ("trim ~8.2%", "~8.2%", None),
    ],
)
def test_the_target_weight_wins_over_the_weight_it_starts_from(rest, size, value):
    call = line(rest)
    assert call["size"] == size
    assert shadow_book.parse_size(call["size"])[1] == value


def test_an_anchor_with_its_currency_is_read():
    assert line("buy ~€100 at €78.40")["level"] == 78.40
    assert line("trim to 5% into res €96.80")["level"] == 96.80
    assert line("buy ~CHF 100 toward sup CHF 1,078.40")["level"] == 1078.40


def test_a_stray_sentence_costs_no_parsed_call(db_session, stub_chat):
    """The cap belongs to the calls the model extracted: nine lines written as
    the contract asks are nine calls, with or without a stray line."""
    enable_llm(db_session)
    names = [f"AA{c}" for c in "ABCDEFGHI"]
    db_session.add_all([WatchlistItem(ticker=n) for n in names])
    db_session.commit()
    stub_chat["answers"] = ['{"calls": []}']
    lines = "\n".join(f"- {n} (Co {n}) — buy ~$100" for n in names)
    advice.extract_in_order(
        db_session, moves(db_session, lines + "\nIf cash allows, AAZ is the next name to buy.")
    )
    assert len(stub_chat["calls"]) == 1
    assert sorted(c.ticker for c in db_session.query(AdviceCall)) == names


# ---------- D6: one call per ticker and side in a report ----------


def test_two_lines_on_one_ticker_open_one_call(db_session, stub_chat):
    db_session.add(WatchlistItem(ticker="AAA"))
    db_session.commit()
    n = advice.extract_for_report(
        db_session,
        moves(db_session, "- AAA (Alpha) — buy ~$100, from cash\n- AAA (Alpha) — buy ~$50 more, from the next deposit"),
    )
    [call] = db_session.query(AdviceCall).all()
    assert n == 1 and call.size_hint == "~$100"  # the first line ranks higher


def test_both_sides_of_one_ticker_leave_one_open_call(db_session, stub_chat):
    """The second line withdraws the first, as it does across two reports."""
    hold(db_session, "AAA")
    advice.extract_for_report(
        db_session, moves(db_session, "- AAA (Alpha) — trim to 5%\n- AAA (Alpha) — buy ~$100 at 85.00")
    )
    states = {c.action: j.status for c, j in advice.judged_offline(db_session)}
    assert states == {"trim": "reversed", "buy": "open"}


# ---------- D1: a decline stays closed without new evidence ----------


def _declined(db, days_ago=4, **kw) -> AdviceCall:
    call = standing(db, declined_at=ago(days_ago), declined_reason="I like it", **kw)
    return call


@pytest.mark.parametrize("between", ["hold; the investor declined the trim", "watch"])
def test_a_hold_line_does_not_reopen_a_declined_call(db_session, stub_chat, between):
    hold(db_session, "AAA")
    call = _declined(db_session, action="buy" if between == "watch" else "trim", size="")
    again = "buy ~$100" if between == "watch" else "trim to 5%"
    advice.extract_in_order(db_session, moves(db_session, f"- AAA (Alpha) — {between}", 2))
    advice.extract_in_order(db_session, moves(db_session, f"- AAA (Alpha) — {again}", 1))
    [(row, judged)] = advice.judged_offline(db_session)
    assert row.id == call.id and judged.status == "declined"
    assert row.superseded_at is None


def test_a_declined_call_stood_down_before_the_fix_is_still_closed(db_session, stub_chat):
    hold(db_session, "AAA")
    _declined(db_session, superseded_at=ago(2))
    advice.extract_in_order(db_session, moves(db_session, "- AAA (Alpha) — trim to 5%"))
    assert db_session.query(AdviceCall).count() == 1


def test_a_trade_on_its_side_ends_a_decline(db_session, stub_chat):
    """Declined, then sold after all: the row reads as followed, so a hold
    stands it down and a restatement folds, as on any executed call."""
    hold(db_session, "AAA")
    call = _declined(db_session)
    trade(db_session, "AAA", TxType.SELL, 3, quantity=2)
    advice.extract_in_order(db_session, moves(db_session, "- AAA (Alpha) — trim to 4%", 2))
    db_session.refresh(call)
    assert call.size_hint == "to 4%" and call.times_affirmed == 2
    advice.extract_in_order(db_session, moves(db_session, "- AAA (Alpha) — hold", 1))
    db_session.refresh(call)
    assert call.superseded_at is not None


def _bars(db, ticker, lows: dict[int, float]):
    """Stored bars by days ago: {days_ago: low}, closing half a point higher."""
    for back, low in lows.items():
        db.add(PriceBar(ticker=ticker, date=TODAY - timedelta(days=back), low=low,
                        close=low + 0.5, high=low + 1))
    db.commit()


def test_an_anchor_already_on_offer_before_the_decline_is_not_new_evidence(db_session):
    call = _declined(db_session, days_ago=2, action="buy", size="~$100", level=85.0)
    since = TODAY - timedelta(days=2)
    _bars(db_session, "AAA", {8: 84.0, 6: 84.0, 4: 84.0, 2: 84.0, 1: 84.0, 0: 84.0})
    assert advice.new_evidence_since(db_session, call, since, TODAY) is None


def test_an_anchor_first_offered_after_the_decline_is_new_evidence(db_session):
    call = _declined(db_session, days_ago=2, action="buy", size="~$100", level=85.0)
    since = TODAY - timedelta(days=2)
    # On offer weeks before the call was made says nothing about this one.
    _bars(db_session, "AAA", {12: 84.0, 6: 86.0, 4: 86.0, 2: 86.0, 1: 84.9})
    assert advice.new_evidence_since(db_session, call, since, TODAY) == "the anchor level 85.00 was offered"


# ---------- D5: acting on a call, read right ----------


def _followed_state(db) -> tuple[str, str]:
    [(_, judged)] = advice.judged_offline(db)
    return judged.status, judged.followed


def test_a_late_linked_sale_of_everything_followed_the_exit(db_session):
    trade(db_session, "AAA", TxType.BUY, 100)
    call = standing(db_session, action="exit", size="full position", days_ago=20)
    trade(db_session, "AAA", TxType.SELL, 2, advice_call_id=call.id)  # act-by was 6 days ago
    assert _followed_state(db_session) == ("followed", "yes")


def test_buying_a_little_back_does_not_undo_the_exit(db_session):
    trade(db_session, "AAA", TxType.BUY, 100)
    standing(db_session, action="exit", size="full position", days_ago=10)
    trade(db_session, "AAA", TxType.SELL, 9)
    trade(db_session, "AAA", TxType.BUY, 1, quantity=2)
    assert _followed_state(db_session) == ("followed", "yes")


def test_a_trim_that_sold_part_and_an_exit_that_did_not_finish(db_session):
    trade(db_session, "AAA", TxType.BUY, 100)
    call = standing(db_session, action="exit", size="full position", days_ago=10)
    trade(db_session, "AAA", TxType.SELL, 9, quantity=4)
    trade(db_session, "AAA", TxType.SELL, 5, quantity=4)
    assert _followed_state(db_session) == ("followed", "partial")
    call.action = "trim"
    db_session.commit()
    assert _followed_state(db_session) == ("followed", "yes")


@pytest.mark.parametrize("status, followed", [("open", "order"), ("filled", "yes")])
def test_an_order_placed_for_the_call_counts_after_its_act_by_day(db_session, status, followed):
    call = standing(db_session, action="buy", size="~$100", days_ago=20)
    db_session.add(
        OpenOrder(ticker="AAA", side="BUY", quantity=1, limit_price=90, placed_at=TODAY,
                  status=status, resolved_at=ago(0) if status == "filled" else None,
                  advice_call_id=call.id)
    )
    db_session.commit()
    [(_, judged)] = advice.judged_offline(db_session)
    assert (judged.followed, judged.acted_on) == (followed, TODAY)
    assert judged.order_id is not None


def test_an_unlinked_order_after_the_act_by_day_still_does_not_count(db_session):
    standing(db_session, action="buy", size="~$100", days_ago=20)
    db_session.add(OpenOrder(ticker="AAA", side="BUY", quantity=1, limit_price=90, placed_at=TODAY))
    db_session.commit()
    assert _followed_state(db_session)[1] == "no"


# ---------- D2: what lands while a report is being written ----------


def test_what_is_recorded_while_a_report_is_written_reaches_the_next_one(
    db_session, stub_market, stub_signals, monkeypatch
):
    from app.services import investor_notes, llm_providers

    enable_llm(db_session)
    for ticker in ("AAA", "BBB"):
        trade(db_session, ticker, TxType.BUY, 200, created_at=ago(30))
        stub_market["quotes"][ticker] = {"price": 100.0, "prev_close": 99.0}
    call = standing(db_session, "BBB", "trim", days_ago=1)
    seen = {}

    def slow_chat(db, model, system, user, schema=None, **kw):
        # Minutes pass between the digest and the answer: the investor acts.
        seen["digest"] = user
        seen["asked"] = datetime.now(timezone.utc)
        trade(db_session, "AAA", TxType.SELL, 0, quantity=10)
        advice.dispute_call(db_session, call.id, "too early")
        investor_notes.create_note(db_session, "BBB", "hold through the print", False)
        return "## Bottom line\n- BBB (Beta) — trim to 5%"

    monkeypatch.setattr(llm_providers, "chat", slow_chat)
    report = advisor.generate(db_session, "moves")
    db_session.refresh(report)

    assert "- AAA (" in seen["digest"].split("HOLDINGS (by weight")[1]  # it saw AAA held
    assert advice._naive_dt(report.created_at) <= advice._naive_dt(seen["asked"])
    assert advisor.material_change(db_session, "moves").startswith("1 trade(s) recorded since")
    digest = advisor.build_digest(db_session, "moves")
    assert "Trades recorded since (1):" in digest and "SELL 10.0000 @ 100.00" in digest
    # The report could not have answered the dispute or read the note.
    db_session.refresh(call)
    assert call.dispute_answered_at is None
    assert '"hold through the print"' in digest
    assert investor_notes.pending_wake(db_session, "moves", report.created_at)
    # Its own calls carry its stamp, so deleting it takes them back exactly.
    assert advice._naive_dt(call.last_affirmed_at) == advice._naive_dt(report.created_at)


# ---------- D8: a deleted report gives its notes back ----------


def test_deleting_a_report_gives_its_notes_back(db_session):
    from app.services import investor_notes

    note = investor_notes.create_note(db_session, "AAA", "do not add before March", False)
    first = moves(db_session, "- nothing")
    investor_notes.acknowledge(db_session, investor_notes.carried(db_session, "moves"), first)
    review = make_report(db_session, kind="review")
    investor_notes.acknowledge(db_session, investor_notes.carried(db_session, "review"), review)
    assert note.acknowledged_by == f"moves:{first.id},review:{review.id}"

    first_id = first.id
    advisor.delete_report(db_session, first_id)
    db_session.refresh(note)
    assert [n.id for n in investor_notes.carried(db_session, "moves")] == [note.id]
    # The review that carried it too is now its acknowledgement.
    assert note.acknowledged_by == f"review:{review.id}"
    assert note.acknowledged_report_id == review.id
    assert advice._naive_dt(note.acknowledged_at) == advice._naive_dt(review.created_at)

    advisor.delete_report(db_session, review.id)
    db_session.refresh(note)
    assert (note.acknowledged_by, note.acknowledged_report_id, note.acknowledged_at) == ("", None, None)


def test_a_reused_report_id_of_another_lens_keeps_the_mark(db_session):
    """Ids are reused after a delete, so a mark is a kind and an id."""
    from app.services import investor_notes

    note = investor_notes.create_note(db_session, "AAA", "do not add before March", False)
    note.acknowledged_by, note.acknowledged_report_id = "moves:1", 1
    db_session.commit()
    review = make_report(db_session, kind="review")
    assert review.id == 1
    advisor.delete_report(db_session, review.id)
    db_session.refresh(note)
    assert (note.acknowledged_by, note.acknowledged_report_id) == ("moves:1", 1)


# ---------- G10: which of the investor's numbers are levels ----------


@pytest.mark.parametrize(
    "text, price, expected",
    [
        ("wait 2 weeks after the print", 100.0, []),
        ("wait for Q3, then the mid 80s", 95.0, [(83.0, 87.0)]),
        ("I hold 3 of these since 2025", 95.0, []),
        ("add at 85, stop under 70", 95.0, [(84.575, 85.425), (69.65, 70.35)]),
        ("83-87", 95.0, [(83.0, 87.0)]),
        ("add at 85", None, []),  # no price to check it against
        ("add at 85", 20.0, []),
    ],
)
def test_a_number_is_a_level_only_near_the_names_price(text, price, expected):
    assert advice.plausible_levels(text, price) == [pytest.approx(r) for r in expected]


def test_the_digest_keeps_separate_numbers_separate(db_session, stub_market, stub_signals):
    from app.services import investor_notes

    trade(db_session, "AAA", TxType.BUY, 200)
    stub_market["quotes"]["AAA"] = {"price": 100.0, "prev_close": 99.0}
    call = standing(db_session, days_ago=1)
    advice.dispute_call(db_session, call.id, "wait 2 weeks: the mid 80s, or 95 at worst")
    investor_notes.create_note(db_session, "AAA", "3 reports in, still nothing", False)
    digest = advisor.build_digest(db_session, "moves")
    assert "[investor level 83.00–87.00 or 94.53–95.47: valid provenance" in digest
    assert digest.count("investor level") == 1  # nothing beside the note


def test_a_count_in_a_dispute_does_not_vouch_for_a_level(db_session, stub_chat, monkeypatch):
    hold(db_session, "AAA")
    stub_closes(monkeypatch, closes_frame(30, {"AAA": (100.0, 100.0)}))
    call = standing(db_session, days_ago=1, disputed_at=ago(0.5), dispute="wait 2 weeks")
    advice.extract_in_order(db_session, moves(db_session, "- AAA (Alpha) — trim to 5% at 2.00"))
    db_session.refresh(call)
    assert call.level is None


# ---------- G11: passed events, held names, local days ----------


def test_a_passed_event_is_not_the_next_one(db_session, stub_market, stub_signals):
    from app.services import playbook, watchlist_zones

    bit = watchlist_zones.digest_bit(100.0, None, None, 80.0, "Q3 earnings", TODAY - timedelta(days=1))
    assert bit == " | invalidation <80.00"
    assert "next event: Q4 earnings" in watchlist_zones.digest_bit(
        100.0, None, None, None, "Q4 earnings", TODAY
    )
    trade(db_session, "AAA", TxType.BUY, 200)
    stub_market["quotes"]["AAA"] = {"price": 100.0, "prev_close": 99.0}
    db_session.add(
        WatchlistItem(ticker="AAA", next_event="Q3 earnings", next_event_date=TODAY - timedelta(days=40))
    )
    db_session.commit()
    [row] = playbook.build(db_session, "USD").rows
    assert (row.next_event, row.next_event_date) == (None, None)


def test_the_watchlist_section_says_which_names_are_held(db_session, stub_market, stub_signals):
    trade(db_session, "AAA", TxType.BUY, 200)
    stub_market["quotes"] = {"AAA": {"price": 100.0, "prev_close": 99.0}, "BBB": {"price": 50.0, "prev_close": 50.0}}
    db_session.add_all([WatchlistItem(ticker="AAA"), WatchlistItem(ticker="BBB")])
    db_session.commit()
    block = advisor.build_digest(db_session, "review").split("WATCHLIST (")[1].split("NEWS CONTEXT")[0]
    assert block.startswith("researched names; HELD = also in HOLDINGS above)")
    lines = {ln.split(":")[0]: ln for ln in block.splitlines() if ln.startswith("- ")}
    assert "| HELD" in lines["- AAA"] and "HELD" not in lines["- BBB"]


@pytest.fixture
def paris(monkeypatch):
    import os
    import time

    saved = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    if saved is None:
        monkeypatch.delenv("TZ")
    else:
        monkeypatch.setenv("TZ", saved)
    time.tzset()


def test_stamps_after_local_midnight_read_as_their_local_day(db_session, paris):
    """23:30 UTC in a Paris winter is half past midnight, the next day."""
    just_after = datetime(2026, 1, 14, 23, 30, tzinfo=timezone.utc)
    prev = make_report(db_session, content="## Bottom line\n- AAA (Alpha) — buy ~$100 by Jan 14")
    new = make_report(db_session, content="## Bottom line\n- AAA (Alpha) — buy ~$100 by Jan 14")
    prev.created_at = datetime(2026, 1, 14, 12, 0, tzinfo=timezone.utc)
    new.created_at = just_after
    db_session.commit()
    # Written on the 15th, "Jan 14" can only be next year's.
    assert "window 14 Jan → 14 Jan" in advice.diff_bottom_lines(prev, new).summary

    call = standing(db_session, days_ago=1)
    call.created_at = call.last_affirmed_at = datetime(2026, 1, 9, 23, 30, tzinfo=timezone.utc)
    db_session.commit()
    # Affirmed on Saturday the 10th: Tuesday the 13th is the second silent
    # trading day, Wednesday the third.
    silent = [datetime(2026, 1, 12, 23, 30), datetime(2026, 1, 13, 22, 30)]
    assert advice._silent_since(call, silent) is None
    assert advice._silent_since(call, silent + [datetime(2026, 1, 13, 23, 30)]) == date(2026, 1, 13)


# ---------- B12: London names quoted in pence ----------


@pytest.fixture
def london(db_session, stub_market, monkeypatch):
    """LLL.L at 1,000 pence for two months, reported as pence by Yahoo."""
    from app.services import fx

    idx = pd.date_range(TODAY - timedelta(days=60), TODAY, freq="D")
    stub_market["closes"] = pd.DataFrame({"LLL.L": 1000.0, "AAA": 100.0, "SPY": 500.0}, index=idx)
    stub_market["info"] = {"LLL.L": {"currency": "GBp"}, "AAA": {"currency": "USD"}}
    stub_market["quotes"] = {
        "LLL.L": {"price": 1000.0, "prev_close": 1000.0},
        "AAA": {"price": 100.0, "prev_close": 100.0},
    }
    monkeypatch.setattr(fx, "get_rate", lambda a, b: 1.0)
    monkeypatch.setattr(fx, "get_rate_series", lambda a, b, s: None)
    fx.ticker_currency("LLL.L")
    trade(db_session, "AAA", TxType.BUY, 50)
    db_session.add(WatchlistItem(ticker="LLL.L"))
    db_session.commit()
    return stub_market


def _pence_call(db, **kw) -> AdviceCall:
    fields = dict(size="~£100", level=950.0, price_at_call=1000.0, currency="GBP", days_ago=5)
    return standing(db, "LLL.L", "buy", **(fields | kw))


def test_every_reader_of_a_pence_call_shows_pounds(db_session, london):
    from app.models import Alert
    from app.routers.advisor import get_today
    from app.services import calendar

    call = _pence_call(db_session)
    [row] = advice.scorecard(db_session)[0]
    assert (row.price_at_call, row.level, row.currency) == (10.0, 9.5, "GBP")
    assert "Anchor 9.50 not offered yet" in row.note

    today = get_today(db_session)
    assert today.calls[0].level == 9.5
    assert today.quotes["LLL.L"].price == 10.0
    assert today.quotes["LLL.L"].to_level_pct == pytest.approx(-5.0)

    digest = advisor.build_digest(db_session, "moves")
    assert "anchor 9.50 (not offered yet)" in digest
    [event] = [e for e in calendar.build_calendar(db_session)["events"] if e.get("call_id") == call.id]
    assert "at 9.50" in event["label"] and event["level"] == 9.5

    # The alert was right already, and is not converted twice.
    advice.sync_level_alerts(db_session)
    assert db_session.query(Alert).one().threshold == 9.5
    # Nothing was rewritten.
    db_session.refresh(call)
    assert (call.price_at_call, call.level) == (1000.0, 950.0)


def test_the_shadow_book_buys_the_stated_amount_of_a_pence_name(db_session, london):
    _pence_call(db_session)
    out = shadow_book.build(db_session, "USD", "SPY")
    assert [(a.quantity, a.price, a.currency) for a in out.applied] == [(10.0, 10.0, "GBP")]


def test_new_evidence_on_a_pence_call_compares_like_with_like(db_session, london):
    call = _pence_call(db_session, declined_at=ago(3), declined_reason="no")
    _bars(db_session, "LLL.L", {6: 990.0, 3: 990.0, 1: 940.0})
    digest = advisor.build_digest(db_session, "moves")
    assert "NEW EVIDENCE since: the anchor level 9.50 was offered" in digest
    assert advice.new_evidence_since(db_session, call, TODAY - timedelta(days=3), TODAY)


@pytest.mark.parametrize("stated", ["9.50", "950.00"])
def test_a_level_in_pounds_or_pence_is_stored_in_the_quotes_unit(
    db_session, london, stub_chat, monkeypatch, stated
):
    """The digest now shows support and resistance in pounds, like the price;
    an older report may still say pence."""
    from tests.test_advice import _stub_levels

    _stub_levels(monkeypatch, [950.0])
    advice.extract_in_order(
        db_session, moves(db_session, f"- LLL.L (Lima) — buy ~£100 toward sup {stated}")
    )
    call = db_session.query(AdviceCall).one()
    assert (call.level, call.price_at_call) == (950.0, 1000.0)


def test_the_digests_swing_levels_are_in_the_shown_currency(db_session, london):
    sig = {"support": {"level": 950.0, "distance_pct": -5.0, "touches": 2}, "resistance": None}
    assert advisor._sr_bit(sig, "LLL.L") == ", sup 9.50 (-5.0%, 2×)"
    assert advisor._sr_bit(sig, "AAA") == ", sup 950.00 (-5.0%, 2×)"


def test_an_investors_level_in_pounds_vouches_for_a_pence_name(db_session, london, stub_chat, monkeypatch):
    from app.services import investor_notes
    from tests.test_advice import _stub_levels

    _stub_levels(monkeypatch, [990.0])
    investor_notes.create_note(db_session, "LLL.L", "I'd buy at 9.20", False)
    assert "[investor level 9.15–9.25" in advisor.build_digest(db_session, "moves")
    advice.extract_in_order(db_session, moves(db_session, "- LLL.L (Lima) — buy ~£100 at 9.20"))
    assert db_session.query(AdviceCall).one().level == pytest.approx(920.0)


# ---------- C2: the digest's deposit plan is the Goal page's ----------


def test_the_deposit_plan_in_the_digest_is_the_goal_pages(db_session, stub_market, stub_signals):
    """A target date needs less a month from the wealth that includes the
    outside assets; the digest asked for the broker-only amount."""
    from app.models import CashFlow, GoalPlan, OtherAsset, OtherAssetValue, Setting
    from app.services import goal

    trade(db_session, "AAA", TxType.BUY, 200)
    stub_market["quotes"]["AAA"] = {"price": 100.0, "prev_close": 99.0}
    db_session.add_all([
        Setting(key="base_currency", value="USD"),
        Setting(key="goal_target_amount", value="200000"),
        Setting(key="goal_target_date", value=f"{TODAY.year + 4}-06"),
        CashFlow(date=TODAY - timedelta(days=200), currency="USD", amount=1000),
        OtherAsset(id=1, name="Savings", kind="savings", currency="USD"),
        OtherAssetValue(asset_id=1, date=TODAY - timedelta(days=200), value=100_000),
    ])
    db_session.commit()
    page = goal.build_goal(db_session, "USD")
    only = goal.build_goal(db_session, "USD", include_outside=False)
    assert page["plan_tracking"]["planned_monthly"] < only["plan_tracking"]["planned_monthly"]

    digest = advisor.build_digest(db_session, "moves")
    plan = page["plan_tracking"]
    assert f"the plan deposits {plan['planned_monthly']:,.2f} USD a month" in digest
    assert f"{plan['this_month_remaining']:,.2f} USD still due this month" in digest
    assert f"{plan['shortfall']:,.2f} USD behind plan" in digest
    assert f"assumed contribution: {page['assumed_monthly_contribution']:,.2f}/mo" in digest
    # The wealth lines stay the broker's, and reading them records nothing.
    assert f"progress: {only['progress_pct']:,.2f}%" in digest
    assert f"{page['total_wealth']:,.2f}" not in digest
    assert db_session.query(GoalPlan).count() == 0


# ---------- D3: the brief names the session its moves belong to ----------


def _tape(db, stub_market, quotes: dict[str, dict]) -> str:
    from app.models import NewsArticle
    from app.services import daily_brief

    for ticker in quotes:
        trade(db, ticker, TxType.BUY, 200)
    db.add(NewsArticle(ticker="MARKET", url="u", title="t", content="c", fetched_at=ago(0)))
    db.commit()
    stub_market["quotes"] = quotes
    stub_market["info"] = {
        t: {"currency": "USD", "sector": s} for t, s in zip(quotes, ("Technology", "Energy"))
    }
    pack = daily_brief.compose(db)
    return pack[pack.index("TAPE") - 20 : pack.index("OWNED SECTORS")]


def _closed(price: float, day: date) -> dict:
    return {"price": price, "prev_close": 100.0, "close": price, "session": "closed",
            "session_date": day.isoformat()}


def test_the_tape_of_an_earlier_session_names_its_date(db_session, stub_market):
    day = TODAY - timedelta(days=1)
    tape = _tape(db_session, stub_market, {"AAA": _closed(120.0, day), "BBB": _closed(110.0, day)})
    lines = [ln for ln in tape.splitlines() if ln.startswith("- ") and "%" in ln]
    assert len(lines) == 3 and not any("today" in ln for ln in lines)
    assert f"LAST SESSION'S TAPE ({day:%A} {day.isoformat()}" in tape
    assert f"- Whole book: +15.0% on {day.isoformat()}" in tape
    assert f": +20.0% on {day.isoformat()}" in tape


def test_a_market_still_closed_beside_one_that_is_open(db_session, stub_market):
    """European names trade while the US has not opened: each line says which."""
    day = TODAY - timedelta(days=1)
    open_now = {"price": 101.0, "prev_close": 100.0, "close": 100.0, "session": "regular",
                "session_date": TODAY.isoformat()}
    tape = _tape(db_session, stub_market, {"AAA": _closed(120.0, day), "BBB": open_now})
    assert "TODAY'S TAPE" in tape
    assert "- Whole book: +10.5% (today for some names, " + day.isoformat() + " for the rest)" in tape
    assert f": +20.0% on {day.isoformat()}" in tape and ": +1.0% today" in tape


def test_the_book_is_weighted_by_what_it_was_worth_before_the_move(db_session, stub_market):
    """+20% and −20% on equal positions is a flat day, as the Dashboard says."""
    from app.services import portfolio

    tape = _tape(db_session, stub_market, {"AAA": _closed(120.0, TODAY), "BBB": _closed(80.0, TODAY)})
    assert "- Whole book: +0.0% today" in tape
    summary = portfolio.build_summary(list(db_session.query(Transaction)), "USD")
    assert summary.day_change_pct == 0.0


def test_the_brief_is_told_not_to_call_an_earlier_session_today():
    from app.services import daily_brief

    assert "LAST SESSION'S TAPE" in daily_brief.BRIEF_SYSTEM
    assert "TODAY'S TAPE" not in daily_brief._WEEKEND_NOTE


# ---------- G12: the statements' currency ----------


def test_free_cash_flow_carries_the_statements_currency(stub_market):
    from app.services import insights

    stub_market["info"]["AAA"] = {"currency": "USD", "financialCurrency": "TWD", "freeCashflow": 9.0e11}
    f = insights.fundamentals("AAA")
    assert (f["free_cash_flow"], f["free_cash_flow_currency"], f["currency"]) == (9.0e11, "TWD", "USD")
    stub_market["info"]["AAA"] = {"currency": "GBp", "freeCashflow": 5.0}
    assert insights.fundamentals("AAA")["free_cash_flow_currency"] == "GBP"


@pytest.mark.parametrize(
    "tail, action, size",
    [
        ("sell 100% of it", "exit", "100%"),
        ("sell 50% of the position", "trim", "50% of the position"),
        # A target of the cash or of a theme is not the position's.
        ("exit to raise cash to 10%", "exit", ""),
        ("exit, bringing the theme to 20%", "exit", ""),
        ("trim to bring the sector to 20%", "trim", ""),
        ("trim to 6%, cash to 10%", "trim", "to 6%"),
    ],
)
def test_a_size_is_the_positions_own(tail, action, size):
    calls, _ = advice.parse_bottom_line(f"- AAA (Alpha Corp) — {tail}", date(2026, 12, 22))
    assert (calls[0]["action"], calls[0]["size"]) == (action, size)
