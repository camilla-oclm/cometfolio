"""Open orders: CRUD + the auto-fill assist + the digest section + the
scorecard's order-backed follow state.

The feature's contract: a resting order is a commitment already in motion —
the advisor must see it (OPEN ORDERS digest section, absent when none), and
the scorecard must neither count it as ignored nor claim its returns as
followed until it actually fills (followed == "order", excluded from both
headline buckets). An order placed within the follow window that fills
after it counts as followed — committing in time is the act, the fill
schedule is the market's.
"""
from datetime import date, datetime, timedelta, timezone

import pytest

from app.models import AdviceCall, OpenOrder, Transaction, TxType
from app.services import advice, orders


def _order(db, ticker="ENEL.MI", side="BUY", status="open", placed=None, **kw):
    o = OpenOrder(
        ticker=ticker,
        side=side,
        order_type=kw.pop("order_type", "limit"),
        quantity=kw.pop("quantity", 2.0),
        limit_price=kw.pop("limit_price", 80.0),
        currency=kw.pop("currency", "EUR"),
        placed_at=placed or date.today(),
        status=status,
        # Every real fill/cancel path stamps resolved_at; rows born
        # resolved in tests get a fresh stamp unless the test says otherwise.
        resolved_at=kw.pop(
            "resolved_at",
            None if status == "open" else datetime.now(timezone.utc),
        ),
        **kw,
    )
    db.add(o)
    db.commit()
    return o


# ---------- note_fill (the auto-fill assist) ----------

def test_note_fill_closes_the_single_matching_order(db_session):
    o = _order(db_session)
    assert orders.note_fill(db_session, "ENEL.MI", TxType.BUY, tx_id=7) is True
    db_session.commit()
    db_session.refresh(o)
    assert o.status == "filled"
    assert o.filled_transaction_id == 7
    assert o.resolved_at is not None


def test_note_fill_ignores_wrong_side_and_dividends(db_session):
    _order(db_session, side="SELL")
    assert orders.note_fill(db_session, "ENEL.MI", TxType.BUY) is False
    assert orders.note_fill(db_session, "ENEL.MI", TxType.DIVIDEND) is False


def test_note_fill_leaves_ambiguous_cases_alone(db_session):
    _order(db_session)
    _order(db_session)  # two resting BUYs on the same ticker
    assert orders.note_fill(db_session, "ENEL.MI", TxType.BUY) is False
    statuses = {o.status for o in db_session.query(OpenOrder).all()}
    assert statuses == {"open"}


def test_note_fill_links_a_manually_filled_order_after_the_fact(db_session):
    """The user taps ✓ first, records the transaction
    second. The late-landing transaction must attach to the already-filled
    order — same end state as recording first."""
    o = _order(db_session, side="SELL", status="filled")
    assert orders.note_fill(db_session, "ENEL.MI", TxType.SELL, tx_id=9) is True
    db_session.commit()
    db_session.refresh(o)
    assert o.status == "filled"
    assert o.filled_transaction_id == 9

    # A second sell transaction has nothing left to claim.
    assert orders.note_fill(db_session, "ENEL.MI", TxType.SELL, tx_id=10) is False
    # Two unlinked filled orders would be ambiguous — left alone.
    _order(db_session, ticker="TXN", side="SELL", status="filled")
    _order(db_session, ticker="TXN", side="SELL", status="filled")
    assert orders.note_fill(db_session, "TXN", TxType.SELL, tx_id=11) is False


def test_note_fill_ignores_a_stale_filled_order(db_session):
    """The late-link assist converges the ✓-then-record flow, which happens
    within days. A filled-unlinked order from months back (a CSV-imported
    fill keeps no link by design) must NOT claim an unrelated same-
    ticker+side transaction — a false link fakes provenance and shifts the
    scorecard's fill day."""
    o = _order(
        db_session, side="SELL", status="filled",
        resolved_at=datetime.now(timezone.utc)
        - timedelta(days=orders.LATE_LINK_WINDOW_DAYS + 1),
    )
    assert orders.note_fill(db_session, "ENEL.MI", TxType.SELL, tx_id=12) is False
    db_session.refresh(o)
    assert o.filled_transaction_id is None


# ---------- crossed ----------

@pytest.mark.parametrize(
    "side,order_type,price,expect",
    [
        ("BUY", "limit", 79.0, True),   # buy limit fills below
        ("BUY", "limit", 81.0, False),
        ("SELL", "limit", 81.0, True),  # sell limit fills above
        ("SELL", "limit", 79.0, False),
        ("SELL", "stop", 79.0, True),   # sell stop triggers below
        ("SELL", "stop", 81.0, False),
        ("BUY", "stop", 81.0, True),    # buy stop triggers above
        ("BUY", "stop", 79.0, False),
    ],
)
def test_crossed_semantics(side, order_type, price, expect):
    o = OpenOrder(
        ticker="X", side=side, order_type=order_type,
        quantity=1, limit_price=80.0, placed_at=date.today(),
    )
    assert orders.crossed(o, price) is expect
    assert orders.crossed(o, None) is False


@pytest.mark.parametrize(
    "session,placed_days_ago,expect",
    [
        ("regular", 0, True),   # market trading NOW — a market order executes
        ("regular", 1, True),
        ("post", 1, True),      # today's open provably followed placement
        ("post", 0, False),     # placed today — may postdate the close (fills tomorrow)
        ("pre", 1, False),      # today's open hasn't happened yet
        ("closed", 1, False),   # overnight/weekend read — stay quiet
        (None, 1, False),
    ],
)
def test_market_order_crossed_once_a_session_followed_placement(
    session, placed_days_ago, expect
):
    o = OpenOrder(
        ticker="X", side="SELL", order_type="market",
        quantity=1, limit_price=None,
        placed_at=date.today() - timedelta(days=placed_days_ago),
    )
    assert orders.crossed(o, 41.0, session, date.today()) is expect
    assert orders.crossed(o, None, session, date.today()) is False  # no quote, no claim


def test_market_order_needs_the_session_date_to_claim_post():
    """Older cache entries lack session_date — a bare "post" label cannot
    prove the open followed placement, so it claims nothing."""
    o = OpenOrder(
        ticker="X", side="SELL", order_type="market",
        quantity=1, limit_price=None,
        placed_at=date.today() - timedelta(days=1),
    )
    assert orders.crossed(o, 41.0, "post") is False


def test_market_create_schema_drops_price_and_limit_requires_one():
    from pydantic import ValidationError

    from app.schemas import OpenOrderCreate

    m = OpenOrderCreate(
        ticker="payx", side="SELL", order_type="market", quantity=30,
        limit_price=42.5,  # stray price from the UI is discarded
    )
    assert m.limit_price is None
    with pytest.raises(ValidationError):
        OpenOrderCreate(ticker="PAYX", side="SELL", order_type="limit", quantity=30)


# ---------- digest section ----------

def test_digest_lines_absent_when_no_orders(db_session, monkeypatch):
    assert orders.digest_lines(db_session) == []


def test_digest_lines_render_orders_and_earmark(db_session, monkeypatch):
    _order(db_session, quantity=2.0, limit_price=80.0)
    _order(db_session, ticker="TXN", side="SELL", order_type="stop",
           limit_price=190.0, quantity=0.5, currency="USD")
    monkeypatch.setattr(
        orders.market_data, "get_quotes",
        lambda tickers: {t: {"price": 100.0, "currency": "USD"} for t in tickers},
    )
    lines = orders.digest_lines(db_session)
    text = "\n".join(lines)
    assert "OPEN ORDERS" in text
    assert "BUY limit 2 ENEL.MI @ 80.00 EUR" in text
    assert "SELL stop 0.5 TXN @ 190.00 USD" in text
    assert "earmark ~160 EUR" in text          # buys only, per currency
    assert "CROSSED" in text                    # buy limit 80 vs last 100? no —
    # the SELL stop at 190 vs last 100 has crossed; the BUY limit at 80 hasn't.


def test_digest_renders_market_orders_and_earmarks_them_at_last(db_session, monkeypatch):
    _order(db_session, ticker="PAYX", side="SELL", order_type="market",
           limit_price=None, quantity=30, currency="USD")
    _order(db_session, ticker="LOW", side="BUY", order_type="market",
           limit_price=None, quantity=2, currency="USD")
    monkeypatch.setattr(
        orders.market_data, "get_quotes",
        lambda tickers: {
            t: {"price": 40.0, "prev_close": 41.0, "close": 41.0, "session": "regular"}
            for t in tickers
        },
    )
    text = "\n".join(orders.digest_lines(db_session))
    assert "SELL market 30 PAYX @ the next market open" in text
    assert "MARKET HAS OPENED" in text          # regular session ⇒ executed
    assert "earmark ~80 USD" in text            # market BUY estimated at last


def test_digest_market_order_quiet_while_the_market_is_shut(db_session, monkeypatch):
    _order(db_session, ticker="PAYX", side="SELL", order_type="market",
           limit_price=None, quantity=30, currency="USD")
    monkeypatch.setattr(
        orders.market_data, "get_quotes",
        lambda tickers: {
            t: {"price": 40.0, "prev_close": 41.0, "close": 40.0, "session": "closed"}
            for t in tickers
        },
    )
    text = "\n".join(orders.digest_lines(db_session))
    assert "SELL market 30 PAYX @ the next market open" in text
    assert "last 40.00 USD" in text
    assert "MARKET HAS OPENED" not in text


# ---------- scorecard: order-backed calls ----------

def _call(db, ticker="ENEL.MI", action="buy", days_ago=3):
    c = AdviceCall(
        report_id=1,
        kind="moves",
        created_at=datetime.now() - timedelta(days=days_ago),
        ticker=ticker,
        action=action,
    )
    db.add(c)
    db.commit()
    return c


def test_followed_is_order_when_a_resting_order_backs_the_call(db_session):
    c = _call(db_session)
    o = _order(db_session)
    assert advice._followed(c, [], [o]) == "order"


def test_cancelled_or_wrong_side_orders_do_not_count(db_session):
    c = _call(db_session)
    cancelled = _order(db_session, status="cancelled")
    wrong_side = _order(db_session, side="SELL")
    assert advice._followed(c, [], [cancelled, wrong_side]) == "no"


def test_order_outside_the_follow_window_does_not_count(db_session):
    c = _call(db_session, days_ago=40)
    late = _order(db_session, placed=date.today())  # window closed at 14d
    assert advice._followed(c, [], [late]) == "no"


def test_sell_side_call_backed_by_sell_order(db_session):
    c = _call(db_session, ticker="TXN", action="exit")
    o = _order(db_session, ticker="TXN", side="SELL")
    # no sells in the trade log, but the resting SELL order backs the exit
    assert advice._followed(c, [], [o]) == "order"


def test_a_fill_outranks_the_order_state(db_session):
    c = _call(db_session)
    o = _order(db_session)
    tx = Transaction(
        ticker="ENEL.MI", type=TxType.BUY, date=date.today(), quantity=2, price=80,
    )
    assert advice._followed(c, [tx], [o]) == "yes"


def test_late_fill_of_an_in_window_order_counts_as_followed(db_session):
    """The patient-limit case: order placed inside the 14-day window, filled
    only after it closed. The fill tx sits outside the window and the order
    is no longer open — without the filled-order check the call would flip
    from "order resting" straight to ignored the moment it executed."""
    c = _call(db_session, days_ago=20)  # window closed 6 days ago
    tx = Transaction(
        ticker="ENEL.MI", type=TxType.BUY,
        date=date.today() - timedelta(days=2), quantity=2, price=80,
    )
    db_session.add(tx)
    db_session.commit()
    o = _order(db_session, placed=date.today() - timedelta(days=19),
               status="filled", filled_transaction_id=tx.id)
    assert advice._followed(c, [tx], [o]) == "yes"

    # An order placed only after the window closed stays not-followed even
    # when filled — the commitment itself came too late.
    c2 = _call(db_session, ticker="AAA", days_ago=20)
    late_tx = Transaction(
        ticker="AAA", type=TxType.BUY,
        date=date.today() - timedelta(days=1), quantity=1, price=10,
    )
    db_session.add(late_tx)
    db_session.commit()
    late_order = _order(db_session, ticker="AAA",
                        placed=date.today() - timedelta(days=2),
                        status="filled", filled_transaction_id=late_tx.id)
    assert advice._followed(c2, [late_tx], [late_order]) == "no"


def test_late_fill_exit_shape_judged_at_the_fill_day(db_session):
    """A late-filled SELL order still gets the trim/exit shape test, judged
    on the day it executed: an exit call whose late fill only sold part of
    the position is "partial", not "yes"."""
    c = _call(db_session, ticker="TXN", action="exit", days_ago=20)
    held = Transaction(
        ticker="TXN", type=TxType.BUY, date=date.today() - timedelta(days=100),
        quantity=10, price=10,
    )
    fill = Transaction(
        ticker="TXN", type=TxType.SELL,
        date=date.today() - timedelta(days=2), quantity=4, price=12,
    )
    db_session.add_all([held, fill])
    db_session.commit()
    o = _order(db_session, ticker="TXN", side="SELL",
               placed=date.today() - timedelta(days=19),
               status="filled", filled_transaction_id=fill.id)
    assert advice._followed(c, [held, fill], [o]) == "partial"


# ---------- explicit link (2026-09-02 review, C4) ----------


def test_note_fill_links_the_named_order_even_with_an_open_sibling(db_session):
    """A bracket: SELL stop + SELL take-profit both resting. The stop
    executes and the ✓ flow names it; the heuristic alone would have
    linked the still-resting take-profit instead."""
    stop = _order(db_session, side="SELL", order_type="stop", limit_price=90.0)
    take = _order(db_session, side="SELL", limit_price=120.0)
    assert orders.note_fill(db_session, "ENEL.MI", TxType.SELL, tx_id=5, order_id=stop.id) is True
    db_session.commit()
    db_session.refresh(stop)
    db_session.refresh(take)
    assert stop.status == "filled" and stop.filled_transaction_id == 5
    assert take.status == "open" and take.filled_transaction_id is None


def test_note_fill_ignores_a_hint_that_does_not_match_the_trade(db_session):
    wrong = _order(db_session, side="BUY")  # a BUY order can't be a SELL's fill
    only = _order(db_session, side="SELL")
    assert orders.note_fill(db_session, "ENEL.MI", TxType.SELL, tx_id=6, order_id=wrong.id) is True
    db_session.commit()  # note_fill leaves the commit to its caller
    db_session.refresh(wrong)
    db_session.refresh(only)
    assert wrong.status == "open"
    assert only.status == "filled" and only.filled_transaction_id == 6


def test_deleting_the_fill_transaction_reopens_its_order(db_session):
    from app.routers.portfolio import create_transaction, delete_transaction
    from app.schemas import TransactionCreate

    o = _order(db_session, side="SELL")
    db_session.add(Transaction(ticker="ENEL.MI", type=TxType.BUY, date=date(2025, 1, 2),
                               quantity=5, price=70))
    db_session.commit()
    tx = create_transaction(
        TransactionCreate(ticker="ENEL.MI", type="SELL", date=date.today(), quantity=2,
                          price=81.0, order_id=o.id),
        db_session,
    )
    db_session.refresh(o)
    assert o.status == "filled" and o.filled_transaction_id == tx.id

    delete_transaction(tx.id, db_session)
    db_session.refresh(o)
    assert o.status == "open"
    assert o.filled_transaction_id is None and o.resolved_at is None
