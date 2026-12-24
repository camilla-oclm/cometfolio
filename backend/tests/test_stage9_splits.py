"""Stage 9, E9: the splits Yahoo lists are offered on the holding when the
book does not include them yet, never applied by themselves, and never
offered (or applied) twice."""
import threading
from datetime import date, timedelta

import pytest
import yfinance as yf
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import (
    DividendEvent,
    PriceBar,
    SplitDecision,
    SplitEvent,
    TickerMeta,
    Transaction,
    TxType,
)
from app.services import corporate_actions, fx, market_data, price_store

client = TestClient(app)
TODAY = date.today()


def day(n: int) -> date:
    """n days ago."""
    return TODAY - timedelta(days=n)


SPLIT_DAY = day(100)


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def trade(ticker, kind, when, qty, price, notes=""):
    add(Transaction(ticker=ticker, type=kind, date=when, quantity=qty, price=price, notes=notes))


def bars(ticker, closes):
    add(*[PriceBar(ticker=ticker, date=d, close=c) for d, c in closes.items()])


def listed(ticker, when=SPLIT_DAY, ratio=2.0):
    add(SplitEvent(ticker=ticker, date=when, ratio=ratio))


def offers():
    body = client.get("/api/portfolio/splits/offers").json()
    return {(o["ticker"], o["date"]): o for o in body["offers"]}, body["dismissed"]


def trades_of(ticker):
    with SessionLocal() as db:
        return [
            (t.date, t.quantity, t.price)
            for t in db.scalars(
                select(Transaction).where(Transaction.ticker == ticker).order_by(Transaction.id)
            )
        ]


@pytest.fixture
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the network was reached")

    monkeypatch.setattr(yf, "download", boom)
    monkeypatch.setattr(yf, "Ticker", boom)
    monkeypatch.setattr(market_data, "fetch_daily_bars", boom)
    monkeypatch.setattr(market_data, "fetch_actions", boom)
    monkeypatch.setattr(market_data, "get_quotes", boom)
    monkeypatch.setattr(market_data, "get_info", boom)
    monkeypatch.setattr(price_store, "get_closes", boom)


def old_basis_book(ticker="AAA"):
    """Two trades before a 2-for-1 at prices twice the (adjusted) stored
    closes of their days, and one after it."""
    trade(ticker, TxType.BUY, day(300), 10, 100.0)
    trade(ticker, TxType.BUY, day(200), 5, 120.0)
    trade(ticker, TxType.BUY, day(50), 4, 70.0)
    bars(ticker, {day(300): 50.5, day(200): 59.0, day(50): 70.0})
    listed(ticker)


# ---------- the offer ----------


def test_a_split_the_trades_do_not_include_is_offered(no_network):
    old_basis_book()
    found, dismissed = offers()
    assert dismissed == []
    assert found == {("AAA", SPLIT_DAY.isoformat()): {
        "ticker": "AAA", "date": SPLIT_DAY.isoformat(), "ratio": 2.0, "label": "2-for-1",
        "state": "offer", "reason": "", "trades": 2, "held": True,
    }}


def test_reading_the_offers_never_changes_a_trade(no_network):
    old_basis_book()
    before = trades_of("AAA")
    for _ in range(3):
        offers()
    assert trades_of("AAA") == before
    with SessionLocal() as db:
        assert db.scalars(select(SplitDecision)).all() == []


def test_a_split_before_the_first_trade_or_in_the_future_is_nothing(no_network):
    trade("AAA", TxType.BUY, day(50), 4, 70.0)
    bars("AAA", {day(50): 70.0})
    listed("AAA", day(100))        # before the first trade
    listed("AAA", day(50), 3.0)    # on the first trade's day: already post-split
    listed("AAA", day(-5), 5.0)    # dated in the future
    assert offers() == ({}, [])


def test_applying_the_offer_records_it_and_it_is_never_offered_again(stub_market):
    old_basis_book()
    r = client.post("/api/portfolio/splits", json={
        "ticker": "AAA", "ratio": 2.0, "effective_date": SPLIT_DAY.isoformat(),
    })
    assert r.status_code == 200 and r.json()["transactions_adjusted"] == 2
    assert trades_of("AAA") == [(day(300), 20, 50.0), (day(200), 10, 60.0), (day(50), 4, 70.0)]
    with SessionLocal() as db:
        row = db.scalars(select(SplitDecision)).one()
        assert (row.ticker, row.effective_date, row.ratio, row.status) == (
            "AAA", SPLIT_DAY, 2.0, "applied")
    # apply_split emptied the price store: there is no price evidence now,
    # and the offer still stays away because the apply is recorded.
    with SessionLocal() as db:
        assert db.scalars(select(PriceBar).where(PriceBar.ticker == "AAA")).all() == []
    assert offers() == ({}, [])


def test_applying_twice_applies_once(stub_market):
    old_basis_book()
    body = {"ticker": "AAA", "ratio": 2.0, "effective_date": SPLIT_DAY.isoformat()}
    assert client.post("/api/portfolio/splits", json=body).status_code == 200
    again = client.post("/api/portfolio/splits", json=body)
    assert again.status_code == 409
    assert "already applied" in again.json()["detail"]
    assert trades_of("AAA")[0] == (day(300), 20, 50.0)  # doubled once, not twice
    with SessionLocal() as db:
        assert len(db.scalars(select(SplitDecision)).all()) == 1


def test_two_applies_at_the_same_moment_apply_once(stub_market):
    old_basis_book()
    body = {"ticker": "AAA", "ratio": 2.0, "effective_date": SPLIT_DAY.isoformat()}
    start = threading.Barrier(4)
    codes = []

    def go():
        start.wait()
        codes.append(TestClient(app).post("/api/portfolio/splits", json=body).status_code)

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409, 409, 409]
    assert trades_of("AAA")[0] == (day(300), 20, 50.0)


def test_the_unique_key_refuses_a_second_apply_that_slipped_past_the_check(db_session, monkeypatch):
    # The race itself: both requests looked before either wrote. The second
    # one's row hits the unique key, and nothing of it is kept.
    db_session.add(Transaction(ticker="AAA", type=TxType.BUY, date=day(300),
                               quantity=10, price=100.0))
    db_session.commit()
    real = corporate_actions._record_applied

    def racing(db, ticker, ratio, effective_date):
        db.add(SplitDecision(ticker=ticker, effective_date=effective_date, ratio=ratio,
                             status="applied"))
        db.flush()        # what the other request committed a moment ago
        db.expire_all()
        monkeypatch.setattr(corporate_actions, "_record_applied", real)
        db.add(SplitDecision(ticker=ticker, effective_date=effective_date, ratio=ratio,
                             status="applied"))

    monkeypatch.setattr(corporate_actions, "_record_applied", racing)
    with pytest.raises(corporate_actions.AlreadyApplied):
        corporate_actions.apply_split(db_session, "AAA", 2.0, SPLIT_DAY)
    tx = db_session.scalars(select(Transaction)).one()
    assert (tx.quantity, tx.price, tx.notes) == (10, 100.0, "")


def test_the_manual_form_records_the_split_too(stub_market):
    old_basis_book()
    # Typed by hand three days after Yahoo's date, with no trade in between.
    r = client.post("/api/portfolio/splits", json={
        "ticker": "AAA", "ratio": 2.0, "effective_date": (SPLIT_DAY + timedelta(days=3)).isoformat(),
    })
    assert r.status_code == 200
    assert offers() == ({}, [])


def test_applying_the_inverse_on_the_same_day_undoes_the_record(stub_market):
    old_basis_book()
    body = {"ticker": "AAA", "ratio": 2.0, "effective_date": SPLIT_DAY.isoformat()}
    client.post("/api/portfolio/splits", json=body)
    undo = client.post("/api/portfolio/splits", json={**body, "ratio": 0.5})
    assert undo.status_code == 200
    assert trades_of("AAA")[0] == (day(300), 10, 100.0)
    with SessionLocal() as db:
        assert db.scalars(select(SplitDecision)).all() == []
    # The split can be applied again afterwards.
    assert client.post("/api/portfolio/splits", json=body).status_code == 200


# ---------- splits the trades already reflect ----------


def test_a_split_applied_through_the_endpoint_before_this_stage_is_not_offered(no_network):
    # What the endpoint left behind before there was a table: the note on
    # every trade it rescaled. No decision row, no stored closes.
    note = f"split 2-for-1 applied {SPLIT_DAY.isoformat()}"
    trade("AAA", TxType.BUY, day(300), 20, 50.0, notes=f"first lot · {note}")
    trade("AAA", TxType.SELL, day(200), 4, 60.0, notes=note)
    trade("AAA", TxType.BUY, day(50), 4, 70.0)
    listed("AAA")
    assert offers() == ({}, [])


def test_a_note_for_another_split_does_not_hide_this_one(no_network):
    trade("AAA", TxType.BUY, day(300), 30, 33.4, notes=f"split 3-for-1 applied {day(250).isoformat()}")
    bars("AAA", {day(300): 16.6})
    listed("AAA", day(250), 3.0)
    listed("AAA", SPLIT_DAY, 2.0)
    found, _ = offers()
    assert list(found) == [("AAA", SPLIT_DAY.isoformat())]
    assert found[("AAA", SPLIT_DAY.isoformat())]["state"] == "offer"


def test_a_split_applied_by_editing_the_trades_by_hand_is_not_offered(no_network):
    # No note, no record: the prices are simply on the new basis already.
    trade("AAA", TxType.BUY, day(300), 20, 50.0)
    trade("AAA", TxType.SELL, day(200), 4, 61.0)
    trade("AAA", TxType.BUY, day(50), 4, 70.0)
    bars("AAA", {day(300): 50.5, day(200): 59.0, day(50): 70.0})
    listed("AAA")
    assert offers() == ({}, [])


def test_a_trade_on_a_weekend_uses_the_last_close_before_it(no_network):
    trade("AAA", TxType.RSU, day(300), 10, 100.0)
    bars("AAA", {day(303): 50.0})  # the nearest stored close, 3 days earlier
    listed("AAA")
    assert offers()[0][("AAA", SPLIT_DAY.isoformat())]["state"] == "offer"


def test_london_prices_are_compared_in_pounds_not_pence(no_network):
    add(TickerMeta(ticker="AAA.L", currency="GBp"))
    fx.forget_stored()
    trade("AAA.L", TxType.BUY, day(300), 100, 5.0)   # typed in pounds, new basis
    bars("AAA.L", {day(300): 495.0})                  # stored in pence
    listed("AAA.L")
    assert offers() == ({}, [])


def test_two_splits_one_applied_one_not_offer_only_the_missing_one(no_network):
    # A 4-for-1 then a 10-for-1. The trade was rescaled for the first (its
    # note says so) and not for the second: its price sits 10x above the
    # stored close. Read alone, "10x" is nearer to 4 than to 1 and the first
    # split would be offered again; the two are read together instead.
    first, second = day(400), day(100)
    trade("AAA", TxType.BUY, day(500), 40, 100.0, notes=f"split 4-for-1 applied {first.isoformat()}")
    bars("AAA", {day(500): 10.0})
    listed("AAA", first, 4.0)
    listed("AAA", second, 10.0)
    found, _ = offers()
    assert {k: v["state"] for k, v in found.items()} == {("AAA", second.isoformat()): "offer"}


def test_two_unrecorded_splits_both_missing_are_both_offered(no_network):
    first, second = day(400), day(100)
    trade("AAA", TxType.BUY, day(500), 1, 400.0)
    bars("AAA", {day(500): 10.0})      # 400 = 10 x 4 x 10
    listed("AAA", first, 4.0)
    listed("AAA", second, 10.0)
    found, _ = offers()
    assert {k[1]: v["state"] for k, v in found.items()} == {
        first.isoformat(): "offer", second.isoformat(): "offer"}


def test_stored_closes_are_read_without_their_dividend_adjustment(no_network):
    # A high yield over many years: Yahoo's adjusted close of an old day sits
    # far below what the share traded at. Ten dividends of 5 on a share at
    # 100 leave the adjusted close of the buy day near 60. The buy at 100
    # (new basis, split already in) would look like "1.67 x the close":
    # nearer to the old basis of a 2-for-1 than to the new one.
    ex_dates = [day(100 + 300 * k) for k in range(10)]            # newest first
    closes = {}
    factor = 1.0
    for ex in ex_dates:
        closes[ex - timedelta(days=1)] = round(100.0 * factor * (1 - 5 / 100.0), 6)
        factor *= 1 - 5 / 100.0
    buy_day = ex_dates[-1] - timedelta(days=20)
    closes[buy_day] = round(100.0 * factor, 6)
    assert closes[buy_day] < 61
    bars("AAA", closes)
    add(*[DividendEvent(ticker="AAA", ex_date=ex, amount=5.0) for ex in ex_dates])
    trade("AAA", TxType.BUY, buy_day, 10, 100.0)
    listed("AAA", day(90), 2.0)

    with SessionLocal() as db:
        raw = corporate_actions._raw_closes(db, "AAA")
        assert raw.on(buy_day) == pytest.approx(100.0, rel=1e-6)
    assert offers() == ({}, [])  # the split is in the trades: not offered


# ---------- when the prices cannot tell ----------


def state_of(ticker="AAA", when=SPLIT_DAY):
    offer = offers()[0][(ticker, when.isoformat())]
    return offer["state"], offer["reason"]


def test_no_stored_close_for_those_days_is_a_question_not_an_offer(no_network):
    trade("AAA", TxType.BUY, day(300), 10, 100.0)
    bars("AAA", {day(250): 50.0})  # nothing within a week of the trade
    listed("AAA")
    assert state_of() == ("check", "no_prices")


def test_zero_price_grants_alone_cannot_tell(no_network):
    trade("AAA", TxType.RSU, day(300), 10, 0.0)
    bars("AAA", {day(300): 50.0})
    listed("AAA")
    assert state_of() == ("check", "no_priced_trades")


def test_a_zero_price_grant_does_not_spoil_the_other_trades(no_network):
    trade("AAA", TxType.RSU, day(310), 10, 0.0)
    trade("AAA", TxType.BUY, day(300), 10, 100.0)
    bars("AAA", {day(310): 50.0, day(300): 50.0})
    listed("AAA")
    assert state_of() == ("offer", "")


@pytest.mark.parametrize("ratio", [1.032, 0.95, 1.05])
def test_a_ratio_close_to_one_is_a_question(no_network, ratio):
    # A spin-off or a small consolidation: the price moves less than on an
    # ordinary day, whatever the trades' basis.
    trade("AAA", TxType.BUY, day(300), 10, 100.0)
    bars("AAA", {day(300): 100.0})
    listed("AAA", SPLIT_DAY, ratio)
    assert state_of() == ("check", "small_ratio")


def test_a_price_that_fits_neither_basis_is_a_question(no_network):
    trade("AAA", TxType.BUY, day(300), 10, 71.0)   # 1.42 x the close: between 1 and 2
    bars("AAA", {day(300): 50.0})
    listed("AAA")
    assert state_of() == ("check", "unclear")
    with SessionLocal() as db:
        db.scalars(select(Transaction)).one().price = 500.0  # 10 x the close
        db.commit()
    assert state_of() == ("check", "unclear")


def test_some_trades_adjusted_and_some_not_is_a_warning_without_an_apply(no_network):
    trade("AAA", TxType.BUY, day(300), 20, 50.0)    # adjusted
    trade("AAA", TxType.BUY, day(200), 5, 120.0)    # not adjusted
    bars("AAA", {day(300): 50.5, day(200): 59.0})
    listed("AAA")
    assert state_of() == ("mixed", "mixed")


def test_a_london_ticker_of_unknown_unit_gives_no_price_evidence(no_network):
    trade("AAA.L", TxType.BUY, day(300), 100, 10.0)
    bars("AAA.L", {day(300): 500.0})   # pence or pounds? nobody said
    listed("AAA.L")
    assert state_of("AAA.L") == ("check", "no_prices")


# ---------- dismiss and restore ----------


def test_dismissing_an_offer_is_remembered_and_can_be_taken_back(no_network):
    old_basis_book()
    key = {"ticker": "aaa", "date": SPLIT_DAY.isoformat(), "ratio": 2.0}
    assert client.post("/api/portfolio/splits/offers/dismiss", json=key).json() == {"changed": 1}
    assert client.post("/api/portfolio/splits/offers/dismiss", json=key).json() == {"changed": 0}
    found, dismissed = offers()
    assert found == {}
    assert dismissed == [
        {"ticker": "AAA", "date": SPLIT_DAY.isoformat(), "ratio": 2.0, "label": "2-for-1"}]
    assert trades_of("AAA")[0] == (day(300), 10, 100.0)  # dismissing changes no trade

    assert client.post("/api/portfolio/splits/offers/restore", json=key).json() == {"changed": 1}
    found, dismissed = offers()
    assert list(found) == [("AAA", SPLIT_DAY.isoformat())] and dismissed == []


def test_only_a_listed_split_can_be_dismissed(no_network):
    old_basis_book()
    r = client.post("/api/portfolio/splits/offers/dismiss",
                    json={"ticker": "AAA", "date": SPLIT_DAY.isoformat(), "ratio": 3.0})
    assert r.status_code == 404
    r = client.post("/api/portfolio/splits/offers/dismiss",
                    json={"ticker": "ZZZ", "date": SPLIT_DAY.isoformat(), "ratio": 2.0})
    assert r.status_code == 404


def test_a_dismissed_offer_applied_by_hand_later_becomes_applied(stub_market):
    old_basis_book()
    key = {"ticker": "AAA", "date": SPLIT_DAY.isoformat(), "ratio": 2.0}
    client.post("/api/portfolio/splits/offers/dismiss", json=key)
    r = client.post("/api/portfolio/splits", json={
        "ticker": "AAA", "ratio": 2.0, "effective_date": SPLIT_DAY.isoformat()})
    assert r.status_code == 200
    with SessionLocal() as db:
        assert [d.status for d in db.scalars(select(SplitDecision))] == ["applied"]
    assert offers() == ({}, [])


def test_an_offer_for_a_name_no_longer_held_says_so(no_network):
    trade("AAA", TxType.BUY, day(300), 10, 100.0)
    trade("AAA", TxType.SELL, day(200), 10, 120.0)
    bars("AAA", {day(300): 50.5, day(200): 59.0})
    listed("AAA")
    found, _ = offers()
    assert found[("AAA", SPLIT_DAY.isoformat())]["held"] is False
    assert found[("AAA", SPLIT_DAY.isoformat())]["state"] == "offer"
