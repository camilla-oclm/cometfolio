"""The ledger group of the 2026-12-22 code review: re-importing a statement
after a split (A2), trades and the orders they fill (B8, B9, G21), what an
applied split rescales and how it is undone (B10, G1), the dates of an
imported file (B13, G2), the oversell check's order (G2) and dividend tax
rows (G9). Everything runs on made-up tickers and numbers."""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import (
    AdviceCall,
    Alert,
    AlertRule,
    Candidate,
    CashFlow,
    DividendEvent,
    OpenOrder,
    PriceBar,
    SplitDecision,
    SplitEvent,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.services import importer

client = TestClient(app)
TODAY = date.today()
REVOLUT = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
GENERIC = "date,ticker,type,quantity,price,fees\n"


def ago(n: int) -> date:
    return TODAY - timedelta(days=n)


def stamp(n: int) -> datetime:
    """Noon UTC, n days ago: the same calendar day on any European clock."""
    return datetime.combine(ago(n), datetime.min.time()) + timedelta(hours=12)


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
        return [r.id for r in rows if hasattr(r, "id")]


def rows_of(model):
    with SessionLocal() as db:
        return list(db.scalars(select(model).order_by(model.id)))


def book(ticker="AAA"):
    return [(t.type.value, t.date, t.quantity, t.price) for t in rows_of(Transaction)
            if t.ticker == ticker]


def buy(day: date, qty, price, ticker="AAA", kind="BUY"):
    return f"{day.isoformat()}T15:00:00Z,{ticker},{kind} - MARKET,{qty},USD {price},,USD,1\n"


def imp(content, mapping=None):
    r = client.post("/api/portfolio/import", json={"content": content, "mapping": mapping or {}})
    assert r.status_code == 200, r.text
    return r.json()


def preview(content):
    r = client.post("/api/portfolio/import/preview", json={"content": content})
    assert r.status_code == 200, r.text
    return r.json()


def split(ratio, day: date, ticker="AAA"):
    r = client.post("/api/portfolio/splits", json={
        "ticker": ticker, "ratio": ratio, "effective_date": day.isoformat()})
    assert r.status_code == 200, r.text
    return r.json()


def post(status=201, **k):
    r = client.post("/api/portfolio/transactions", json=k)
    assert r.status_code == status, r.text
    return r.json()


def put(tx_id, status=200, **k):
    r = client.put(f"/api/portfolio/transactions/{tx_id}", json=k)
    assert r.status_code == status, r.text
    return r.json()


def order(ticker="AAA", side="BUY", placed=TODAY, **k):
    k.setdefault("quantity", 5)
    k.setdefault("limit_price", 48.0)
    return add(OpenOrder(ticker=ticker, side=side, order_type="limit", currency="USD",
                         placed_at=placed, **k))[0]


def orders():
    return {o.id: (o.status, o.filled_transaction_id) for o in rows_of(OpenOrder)}


# ---------- A2: a statement imported again after a split ----------


def test_an_undo_of_a_noted_split_is_seen_by_the_import_too(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(300), quantity=20, price=50.0,
                    notes=f"split 2-for-1 applied {ago(100).isoformat()}"))
    content = REVOLUT + buy(ago(300), 10, 100)
    assert imp(content)["imported"] == 0
    split(0.5, ago(100))
    assert imp(content)["imported"] == 0


def test_a_statement_imported_again_after_a_split_adds_nothing(stub_market):
    content = REVOLUT + buy(ago(100), 10, 100) + buy(ago(80), 3, 90.01, kind="SELL")
    assert imp(content)["imported"] == 2
    split(3, ago(10))
    before = book()

    assert preview(content)["warnings"] == []
    again = imp(content)
    assert (again["imported"], again["skipped_duplicates"]) == (0, 2)
    assert book() == before


def test_new_rows_of_a_longer_statement_still_come_in(stub_market):
    content = REVOLUT + buy(ago(100), 10, 100)
    imp(content)
    split(2, ago(10))
    res = imp(content + buy(ago(5), 1, 51))
    assert (res["imported"], res["skipped_duplicates"]) == (1, 1)
    assert book() == [("BUY", ago(100), 20, 50.0), ("BUY", ago(5), 1, 51.0)]


def test_same_day_repeats_survive_a_split(stub_market):
    one = buy(ago(100), 10, 100)
    imp(REVOLUT + one + one)
    split(2, ago(10))
    assert imp(REVOLUT + one + one)["imported"] == 0
    # A third identical fill is a new one: two stored rows answer two.
    assert imp(REVOLUT + one * 3)["imported"] == 1


def test_several_splits_are_followed_in_the_order_they_were_applied(stub_market):
    content = REVOLUT + buy(ago(100), 7, 100.03) + buy(ago(50), 7, 40.11)
    imp(content)
    split(3, ago(70))
    split(1.5, ago(20))
    assert [q for _, _, q, _ in book()] == [31.5, 10.5]
    assert imp(content)["imported"] == 0


def test_a_row_added_between_two_splits_is_recognised_too(stub_market):
    first, late = buy(ago(100), 10, 100), buy(ago(90), 4, 110)
    imp(REVOLUT + first)
    split(2, ago(50))
    imp(REVOLUT + first + late)          # `late` goes in as written
    split(3, ago(20))
    assert [(q, round(p, 4)) for _, _, q, p in book()] == [(60, 16.6667), (12, 36.6667)]
    assert imp(REVOLUT + first + late)["imported"] == 0


@pytest.mark.parametrize("ratio,label", [(2.0, "2-for-1"), (0.3, "1-for-3.3333")])
def test_a_split_known_only_from_its_note_counts(stub_market, ratio, label):
    # Applied before splits were recorded: the note is all there is, and it
    # writes the ratio with four decimals.
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(100), quantity=1000 * ratio,
                    price=100 / ratio, notes=f"split {label} applied {ago(10).isoformat()}"))
    assert rows_of(SplitDecision) == []
    assert imp(REVOLUT + buy(ago(100), 1000, 100))["imported"] == 0


def test_a_split_undone_no_longer_counts(stub_market):
    content = REVOLUT + buy(ago(100), 10, 100)
    imp(content)
    split(2, ago(10))
    split(0.5, ago(10))
    assert imp(content)["imported"] == 0          # the row is as written again
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(60), quantity=20, price=50.0))
    # Scaled by the undone split it would look like the stored 20 @ 50.
    assert imp(REVOLUT + buy(ago(60), 10, 100))["imported"] == 1


def test_a_dividend_is_cash_and_ignores_the_split(stub_market):
    line = f"{ago(60).isoformat()}T10:00:00Z,AAA,DIVIDEND,,,USD 12.50,USD,1\n"
    content = REVOLUT + buy(ago(100), 10, 100) + line
    imp(content)
    split(2, ago(10))
    assert imp(content)["imported"] == 0


def test_the_preview_and_the_import_agree_after_a_split(stub_market):
    # The sale of the new shares: were the preview to count the old buy as
    # missing or twice, its oversell warning would be wrong.
    content = REVOLUT + buy(ago(100), 10, 100)
    imp(content)
    split(2, ago(10))
    longer = content + buy(ago(5), 20, 55, kind="SELL")
    assert preview(longer)["warnings"] == []
    assert imp(longer)["imported"] == 1
    assert any("sells more" in w for w in
               preview(longer + buy(ago(4), 1, 55, kind="SELL"))["warnings"])


def test_a_fill_typed_by_hand_and_rounded_gets_a_warning(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(30), quantity=0.071, price=1400.0))
    content = REVOLUT + buy(ago(30), 0.07142857, 1400) + buy(ago(29), 1, 1350)
    warnings = preview(content)["warnings"]
    assert len(warnings) == 1
    assert ago(30).isoformat() in warnings[0] and "0.071 @ 1400" in warnings[0]
    assert imp(content)["imported"] == 2          # a warning, not a refusal


def test_the_rounded_fill_is_recognised_across_a_split(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(30), quantity=1.23, price=100.0))
    split(2, ago(10))
    warnings = preview(REVOLUT + buy(ago(30), 1.2345, 100))["warnings"]
    assert sum("already recorded" in w for w in warnings) == 1


def test_no_lookalike_warning_for_a_genuine_second_fill(stub_market):
    # The stored fill is in the file too: the other row is another trade.
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(30), quantity=10, price=100.0))
    content = REVOLUT + buy(ago(30), 10, 100.5) + buy(ago(30), 10, 100)
    assert preview(content)["warnings"] == []


def test_an_old_row_added_after_a_split_is_announced(stub_market):
    imp(REVOLUT + buy(ago(100), 10, 100))
    split(2, ago(10))
    content = REVOLUT + buy(ago(100), 10, 100) + buy(ago(90), 4, 110) + buy(ago(80), 2, 120)
    warnings = preview(content)["warnings"]
    assert len(warnings) == 1                     # one line for the two rows
    assert "2-for-1" in warnings[0] and "old share count" in warnings[0]
    assert ago(90).isoformat() in warnings[0] and ago(80).isoformat() in warnings[0]
    imp(content)
    assert ("BUY", ago(90), 4, 110.0) in book()   # as written


# ---------- B8: an old trade and today's order ----------


def test_an_old_trade_leaves_an_order_placed_later_alone(stub_market):
    oid = order(placed=TODAY)
    imp(REVOLUT + buy(ago(40), 3, 100))
    assert orders()[oid] == ("open", None)
    post(ticker="AAA", type="BUY", date=ago(400).isoformat(), quantity=3, price=100)
    assert orders()[oid] == ("open", None)


def test_a_trade_on_the_day_the_order_was_placed_fills_it(stub_market):
    oid = order(placed=ago(40))
    imp(REVOLUT + buy(ago(40), 5, 48))
    assert orders()[oid] == ("filled", None)


def test_only_the_order_that_existed_then_is_a_candidate(stub_market):
    old, new = order(placed=ago(20)), order(placed=TODAY)
    tx = post(ticker="AAA", type="BUY", date=ago(10).isoformat(), quantity=5, price=48)
    assert orders() == {old: ("filled", tx["id"]), new: ("open", None)}


def test_the_late_link_ignores_an_order_placed_after_the_trade(stub_market):
    oid = order(placed=TODAY, status="filled", resolved_at=datetime.now(timezone.utc))
    post(ticker="AAA", type="BUY", date=ago(40).isoformat(), quantity=5, price=48)
    assert orders()[oid] == ("filled", None)
    tx = post(ticker="AAA", type="BUY", date=TODAY.isoformat(), quantity=5, price=48)
    assert orders()[oid] == ("filled", tx["id"])


def test_a_named_order_is_linked_whatever_its_date(stub_market):
    oid = order(placed=TODAY)
    tx = post(ticker="AAA", type="BUY", date=ago(3).isoformat(), quantity=5, price=48,
              order_id=oid)
    assert orders()[oid] == ("filled", tx["id"])


# ---------- B9: editing a trade keeps or moves its links ----------


def call(ticker="AAA", action="buy"):
    return add(AdviceCall(report_id=1, kind="moves", created_at=stamp(5), ticker=ticker,
                          action=action, size_hint="", rationale="", times_affirmed=1))[0]


BODY = {"ticker": "AAA", "type": "BUY", "date": ago(3).isoformat(), "quantity": 5, "price": 48}


def test_a_change_of_notes_keeps_the_link_to_the_call(stub_market):
    cid = call()
    tx = post(**BODY, advice_call_id=cid)
    assert put(tx["id"], **BODY, notes="typed later")["advice_call_id"] == cid
    # Sent as null it is a wish: the link goes.
    assert put(tx["id"], **BODY, advice_call_id=None)["advice_call_id"] is None


@pytest.mark.parametrize("change", [{"ticker": "AAB"}, {"type": "RSU"}])
def test_the_link_goes_when_the_trade_is_no_longer_that_one(stub_market, change):
    tx = post(**BODY, advice_call_id=call())
    assert put(tx["id"], **{**BODY, **change})["advice_call_id"] is None


def test_a_link_sent_with_the_new_ticker_is_kept(stub_market):
    tx = post(**BODY, advice_call_id=call())
    other = call("AAB")
    assert put(tx["id"], **{**BODY, "ticker": "AAB"}, advice_call_id=other)["advice_call_id"] == other


def test_correcting_the_ticker_moves_the_fill(stub_market):
    wrong, right = order("AAA", placed=ago(9)), order("AAB", placed=ago(9))
    tx = post(**BODY)
    assert orders() == {wrong: ("filled", tx["id"]), right: ("open", None)}
    put(tx["id"], **{**BODY, "ticker": "AAB"})
    assert orders() == {wrong: ("open", None), right: ("filled", tx["id"])}
    # And back: the order reopened a moment ago is a candidate again.
    put(tx["id"], **BODY)
    assert orders() == {wrong: ("filled", tx["id"]), right: ("open", None)}


def test_correcting_the_side_moves_the_fill(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(90), quantity=50, price=40.0))
    bid, ask = order(placed=ago(9)), order(side="SELL", placed=ago(9))
    tx = post(**BODY)
    put(tx["id"], **{**BODY, "type": "SELL"})
    assert orders() == {bid: ("open", None), ask: ("filled", tx["id"])}


def test_an_edit_that_moves_nothing_leaves_the_orders_alone(stub_market):
    first = order(placed=ago(9))
    tx = post(**BODY)
    second = order(placed=ago(8))
    put(tx["id"], **{**BODY, "quantity": 4})
    assert orders() == {first: ("filled", tx["id"]), second: ("open", None)}


# ---------- G21: a cancelled order and its trade ----------


def test_deleting_a_trade_does_not_reopen_a_cancelled_order(stub_market):
    oid = order(placed=ago(9))
    tx = post(**BODY)
    r = client.patch(f"/api/orders/{oid}", json={"status": "cancelled"})
    assert r.json()["filled_transaction_id"] is None
    client.delete(f"/api/portfolio/transactions/{tx['id']}")
    assert orders()[oid] == ("cancelled", None)


def test_a_cancelled_order_that_kept_its_link_stays_cancelled(stub_market):
    # Rows cancelled before the link was cleared.
    tx = post(**BODY)
    oid = order(placed=ago(9), status="cancelled", filled_transaction_id=tx["id"])
    client.delete(f"/api/portfolio/transactions/{tx['id']}")
    assert orders()[oid] == ("cancelled", None)


# ---------- B10: what an applied split rescales ----------


def levels():
    """Every stored figure a split may move, by a readable name."""
    out = {}
    for o in rows_of(OpenOrder):
        out[f"order {o.notes}"] = (o.quantity, o.limit_price)
    for a in rows_of(Alert):
        out[f"alert {a.notes}"] = (a.threshold, a.triggered_price)
    for w in rows_of(WatchlistItem):
        out[f"watch {w.ticker}"] = (w.target_price, w.zone_low, w.zone_high, w.invalidation)
    for c in rows_of(Candidate):
        out[f"candidate {c.ticker}"] = (c.last_price, c.week52_low, c.week52_high)
    return out


def test_what_was_set_after_the_split_is_left_alone(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(100), quantity=10, price=100.0))
    order(placed=ago(20), notes="before", quantity=5, limit_price=96.0)
    order(placed=ago(10), notes="on the day")
    order(placed=ago(2), notes="after")
    add(Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=90.0, notes="before",
              created_at=stamp(20), triggered_at=stamp(15), triggered_price=88.0),
        Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=94.0, notes="fired after",
              created_at=stamp(20), triggered_at=stamp(9), triggered_price=46.0),
        Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=45.0, notes="after",
              created_at=stamp(9)))
    before = levels()

    counts = split(2, ago(10))
    assert (counts["orders_adjusted"], counts["alerts_adjusted"]) == (1, 2)
    assert levels() == {
        **before,
        "order before": (10, 48.0),
        "alert before": (45.0, 44.0),
        # The price it fired at was already the new one.
        "alert fired after": (47.0, 46.0),
    }
    split(0.5, ago(10))
    assert levels() == before


def test_every_price_of_a_watchlist_row_moves(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(100), quantity=10, price=100.0),
        WatchlistItem(ticker="AAA", added_at=stamp(50), zone_low=88.0, zone_high=92.0,
                      invalidation=80.0),                      # no target
        WatchlistItem(ticker="BBB", added_at=stamp(50), target_price=70.0))
    before = levels()
    assert split(4, ago(10))["watchlist_adjusted"] == 1
    assert levels() == {**before, "watch AAA": (None, 22.0, 23.0, 20.0)}
    split(0.25, ago(10))
    assert levels() == before


def test_a_watchlist_row_added_after_the_split_is_left_alone(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(100), quantity=10, price=100.0),
        WatchlistItem(ticker="AAA", added_at=stamp(9), target_price=45.0, zone_low=44.0,
                      zone_high=46.0))
    before = levels()
    assert split(2, ago(10))["watchlist_adjusted"] == 0
    assert levels() == before


def test_a_linked_alert_follows_what_it_watches(stub_market):
    # Both alerts were armed after the split, on levels typed or stated
    # before it: they must stay equal to the level they stand for.
    item, cid = add(
        WatchlistItem(ticker="AAA", added_at=stamp(50), target_price=90.0),
        AdviceCall(report_id=1, kind="moves", created_at=stamp(50), ticker="AAA", action="buy",
                   size_hint="", rationale="", times_affirmed=1, level=92.0))
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(100), quantity=10, price=100.0),
        Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=90.0, notes="bell",
              created_at=stamp(5), watchlist_item_id=item),
        Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=92.0, notes="anchor",
              created_at=stamp(5), advice_call_id=cid))
    split(2, ago(10))
    now = levels()
    assert now["watch AAA"][0] == now["alert bell"][0] == 45.0
    assert now["alert anchor"][0] == rows_of(AdviceCall)[0].level == 46.0


def test_a_candidates_reference_prices_move(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(30), quantity=10, price=100.0),
        Candidate(ticker="AAA", source="gap", created_at=stamp(40), last_price=100.0,
                  week52_low=60.0, week52_high=120.0),
        Candidate(ticker="BBB", source="gap", created_at=stamp(40), last_price=10.0))
    before = levels()
    split(2, ago(10))
    assert levels() == {**before, "candidate AAA": (50.0, 30.0, 60.0)}
    split(0.5, ago(10))
    assert levels() == before


def test_an_undo_typed_with_a_few_decimals_restores_the_book(stub_market):
    # A 3-for-1 has no exact decimal inverse: 0.333 is what a person types.
    content = REVOLUT + buy(ago(100), 10, 100)
    imp(content)
    order(placed=ago(20), notes="before", quantity=5, limit_price=96.0)
    split(3, ago(10))
    assert (book()[0][2], levels()["order before"]) == (30, (15, 32.0))
    split(0.333, ago(10))
    assert rows_of(SplitDecision) == []
    assert book()[0][2:] == pytest.approx((10, 100), rel=1e-12)
    assert levels()["order before"] == pytest.approx((5, 96), rel=1e-12)
    assert imp(content)["imported"] == 0


# ---------- G1: an apply followed by its undo ----------


def suggested():
    body = client.get("/api/portfolio/dividends/suggestions").json()
    return ([(s["shares"], s["per_share"], s["amount"]) for s in body["suggestions"]],
            [w["reason"] for w in body["waiting"]])


def offered():
    return [(o["ticker"], o["state"])
            for o in client.get("/api/portfolio/splits/offers").json()["offers"]]


def test_an_undone_split_is_offered_again(stub_market):
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(300), quantity=10, price=100.0),
        SplitEvent(ticker="AAA", date=ago(100), ratio=2.0),
        DividendEvent(ticker="AAA", ex_date=ago(200), amount=1.0),
        PriceBar(ticker="AAA", date=ago(300), close=50.0))
    before = (offered(), suggested())
    assert before[0] == [("AAA", "offer")]

    split(2, ago(100))
    assert offered() == []
    assert suggested() == ([(20, 1.0, 20.0)], [])

    split(0.5, ago(100))
    add(PriceBar(ticker="AAA", date=ago(300), close=50.0))   # the store refills
    assert (offered(), suggested()) == before
    # Applied for good after all.
    split(2, ago(100))
    assert offered() == []
    assert suggested() == ([(20, 1.0, 20.0)], [])


def test_undoing_a_split_known_only_from_its_note(stub_market):
    # Applied before splits were recorded: the undo removes it, it is not a
    # new 1-for-2 of its own.
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(300), quantity=20, price=50.0,
                    notes=f"split 2-for-1 applied {ago(100).isoformat()}"),
        SplitEvent(ticker="AAA", date=ago(100), ratio=2.0),
        PriceBar(ticker="AAA", date=ago(299), close=50.0))
    split(0.5, ago(100))
    assert book() == [("BUY", ago(300), 10, 100.0)]
    assert rows_of(SplitDecision) == []
    add(PriceBar(ticker="AAA", date=ago(300), close=50.0))
    assert offered() == [("AAA", "offer")]


def test_a_split_applied_again_after_an_undo_is_recorded(stub_market):
    # A trade entered between the apply and the undo carries only the undo's
    # note; that must not pass for a split of its own.
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(300), quantity=10, price=100.0))
    split(2, ago(100))
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(200), quantity=20, price=50.0))
    split(0.5, ago(100))
    split(2, ago(100))
    assert [(q, p) for _, _, q, p in book()] == [(20, 50.0), (20, 50.0)]
    assert [(d.ratio, d.status) for d in rows_of(SplitDecision)] == [(2.0, "applied")]
    again = client.post("/api/portfolio/splits", json={
        "ticker": "AAA", "ratio": 2, "effective_date": ago(100).isoformat()})
    assert again.status_code == 409


# ---------- B13: the dates of a file ----------


def parsed(*dates, header=GENERIC):
    return importer.parse_statement(header + "".join(f"{d},AAA,BUY,1,10,0\n" for d in dates))


def days(result):
    return [t.date.isoformat() for t in result.rows]


def test_one_row_settles_a_month_first_file():
    result = parsed("03/04/2026", "03/25/2026")
    assert days(result) == ["2026-03-04", "2026-03-25"]
    assert result.warnings == []


def test_one_row_settles_a_day_first_file():
    result = parsed("03/04/2026", "25/04/2026")
    assert days(result) == ["2026-04-03", "2026-04-25"]
    assert result.warnings == []


def test_an_undecided_file_is_read_day_first_with_one_warning():
    result = parsed("03/04/2026", "05/04/2026", "06/06/2026")
    assert days(result) == ["2026-04-03", "2026-04-05", "2026-06-06"]
    assert len(result.warnings) == 1
    assert "day first" in result.warnings[0] and "03/04/2026" in result.warnings[0]


def test_nothing_to_say_when_both_readings_agree():
    result = parsed("06/06/2026", "2026-07-01")
    assert days(result) == ["2026-06-06", "2026-07-01"]
    assert result.warnings == []


def test_rows_that_contradict_each_other_are_read_the_only_way_they_can_be():
    result = parsed("03/25/2026", "25/04/2026", "04/28/2026", "05/06/2026")
    # Two rows are month first, one is day first: the open one follows the two.
    assert days(result) == ["2026-03-25", "2026-04-25", "2026-04-28", "2026-05-06"]
    assert len(result.warnings) == 1
    assert "line 3" in result.warnings[0] and "month first" in result.warnings[0]


def test_an_impossible_slash_date_is_still_skipped():
    result = parsed("31/02/2026", "13/13/2026", "25/02/2026")
    assert days(result) == ["2026-02-25"]
    assert sum("skipped" in w for w in result.warnings) == 2


def test_future_rows_are_skipped_trades_and_cash_alike(stub_market):
    ahead = (TODAY + timedelta(days=200)).isoformat()
    content = ("date,ticker,type,quantity,price,fees,notes,currency,pair\n"
               f"{ahead},AAA,BUY,7,10,0,,,\n{ahead},,DEPOSIT,,500,,,USD,\n"
               f"{TODAY.isoformat()},AAA,BUY,1,10,0,,,\n{TODAY.isoformat()},,DEPOSIT,,20,,,USD,\n")
    assert sum("future" in w for w in preview(content)["warnings"]) == 2
    res = imp(content)
    assert (res["imported"], res["imported_cash_flows"]) == (1, 1)
    revolut = (REVOLUT + buy(TODAY + timedelta(days=3), 1, 10)
               + f"{ahead}T10:00:00Z,,CASH TOP-UP,,,USD 500,USD,1\n")
    result = importer.parse_statement(revolut)
    assert (result.rows, result.cash_flows) == ([], [])
    assert sum("future" in w for w in result.warnings) == 2


# ---------- G2: one order for the rows of a day ----------


def test_an_edited_sale_is_checked_where_the_replay_puts_it(stub_market):
    # The sale was entered before the day's buy: the replay reaches it first.
    add(Transaction(ticker="AAA", type=TxType.BUY, date=ago(9), quantity=10, price=100.0))
    sale = post(ticker="AAA", type="SELL", date=ago(5).isoformat(), quantity=10, price=105)
    post(ticker="AAA", type="BUY", date=ago(5).isoformat(), quantity=10, price=100)
    body = {"ticker": "AAA", "type": "SELL", "date": ago(5).isoformat(), "price": 105}
    put(sale["id"], **body, quantity=10)
    r = put(sale["id"], status=422, **body, quantity=15)
    assert r["detail"].startswith("You hold 10 of AAA")       # the form keys on "You hold "
    assert "entered later than this sale" in r["detail"]
    assert put(sale["id"], **body, quantity=15, allow_oversell=True)["quantity"] == 15
    # More than the whole day holds: the usual hint.
    r = put(sale["id"], status=422, **body, quantity=50)
    assert "earlier buys are missing" in r["detail"]


def test_a_sale_added_after_the_days_buy_counts_it(stub_market):
    post(ticker="AAA", type="BUY", date=ago(5).isoformat(), quantity=10, price=100)
    post(ticker="AAA", type="SELL", date=ago(5).isoformat(), quantity=10, price=105)


def test_a_file_newest_first_is_imported_oldest_first(stub_market):
    content = GENERIC + (
        f"{ago(3).isoformat()},AAA,SELL,4,120,0\n"
        f"{ago(5).isoformat()},AAA,SELL,10,105,0\n"
        f"{ago(5).isoformat()},AAA,BUY,10,100,0\n"
        f"{ago(9).isoformat()},AAA,BUY,4,90,0\n")
    assert preview(content)["warnings"] == []
    imp(content)
    assert [(t, d) for t, d, _, _ in book()] == [
        ("BUY", ago(9)), ("BUY", ago(5)), ("SELL", ago(5)), ("SELL", ago(3))]
    assert client.get("/api/portfolio/tickers").json()["holdings"] == []


def test_the_times_of_a_statement_tell_its_order_within_a_day(stub_market):
    d = ago(5).isoformat()
    content = REVOLUT + (
        f"{d}T16:00:00Z,AAA,SELL - MARKET,10,105,,USD,1\n"
        f"{d}T15:00:00Z,AAA,BUY - MARKET,10,100,,USD,1\n"
        f"{d}T09:00:00Z,,CASH TOP-UP,,,USD 1000,USD,1\n")
    imp(content)
    assert [t for t, *_ in book()] == ["BUY", "SELL"]


def test_a_file_in_no_clear_order_stays_as_it_is():
    # Grouped by ticker: turning it round would put a sale before its buy.
    content = GENERIC + ("2026-03-05,AAA,BUY,1,10,0\n2026-01-07,BBB,BUY,1,10,0\n"
                         "2026-01-07,BBB,SELL,1,11,0\n2026-02-01,CCC,BUY,1,10,0\n")
    assert [t.ticker for t in importer.parse_statement(content).rows] == ["AAA", "BBB", "BBB", "CCC"]


def test_the_apps_own_export_keeps_its_order(stub_market):
    # Trades first, then the cash rows: the older deposit at the end says
    # nothing about the order of the trades before it.
    content = ("date,ticker,type,quantity,price,fees,notes,currency\n"
               f"{ago(5).isoformat()},AAA,BUY,10,100,0,,USD\n"
               f"{ago(5).isoformat()},AAA,SELL,10,105,0,,USD\n"
               f"{ago(9).isoformat()},,DEPOSIT,,1000,,,USD\n")
    imp(content)
    assert [t for t, *_ in book()] == ["BUY", "SELL"]


def test_cash_rows_follow_the_same_order(stub_market):
    content = ("date,ticker,type,quantity,price,fees,notes,currency\n"
               f"{ago(3).isoformat()},,DEPOSIT,,30,,,USD\n{ago(4).isoformat()},,DEPOSIT,,40,,,USD\n")
    imp(content)
    assert [f.amount for f in rows_of(CashFlow)] == [40, 30]


# ---------- G9: dividend tax rows ----------


def test_only_a_dividend_is_a_dividend():
    d = "2026-03-02T15:00:00Z"
    result = importer.parse_statement(REVOLUT + (
        f"{d},AAA,DIVIDEND,,,USD 2.00,USD,1\n"
        f"{d},AAA,DIVIDEND TAX (CORRECTION),,,USD 0.36,USD,1\n"
        f"{d},AAA,DIVIDEND TAX (CORRECTION),,,USD -0.36,USD,1\n"))
    assert [(t.type, t.price) for t in result.rows] == [(TxType.DIVIDEND, 2.0)]
    assert sum("DIVIDEND TAX (CORRECTION)" in w for w in result.warnings) == 2
