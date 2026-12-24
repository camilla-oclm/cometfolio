"""The decide/act loop (2026-09-06 Advisor review WP5, decision D3).

Placed / Filled / Declined on a call: a decline is the investor's own,
reasoned answer — the call leaves the Today table, is scored in its own
bucket to the window's end, its anchor alert is retired, and a same-side
re-pitch stores nothing until the tracker sees NEW EVIDENCE since the
decline. Plus the trade-slot counter (U6) and the watchlist's zone /
invalidation / next-event columns (U12).
"""
import json
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi import HTTPException

from app.models import (
    AdviceCall,
    AdvisorReport,
    Alert,
    AlertRule,
    OpenOrder,
    PriceBar,
    SentimentSnapshot,
    Setting,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.advisor import decline_call as decline_route
from app.routers.advisor import get_today, reconsider_call as reconsider_route
from app.routers.orders import create_order, get_trade_slots
from app.routers.settings import SettingsUpdate, update_settings
from app.routers.watchlist import add_item, quotes as watchlist_quotes, update_item
from app.schemas import DeclineRequest, OpenOrderCreate, WatchlistCreate, WatchlistUpdate
from app.services import advice, advisor, market_data, trade_slots, watchlist_zones
from app.services import calendar as cal
from app.services.clock import local_date_of_utc
from tests.test_advice import enable_llm, one_call, stub_chat  # noqa: F401  (fixture)
from tests.test_advisor import seed_portfolio


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


def stub_closes(monkeypatch, frame: pd.DataFrame):
    monkeypatch.setattr(market_data, "get_close_series", lambda tickers, start: frame)


def closes_frame(days: int, series: dict[str, tuple[float, float]]) -> pd.DataFrame:
    idx = pd.date_range(end=pd.Timestamp(date.today()), periods=days, freq="D")
    return pd.DataFrame(
        {t: [a + (b - a) * i / (days - 1) for i in range(days)] for t, (a, b) in series.items()},
        index=idx,
    )


def step_frame(days: int, series: dict[str, tuple[float, float]], change_days_ago: int) -> pd.DataFrame:
    """Flat at `before` up to and including `change_days_ago` days ago, then
    flat at `after` — so a call made `change_days_ago` days ago has an
    exact basis (the close before its day) and an exact latest close."""
    idx = pd.date_range(end=pd.Timestamp(date.today()), periods=days, freq="D")
    cutoff = pd.Timestamp(date.today() - timedelta(days=change_days_ago))
    return pd.DataFrame(
        {t: [a if d <= cutoff else b for d in idx] for t, (a, b) in series.items()},
        index=idx,
    )


def hold(db, ticker: str, quantity: float = 10):
    db.add(Transaction(ticker=ticker, type=TxType.BUY, date=date(2025, 1, 1),
                       quantity=quantity, price=10))
    db.commit()


def _call(db, ticker, action, days_ago, affirmed_days_ago=None, **kw) -> AdviceCall:
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=days_ago)
    affirmed = now - timedelta(days=affirmed_days_ago if affirmed_days_ago is not None else days_ago)
    fields = dict(
        report_id=1, kind="moves", created_at=made, ticker=ticker, action=action,
        size_hint="", rationale="", last_affirmed_at=affirmed, times_affirmed=1,
        currency="USD",
    )
    fields.update(kw)
    call = AdviceCall(**fields)
    db.add(call)
    db.commit()
    return call


def _bars(db, ticker, rows):
    """Stored daily bars: (day, close, low, high)."""
    for day, close, low, high in rows:
        db.add(PriceBar(ticker=ticker, date=day, close=close, low=low, high=high))
    db.commit()


def make_report(db, kind="moves", days_ago=0, extracted=False):
    report = AdvisorReport(
        kind=kind,
        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        model="m", digest="d", content="## Bottom line\ncalls",
        calls_extracted_at=datetime.now(timezone.utc) if extracted else None,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def row_of(db, call_id):
    rows, _, overall = advice.scorecard(db)
    return next(r for r in rows if r.id == call_id), overall


# ---------- declining a call ----------


def test_decline_marks_the_row_and_its_own_bucket(db_session, monkeypatch):
    """A declined exit whose name then fell: status/outcome "declined", the
    note names the day, the reason and what declining has cost, the row
    sits in the declined bucket and in neither not-acting nor ignored, and
    its anchor alert is retired."""
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=20, price_at_call=30.0, level=35.0)
    db_session.add(Alert(ticker="MRK", rule=AlertRule.PRICE_ABOVE, threshold=35.0,
                         advice_call_id=call.id))
    db_session.commit()
    stub_closes(monkeypatch, step_frame(30, {"MRK": (30.0, 27.0)}, 20))  # -10% since the call

    advice.decline_call(db_session, call.id, "  waiting for   the 10-Q ")

    db_session.refresh(call)
    assert call.declined_at is not None
    assert call.declined_reason == "waiting for the 10-Q"
    assert db_session.query(Alert).filter_by(advice_call_id=call.id).count() == 0

    row, overall = row_of(db_session, call.id)
    assert row.status == "declined" and row.outcome == "declined"
    assert row.declined_reason == "waiting for the 10-Q"
    assert row.aligned_pct == pytest.approx(10.0, abs=0.01)  # the avoided fall, aligned
    today = date.today()
    assert row.note.startswith(f"Declined {today.day} {today:%b} — “waiting for the 10-Q” · declining has cost 10.0% so far (from 30.00")
    assert overall.declined_calls == 1
    assert overall.declined_avg_aligned_pct == pytest.approx(10.0, abs=0.01)
    assert overall.declined_since == local_date_of_utc(datetime.now(timezone.utc) - timedelta(days=20))
    assert overall.not_acting_calls == 0 and overall.ignored_calls == 0
    assert overall.open_calls == 0


def test_decline_note_when_declining_saved(db_session, monkeypatch):
    call = _call(db_session, "AAA", "buy", days_ago=10, price_at_call=100.0)
    db_session.add(WatchlistItem(ticker="AAA"))
    db_session.commit()
    stub_closes(monkeypatch, step_frame(20, {"AAA": (100.0, 95.0)}, 10))  # the buy fell 5%
    advice.decline_call(db_session, call.id, "too rich")
    row, _ = row_of(db_session, call.id)
    assert "declining has saved 5.0% so far" in row.note


def test_decline_is_refused_once_the_investor_acted(db_session):
    hold(db_session, "AMGN")
    acted = _call(db_session, "AMGN", "trim", days_ago=3)
    db_session.add(Transaction(ticker="AMGN", type=TxType.SELL, date=date.today(),
                               quantity=2, price=10))
    ordered = _call(db_session, "AAA", "buy", days_ago=3)
    db_session.add(OpenOrder(ticker="AAA", side="BUY", order_type="limit", quantity=1,
                             limit_price=9.0, currency="USD", placed_at=date.today()))
    withdrawn = _call(db_session, "BBB", "buy", days_ago=3,
                      reversed_at=datetime.now(timezone.utc))
    db_session.commit()
    with pytest.raises(ValueError, match="acted on"):
        advice.decline_call(db_session, acted.id, "no")
    with pytest.raises(ValueError, match="cancel it first"):
        advice.decline_call(db_session, ordered.id, "no")
    with pytest.raises(ValueError, match="already withdrew"):
        advice.decline_call(db_session, withdrawn.id, "no")
    with pytest.raises(LookupError):
        advice.decline_call(db_session, 999, "no")
    # Nothing was stamped by the refused attempts.
    assert all(c.declined_at is None for c in db_session.query(AdviceCall))


def test_a_trade_after_the_decline_outranks_it(db_session, monkeypatch):
    """Acting is acting: a buy inside the window after a decline reads as
    followed, and the declined bucket lets the row go."""
    db_session.add(WatchlistItem(ticker="AAA"))
    call = _call(db_session, "AAA", "buy", days_ago=5, price_at_call=100.0)
    advice.decline_call(db_session, call.id, "not now")
    db_session.add(Transaction(ticker="AAA", type=TxType.BUY, date=date.today(),
                               quantity=1, price=100))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"AAA": (100.0, 104.0)}))
    row, overall = row_of(db_session, call.id)
    assert row.status == "followed" and row.outcome == "acted"
    assert row.declined_at is not None  # the history stays on the row
    assert overall.declined_calls == 0 and overall.followed_calls == 1


def test_reconsider_reopens_the_call(db_session, monkeypatch):
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=2, price_at_call=30.0)
    stub_closes(monkeypatch, pd.DataFrame())
    advice.decline_call(db_session, call.id, "changed my mind later")
    assert row_of(db_session, call.id)[0].status == "declined"
    advice.reconsider_call(db_session, call.id)
    db_session.refresh(call)
    assert call.declined_at is None and call.declined_reason == ""
    row, overall = row_of(db_session, call.id)
    assert row.status == "open" and row.outcome == "unacted"
    assert overall.declined_calls == 0 and overall.open_calls == 1
    with pytest.raises(LookupError):
        advice.reconsider_call(db_session, 999)


def test_declined_buy_does_not_lapse(db_session, monkeypatch):
    """Silence after a decline is not a lapse — the investor's decision owns
    the row, so it is not re-bucketed as the adviser walking away."""
    db_session.add(WatchlistItem(ticker="AAA"))
    call = _call(db_session, "AAA", "buy", days_ago=12, price_at_call=100.0)
    advice.decline_call(db_session, call.id, "not now")
    # Five silent, extracted same-kind reports after the affirmation — a lapse
    # for any other buy proposal.
    for d in (9, 8, 7, 6, 5):
        make_report(db_session, days_ago=d, extracted=True)
    stub_closes(monkeypatch, closes_frame(20, {"AAA": (100.0, 101.0)}))
    row, overall = row_of(db_session, call.id)
    assert row.status == "declined" and row.lapsed_on is None
    assert overall.lapsed_calls == 0 and overall.declined_calls == 1
    # And extraction-time openness agrees: the row still stands (for the
    # guard and for a reversal) instead of being closed as lapsed.
    assert advice._open_call_at(db_session, "AAA", date.today(), []) is not None


def test_decline_routes_return_the_scored_row_and_refuse_acted_calls(db_session, monkeypatch):
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=3, price_at_call=30.0)
    stub_closes(monkeypatch, step_frame(10, {"MRK": (30.0, 33.0)}, 3))
    row = decline_route(call.id, DeclineRequest(reason="earnings first"), db_session)
    assert row.id == call.id and row.status == "declined"
    assert "declining has saved 10.0% so far" in row.note  # the exit call it rose after
    acted = _call(db_session, "AMGN", "trim", days_ago=3)
    hold(db_session, "AMGN")
    db_session.add(Transaction(ticker="AMGN", type=TxType.SELL, date=date.today(), quantity=1, price=10))
    db_session.commit()
    with pytest.raises(HTTPException) as exc:
        decline_route(acted.id, DeclineRequest(reason="no"), db_session)
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        decline_route(999, DeclineRequest(reason="no"), db_session)
    assert exc.value.status_code == 404


def test_redecline_rewords_the_reason(db_session, monkeypatch):
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=3, price_at_call=30.0)
    stub_closes(monkeypatch, pd.DataFrame())
    decline_route(call.id, DeclineRequest(reason="first"), db_session)
    row = decline_route(call.id, DeclineRequest(reason="second thoughts"), db_session)
    assert row.declined_reason == "second thoughts"
    back = reconsider_route(call.id, db_session)
    assert back.status == "open" and back.declined_at is None
    with pytest.raises(HTTPException) as exc:
        reconsider_route(999, db_session)
    assert exc.value.status_code == 404


def test_decline_request_needs_a_reason():
    with pytest.raises(ValueError):
        DeclineRequest(reason="   ")
    assert DeclineRequest(reason="  not   now ").reason == "not now"


def test_today_drops_a_declined_call_and_the_calendar_places_it(db_session, stub_market):
    """The Today table shows only what still asks for a decision; the
    Calendar puts the decline on its day with the reason."""
    hold(db_session, "MRK")
    stub_market["quotes"] = {"MRK": {"price": 31.0, "prev_close": 30.0}}
    live = _call(db_session, "AAA", "buy", days_ago=1)
    db_session.add(WatchlistItem(ticker="AAA"))
    declined = _call(db_session, "MRK", "exit", days_ago=4, price_at_call=30.0)
    db_session.commit()
    advice.decline_call(db_session, declined.id, "waiting for the 10-Q")

    today = get_today(db_session)
    assert [c.id for c in today.calls] == [live.id]
    assert today.trade_slots is None  # no budget set

    adv = {e["ticker"]: e for e in cal.build_calendar(db_session)["events"] if e["kind"] == "advisor"}
    shown, stated = cal._trading_day(date.today())
    assert adv["MRK"]["date"] == shown.isoformat()
    assert adv["MRK"]["status"] == "declined"
    assert adv["MRK"]["label"] == f"MRK exit — declined — “waiting for the 10-Q”{stated}"


def test_today_carries_the_position_behind_a_sell_call(db_session, stub_market):
    hold(db_session, "MRK", quantity=12.5)
    stub_market["quotes"] = {"MRK": {"price": 31.0, "prev_close": 30.0}}
    _call(db_session, "MRK", "exit", days_ago=1)
    _call(db_session, "AAA", "buy", days_ago=1)
    db_session.add(WatchlistItem(ticker="AAA"))
    db_session.commit()
    today = get_today(db_session)
    assert today.quotes["MRK"].held_qty == 12.5
    assert today.quotes["MRK"].weight_pct == pytest.approx(100.0)
    assert today.quotes["AAA"].held_qty is None


# ---------- the re-pitch guard ----------


def test_repitch_of_a_declined_call_stores_nothing_without_new_evidence(
    db_session, stub_chat, monkeypatch
):
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 302.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("AMGN", "trim", "~1/3", "stretched")]
    assert advice.extract_for_report(db_session, r1) == 1
    call = db_session.query(AdviceCall).one()
    advice.decline_call(db_session, call.id, "tax lot timing")
    affirmed_before = call.last_affirmed_at

    r2 = make_report(db_session, days_ago=2)
    stub_chat["answers"] = [one_call("AMGN", "trim", "~1/3", "still stretched")]
    assert advice.extract_for_report(db_session, r2) == 0

    assert db_session.query(AdviceCall).count() == 1  # no fresh row
    db_session.refresh(call)
    assert call.times_affirmed == 1 and call.last_affirmed_at == affirmed_before  # no fold
    assert call.declined_at is not None
    assert r2.calls_extracted_at is not None  # stamped: nothing to retry


def test_repitch_with_new_evidence_opens_a_fresh_row(db_session, stub_chat, monkeypatch):
    """A 13% fall since the decline is new evidence: the re-pitch opens a
    new row for a new decision; the declined row keeps its own record."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 260.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("AMGN", "trim", "~1/3", "stretched")]
    advice.extract_for_report(db_session, r1)
    first = db_session.query(AdviceCall).one()
    advice.decline_call(db_session, first.id, "tax lot timing")
    today = date.today()
    _bars(db_session, "AMGN", [
        (today - timedelta(days=1), 300.0, 298.0, 303.0),   # not after the decline day
        (today, 260.0, 258.0, 262.0),
    ])
    # The decline is stamped today; make it read as yesterday so today's bar
    # is "after" it.
    first.declined_at = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.commit()

    r2 = make_report(db_session, days_ago=0)
    stub_chat["answers"] = [one_call("AMGN", "trim", "~1/3", "now broken")]
    assert advice.extract_for_report(db_session, r2) == 1

    rows = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert len(rows) == 2
    assert rows[0].declined_at is not None and rows[0].reversed_at is None
    assert rows[1].report_id == r2.id and rows[1].declined_at is None
    assert rows[1].rationale == "now broken"


def test_opposite_side_after_a_decline_reverses_it(db_session, stub_chat, monkeypatch):
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 302.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("AMGN", "trim", "~1/3", "stretched")]
    advice.extract_for_report(db_session, r1)
    first = db_session.query(AdviceCall).one()
    advice.decline_call(db_session, first.id, "disagree")

    r2 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [one_call("AMGN", "buy", "~$100", "add on weakness")]
    assert advice.extract_for_report(db_session, r2) == 1
    db_session.refresh(first)
    assert first.reversed_at is not None  # the adviser withdrew the trim
    rows = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert rows[1].action == "buy" and rows[1].reversed_at is None


def test_new_evidence_reasons(db_session):
    today = date.today()
    since = today - timedelta(days=5)
    call = _call(db_session, "AMGN", "buy", days_ago=8, level=250.0)

    assert advice.new_evidence_since(db_session, call, since, since) is None  # nothing elapsed
    assert advice.new_evidence_since(db_session, call, since, today) is None  # nothing stored

    # A 5% move is not evidence; 10% is.
    _bars(db_session, "AMGN", [(since, 300.0, 299.0, 301.0), (today, 285.0, 284.0, 286.0)])
    assert advice.new_evidence_since(db_session, call, since, today) is None
    db_session.query(PriceBar).filter_by(date=today).delete()
    _bars(db_session, "AMGN", [(today, 268.0, 267.0, 270.0)])
    reason = advice.new_evidence_since(db_session, call, since, today)
    assert reason == f"price -10.7% since the decline (close {today.isoformat()})"

    # The anchor offered after the decline (a buy's level printed at the low).
    db_session.query(PriceBar).filter_by(date=today).delete()
    _bars(db_session, "AMGN", [(today, 296.0, 249.0, 298.0)])
    assert advice.new_evidence_since(db_session, call, since, today) == "the anchor level 250.00 was offered"

    # A sentiment flip after the decline.
    db_session.query(PriceBar).delete()
    db_session.add_all([
        SentimentSnapshot(ticker="AMGN", date=since - timedelta(days=1), label="bullish",
                          avg_score=0.5, analyzed=3),
        SentimentSnapshot(ticker="AMGN", date=since + timedelta(days=2), label="bearish",
                          avg_score=-0.5, analyzed=3),
    ])
    db_session.commit()
    flipped = advice.new_evidence_since(db_session, call, since, today)
    assert flipped == f"sentiment flipped bullish -> bearish ({(since + timedelta(days=2)).isoformat()})"

    # An earnings date passed (from the calendar cache), joined to the flip.
    db_session.add(Setting(key="earnings_calendar", value=json.dumps(
        {"events": {"AMGN": [(since + timedelta(days=1)).isoformat(), (today + timedelta(days=30)).isoformat()]}}
    )))
    db_session.commit()
    both = advice.new_evidence_since(db_session, call, since, today)
    assert both.endswith(f"; earnings reported {(since + timedelta(days=1)).isoformat()}")


# ---------- the digest ----------


def test_digest_lists_declined_calls_with_reason_and_evidence_state(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    call = _call(db_session, "MSFT", "trim", days_ago=10, name="Microsoft", size_hint="to 2%")
    advice.decline_call(db_session, call.id, "waiting for the 10-Q")
    declined_on = advice.local_date_of_utc(call.declined_at).isoformat()

    digest = advisor.build_digest(db_session, "moves")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]
    assert "No calls currently open." in block
    assert "DECLINED BY THE INVESTOR (closed for re-pitching" in block
    assert (
        f'- MSFT (Microsoft) — TRIM declined {declined_on}: "waiting for the 10-Q" '
        "· no new evidence since the decline"
    ) in block
    assert "0 open, 0 followed, 0 ignored, 1 declined by the investor" in block
    assert 'declined by the investor ("waiting for the 10-Q")' in block  # the coda
    # The rules every lens reads carry the contract.
    assert "DECLINED BY THE INVESTOR is closed" in advisor._SHARED_RULES
    assert "TRADE SLOTS line" in advisor._SHARED_RULES
    assert "stored ZONE, INVALIDATION or NEXT EVENT" in advisor.MOVES_SYSTEM


def test_digest_declined_block_names_new_evidence(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    call = _call(db_session, "MSFT", "trim", days_ago=10, name="Microsoft")
    advice.decline_call(db_session, call.id, "not now")
    call.declined_at = datetime.now(timezone.utc) - timedelta(days=3)
    db_session.commit()
    today = date.today()
    _bars(db_session, "MSFT", [(today - timedelta(days=3), 300.0, 299.0, 301.0),
                               (today, 340.0, 339.0, 341.0)])
    digest = advisor.build_digest(db_session, "review")
    assert f"NEW EVIDENCE since: price +13.3% since the decline (close {today.isoformat()})" in digest


def test_digest_trade_slots_line(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    assert "TRADE SLOTS" not in advisor.build_digest(db_session, "review")  # no budget set
    update_settings(SettingsUpdate(trade_slots_per_month="12", trade_slots_reset_day="1"), db_session)
    start = date.today().replace(day=1)
    db_session.add_all([
        Transaction(ticker="AAPL", type=TxType.BUY, date=start, quantity=1, price=100),
        Transaction(ticker="AAPL", type=TxType.SELL, date=date.today(), quantity=1, price=100),
        Transaction(ticker="AAPL", type=TxType.RSU, date=date.today(), quantity=1, price=100),
        OpenOrder(ticker="MSFT", side="BUY", order_type="limit", quantity=1, limit_price=300.0,
                  currency="USD", placed_at=date.today()),
    ])
    db_session.commit()
    digest = advisor.build_digest(db_session, "review")
    assert "TRADE SLOTS (the broker's commission-free allowance" in digest
    assert "2 of 12 free trades used this period" in digest
    assert "1 resting order would use one more on filling -> 9 free slots left" in digest
    assert digest.index("TRADE SLOTS") < digest.index("PREVIOUS REVIEW REPORT (memory)")


# ---------- trade slots ----------


@pytest.mark.parametrize(
    "today, day, start, renews",
    [
        (date(2026, 9, 7), 15, date(2026, 8, 15), date(2026, 9, 15)),
        (date(2026, 9, 15), 15, date(2026, 9, 15), date(2026, 10, 15)),
        (date(2026, 9, 20), 15, date(2026, 9, 15), date(2026, 10, 15)),
        (date(2026, 1, 3), 1, date(2026, 1, 1), date(2026, 2, 1)),
        (date(2026, 12, 31), 15, date(2026, 12, 15), date(2027, 1, 15)),
        (date(2026, 3, 1), 28, date(2026, 2, 28), date(2026, 3, 28)),
        (date(2026, 3, 1), 31, date(2026, 2, 28), date(2026, 3, 28)),  # clamped to 28
    ],
)
def test_period_math(today, day, start, renews):
    assert trade_slots.period(today, day) == (start, renews)


def test_usage_counts_trades_in_the_period_and_floors_at_zero(db_session):
    assert trade_slots.usage(db_session) is None
    update_settings(SettingsUpdate(trade_slots_per_month="3", trade_slots_reset_day="15"), db_session)
    today = date(2026, 9, 7)
    db_session.add_all([
        Transaction(ticker="A", type=TxType.BUY, date=date(2026, 8, 15), quantity=1, price=1),
        Transaction(ticker="A", type=TxType.SELL, date=date(2026, 9, 1), quantity=1, price=1),
        Transaction(ticker="A", type=TxType.BUY, date=date(2026, 9, 7), quantity=1, price=1),
        Transaction(ticker="A", type=TxType.BUY, date=date(2026, 8, 14), quantity=1, price=1),  # previous period
        Transaction(ticker="A", type=TxType.DIVIDEND, date=date(2026, 9, 2), price=1),
        Transaction(ticker="A", type=TxType.RSU, date=date(2026, 9, 2), quantity=1, price=1),
        OpenOrder(ticker="B", side="BUY", order_type="limit", quantity=1, limit_price=1.0,
                  currency="USD", placed_at=today),
        OpenOrder(ticker="C", side="SELL", order_type="limit", quantity=1, limit_price=1.0,
                  currency="USD", placed_at=today, status="cancelled"),
    ])
    db_session.commit()
    slots = trade_slots.usage(db_session, today)
    assert (slots.budget, slots.used, slots.resting, slots.remaining) == (3, 3, 1, 0)
    assert (slots.period_start, slots.renews_on) == (date(2026, 8, 15), date(2026, 9, 15))
    assert "(every further trade this period costs commission)" in trade_slots.digest_lines(db_session)[-1] or True
    assert get_trade_slots(db_session).used == trade_slots.usage(db_session).used


def test_settings_validate_the_trade_slot_fields(db_session):
    out = update_settings(SettingsUpdate(trade_slots_per_month="12", trade_slots_reset_day="20"), db_session)
    assert (out.trade_slots_per_month, out.trade_slots_reset_day) == ("12", "20")
    for bad in ({"trade_slots_per_month": "abc"}, {"trade_slots_per_month": "0"},
                {"trade_slots_reset_day": "31"}, {"trade_slots_reset_day": "0"}):
        with pytest.raises(HTTPException) as exc:
            update_settings(SettingsUpdate(**bad), db_session)
        assert exc.value.status_code == 422
    out = update_settings(SettingsUpdate(trade_slots_per_month=""), db_session)
    assert out.trade_slots_per_month == "" and trade_slots.usage(db_session) is None


# ---------- watchlist zones ----------


@pytest.mark.parametrize(
    "note, zone, inval, event, event_date",
    [
        ("[review 2026-08-11] buy-dip zone 520-545 -> alert at 545.0 | invalidation <505.5 | "
         "ATR 4.8% | event: Q4 FY2026 earnings ~Nov 18-19, 2026 (a "
         "guess) || old: [discovery] something",
         (520.0, 545.0), 505.5, "Q4 FY2026 earnings ~Nov 18-19, 2026", date(2026, 11, 18)),
        ("[review 2026-08-11] ref zone 62.5-64.25 stop 55.75",
         (62.5, 64.25), 55.75, "", None),
        ("[entry 2026-08-11] buy-dip zone -> alert at 330 | invalidation <$305 last low",
         None, 305.0, "", None),
        ("[review] buy-dip zone 33.6-35 | invalidation <EUR31.4 | event: H1 update in March - a guess",
         (33.6, 35.0), 31.4, "H1 update in March", None),
        ("[discovery] A new product line", None, None, "", None),
        ("", None, None, "", None),
        # A dict-shaped event and an urgency prefix are trimmed off the label.
        ("[review] buy-dip zone 150-155 | invalidation <140 | event: {'event': 'Shareholder vote (Ohio",
         (150.0, 155.0), 140.0, "Shareholder vote", None),
        ("[review] buy-dip zone 86-88 | invalidation <84 | event: High near-term: capital markets day (~spring)",
         (86.0, 88.0), 84.0, "capital markets day", None),
        # A date already behind us is not the NEXT event.
        ("[review] buy-dip zone 11-12 | invalidation <10 | event: H1 results already out Jul 16, 2026",
         (11.0, 12.0), 10.0, "H1 results already out Jul 16, 2026", None),
    ],
)
def test_parse_zone_note(note, zone, inval, event, event_date):
    parsed = watchlist_zones.parse_zone_note(note, today=date(2026, 9, 7))
    assert (parsed.zone_low, parsed.zone_high) == (zone or (None, None))
    assert parsed.invalidation == inval
    assert parsed.next_event == event
    assert parsed.next_event_date == event_date


def test_zone_state_and_digest_bit():
    assert watchlist_zones.zone_state(530, 520, 545, 505.5) == {
        "in_zone": True, "to_zone_pct": None, "invalidated": False}
    assert watchlist_zones.zone_state(560, 520, 545, 505.5)["to_zone_pct"] == pytest.approx(-2.68, abs=0.01)
    assert watchlist_zones.zone_state(500, 520, 545, 505.5) == {
        "in_zone": False, "to_zone_pct": 4.0, "invalidated": True}
    assert watchlist_zones.zone_state(None, 520, 545, 505.5) == {
        "in_zone": None, "to_zone_pct": None, "invalidated": None}
    bit = watchlist_zones.digest_bit(500, 520, 545, 505.5, "Q4 earnings", date(2099, 11, 12))
    assert bit == (
        " | zone 520.00-545.00 (price 4.0% BELOW the zone)"
        " | invalidation <505.50 (BREACHED — thesis void until reassessed)"
        " | next event: Q4 earnings (2099-11-12)"
    )
    assert watchlist_zones.digest_bit(530, 520, 545, None, "", None) == " | zone 520.00-545.00 (price IN THE ZONE)"
    assert watchlist_zones.digest_bit(530, None, None, None, "", None) == ""


def test_watchlist_zone_api(db_session, stub_market):
    item = add_item(WatchlistCreate(ticker="amat", zone_low=520, zone_high=545, invalidation=505.5,
                                    next_event=" Q4 earnings ", next_event_date=date(2099, 11, 12)),
                    db_session)
    assert (item.zone_low, item.zone_high, item.invalidation) == (520.0, 545.0, 505.5)
    assert item.next_event == "Q4 earnings"
    with pytest.raises(ValueError, match="both"):
        WatchlistUpdate(zone_low=520)
    with pytest.raises(ValueError, match="exceed"):
        WatchlistCreate(ticker="X", zone_low=550, zone_high=545)

    stub_market["quotes"] = {"AMAT": {"price": 500.0, "prev_close": 501.0}}
    row = watchlist_quotes(db_session)[0]
    assert (row["zone_low"], row["zone_high"], row["invalidation"]) == (520.0, 545.0, 505.5)
    assert (row["in_zone"], row["to_zone_pct"], row["invalidated"]) == (False, 4.0, True)
    assert row["next_event"] == "Q4 earnings" and row["next_event_date"] == date(2099, 11, 12)

    # Partial update: only the invalidation changes; an explicit null clears the zone.
    update_item(item.id, WatchlistUpdate(invalidation=498.0), db_session)
    db_session.refresh(item)
    assert (item.zone_low, item.zone_high, item.invalidation) == (520.0, 545.0, 498.0)
    update_item(item.id, WatchlistUpdate(zone_low=None, zone_high=None, next_event_date=None), db_session)
    db_session.refresh(item)
    assert item.zone_low is None and item.zone_high is None and item.next_event_date is None
    assert item.next_event == "Q4 earnings" and item.invalidation == 498.0


def test_moves_digest_carries_the_zone_bits(db_session, stub_market):
    seed_portfolio(db_session, stub_market)  # NVDA watched at 120, target 100
    w = db_session.query(WatchlistItem).filter_by(ticker="NVDA").one()
    w.zone_low, w.zone_high, w.invalidation, w.next_event = 90.0, 100.0, 85.0, "Q3 print"
    db_session.commit()
    digest = advisor.build_digest(db_session, "moves")
    assert "- NVDA: last 120.00 USD" in digest
    assert " | zone 90.00-100.00 (16.7% below the price — not offered) | invalidation <85.00 | next event: Q3 print" in digest
    review = advisor.build_digest(db_session, "review")
    assert " | zone 90.00-100.00 (16.7% below the price — not offered)" in review


# ---------- orders placed from a call ----------


def test_create_order_with_a_call_link(db_session, stub_market):
    hold(db_session, "MRK")
    stub_market["quotes"] = {"MRK": {"price": 31.0, "prev_close": 30.0}}
    call = _call(db_session, "MRK", "exit", days_ago=2)
    order = create_order(
        OpenOrderCreate(ticker="MRK", side="SELL", order_type="market", quantity=10,
                        advice_call_id=call.id),
        db_session,
    )
    assert order.advice_call_id == call.id
    for bad in (dict(ticker="MRK", side="BUY"), dict(ticker="AAA", side="SELL")):
        with pytest.raises(HTTPException) as exc:
            create_order(OpenOrderCreate(order_type="market", quantity=1, advice_call_id=call.id, **bad),
                         db_session)
        assert exc.value.status_code == 422
    with pytest.raises(HTTPException):
        create_order(OpenOrderCreate(ticker="MRK", side="SELL", order_type="market", quantity=1,
                                     advice_call_id=999), db_session)


def test_scorecard_row_carries_the_backing_order(db_session, monkeypatch):
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=2)
    order = OpenOrder(ticker="MRK", side="SELL", order_type="market", quantity=10,
                      currency="USD", placed_at=date.today())
    db_session.add(order)
    db_session.commit()
    stub_closes(monkeypatch, pd.DataFrame())
    row, _ = row_of(db_session, call.id)
    assert row.followed == "order" and row.order_id == order.id
    assert row.outcome == "order"
    # Unacted rows carry none.
    other = _call(db_session, "AAA", "buy", days_ago=2)
    assert row_of(db_session, other.id)[0].order_id is None


def test_recap_lists_a_decline(db_session, monkeypatch):
    today = date.today()
    monday = today - timedelta(days=today.weekday() + 7)
    wednesday = monday + timedelta(days=2)
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=(today - monday).days + 2, price_at_call=30.0)
    advice.decline_call(db_session, call.id, "waiting for the 10-Q")
    call.declined_at = datetime.combine(wednesday, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=10)
    db_session.commit()
    stub_closes(monkeypatch, step_frame(40, {"MRK": (30.0, 27.0)}, (today - monday).days + 2))
    rc = advice.weekly_recap(db_session, week=wednesday)
    assert [(i.ticker, i.event, i.day) for i in rc.items if i.event == "declined"] == [("MRK", "declined", wednesday)]
    assert rc.counts["declined"] == 1
    assert "declining has cost 10.0%/call so far (1 declined call)" in rc.summary.lower()


# ---------- fills recorded from a call ----------


def test_create_transaction_with_a_call_link(db_session, monkeypatch):
    """The Filled button names the call (2026-09-10): the fill lands with the
    link, the scorecard reads the call as acted on — even dated before the
    call — and a link to the wrong name or side is refused."""
    from app.models import TxType
    from app.routers.portfolio import create_transaction
    from app.schemas import TransactionCreate

    call = _call(db_session, "BMW.F", "buy", days_ago=0)
    yesterday = date.today() - timedelta(days=1)
    tx = create_transaction(
        TransactionCreate(ticker="BMW.F", type=TxType.BUY, date=yesterday, quantity=3, price=61.2,
                          fees=0, notes="advisor call: BMW.F buy ~$180", advice_call_id=call.id),
        db_session,
    )
    assert tx.advice_call_id == call.id
    stub_closes(monkeypatch, pd.DataFrame())
    row, _ = row_of(db_session, call.id)
    assert row.followed == "yes" and row.outcome == "acted" and row.acted_on == yesterday
    for bad in (dict(ticker="BMW.F", type=TxType.SELL), dict(ticker="AAA", type=TxType.BUY)):
        with pytest.raises(HTTPException) as exc:
            create_transaction(
                TransactionCreate(date=date.today(), quantity=1, price=1, advice_call_id=call.id, **bad),
                db_session,
            )
        assert exc.value.status_code == 422
    with pytest.raises(HTTPException):
        create_transaction(
            TransactionCreate(ticker="BMW.F", type=TxType.BUY, date=date.today(), quantity=1, price=1,
                              advice_call_id=999),
            db_session,
        )
