"""Stage 9, E1: dividends suggested from Yahoo's stored history, confirmed or
dismissed, and the Income panel. Every page read here is offline."""
import threading
from datetime import date, timedelta

import pytest
import yfinance as yf
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import (
    DividendDecision,
    DividendEvent,
    PriceBar,
    Setting,
    SplitDecision,
    SplitEvent,
    TickerMeta,
    Transaction,
    TxType,
)
from app.services import dividends, fx, market_data, price_store

client = TestClient(app)
TODAY = date.today()


def day(n: int) -> date:
    """n days ago."""
    return TODAY - timedelta(days=n)


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def buy(ticker, when, qty, price=50.0, kind=TxType.BUY):
    add(Transaction(ticker=ticker, type=kind, date=when, quantity=qty, price=price))


def sell(ticker, when, qty, price=60.0):
    add(Transaction(ticker=ticker, type=TxType.SELL, date=when, quantity=qty, price=price))


def paid(ticker, when, amount):
    add(Transaction(ticker=ticker, type=TxType.DIVIDEND, date=when, quantity=0, price=amount))


def listed(ticker, *events, currency=""):
    add(*[DividendEvent(ticker=ticker, ex_date=d, amount=a, currency=currency) for d, a in events])


def suggestions():
    return client.get("/api/portfolio/dividends/suggestions").json()


def open_keys():
    return [(s["ticker"], s["ex_date"], s["amount"]) for s in suggestions()["suggestions"]]


def dividend_rows(ticker="AAA"):
    with SessionLocal() as db:
        return [
            (t.date, t.price)
            for t in db.scalars(
                select(Transaction).where(
                    Transaction.ticker == ticker, Transaction.type == TxType.DIVIDEND
                ).order_by(Transaction.id)
            )
        ]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Nothing in this file may reach Yahoo."""
    def boom(*a, **k):
        raise AssertionError("the network was reached")

    monkeypatch.setattr(yf, "download", boom)
    monkeypatch.setattr(yf, "Ticker", boom)
    monkeypatch.setattr(market_data, "fetch_daily_bars", boom)
    monkeypatch.setattr(market_data, "fetch_actions", boom)
    monkeypatch.setattr(market_data, "get_info", boom)
    monkeypatch.setattr(price_store, "get_closes", boom)
    # Quotes only for the cash ledger's same-currency rate (1.0, no quote).
    monkeypatch.setattr(market_data, "get_quotes", lambda tickers, fresh=False: {})


# ---------- what is suggested ----------


def test_shares_held_before_the_ex_date_times_the_amount(no_network):
    buy("AAA", day(300), 10)
    buy("AAA", day(200), 5)
    listed("AAA", (day(250), 0.5), (day(160), 0.5), (day(70), 0.55))
    assert open_keys() == [
        ("AAA", day(70).isoformat(), 8.25),     # 15 x 0.55
        ("AAA", day(160).isoformat(), 7.5),     # 15 x 0.5
        ("AAA", day(250).isoformat(), 5.0),     # 10 x 0.5
    ]
    first = suggestions()["suggestions"][0]
    assert first == {"ticker": "AAA", "ex_date": day(70).isoformat(), "shares": 15.0,
                     "per_share": 0.55, "amount": 8.25, "currency": "USD"}


def test_a_buy_on_the_ex_date_does_not_earn_it_and_a_sell_on_it_still_does(no_network):
    buy("AAA", day(300), 10)
    buy("AAA", day(160), 90)      # bought ON the ex-date: not entitled
    sell("AAA", day(70), 100)     # sold ON the ex-date: still entitled
    listed("AAA", (day(160), 0.5), (day(70), 0.5), (day(10), 0.5))
    assert open_keys() == [
        ("AAA", day(70).isoformat(), 50.0),    # 100 held before the 70-day ex-date
        ("AAA", day(160).isoformat(), 5.0),    # only the 10 held before
    ]


def test_a_position_closed_and_reopened_gets_nothing_for_the_gap(no_network):
    buy("AAA", day(400), 10)
    sell("AAA", day(300), 10)
    buy("AAA", day(100), 4)
    listed("AAA", (day(350), 1.0), (day(250), 1.0), (day(150), 1.0), (day(50), 1.0))
    assert open_keys() == [
        ("AAA", day(50).isoformat(), 4.0),
        ("AAA", day(350).isoformat(), 10.0),
    ]


def test_ex_dates_before_the_first_trade_and_rsu_grants(no_network):
    buy("AAA", day(200), 3, price=0.0, kind=TxType.RSU)  # a zero-price grant still holds shares
    listed("AAA", (day(300), 1.0), (day(100), 2.0))
    assert open_keys() == [("AAA", day(100).isoformat(), 6.0)]


def test_a_ticker_with_no_dividend_history_suggests_nothing(no_network):
    buy("AAA", day(200), 3)
    body = suggestions()
    assert body == {"suggestions": [], "dismissed": [], "waiting": [], "checked_at": None}


# ---------- matching a recorded dividend (dated on the payment day) ----------


def test_a_payment_weeks_after_the_ex_date_net_of_tax_covers_it(no_network):
    buy("AAA", day(400), 100)
    listed("AAA", (day(300), 1.0), (day(200), 1.0), (day(100), 1.0))
    paid("AAA", day(300) + timedelta(days=28), 85.0)    # 4 weeks later, 15% withheld
    paid("AAA", day(200) + timedelta(days=56), 65.0)    # 8 weeks later (London), 35% (Swiss)
    assert open_keys() == [("AAA", day(100).isoformat(), 100.0)]


def test_a_record_too_far_or_too_small_or_before_the_ex_date_does_not_cover_it(no_network):
    # Ex-dates far apart, so each record can only be meant for one of them.
    buy("AAA", day(800), 100)
    listed("AAA", (day(700), 1.0), (day(450), 1.0), (day(150), 1.0))
    paid("AAA", day(700) + timedelta(days=dividends.AFTER_EX_DAYS + 5), 100.0)  # too late
    paid("AAA", day(450) + timedelta(days=20), 30.0)    # 30% of the gross: another payment
    paid("AAA", day(150) - timedelta(days=dividends.BEFORE_EX_DAYS + 3), 100.0)  # well before
    assert [k[1] for k in open_keys()] == [d.isoformat() for d in (day(150), day(450), day(700))]


def test_one_record_covers_one_suggestion_only(no_network):
    # A monthly payer: three ex-dates a month apart, one payment recorded.
    buy("AAA", day(200), 100)
    listed("AAA", (day(90), 0.25), (day(60), 0.25), (day(30), 0.25))
    paid("AAA", day(60) + timedelta(days=15), 25.0)
    assert [k[1] for k in open_keys()] == [day(30).isoformat(), day(90).isoformat()]


def test_a_payment_belongs_to_the_last_ex_date_before_it(no_network):
    # Two quarterly ex-dates; the payment of the later one is recorded. It
    # fits both windows, and must not take the earlier one's place.
    buy("AAA", day(300), 100)
    listed("AAA", (day(120), 0.5), (day(30), 0.5))
    paid("AAA", day(10), 50.0)
    assert [k[1] for k in open_keys()] == [day(120).isoformat()]


def test_the_matching_constants_are_the_ones_the_pr_states(no_network):
    assert (dividends.BEFORE_EX_DAYS, dividends.AFTER_EX_DAYS) == (7, 95)
    assert (dividends.MATCH_MIN_RATIO, dividends.MATCH_MAX_RATIO) == (0.45, 1.15)
    assert dividends.in_band(100.0, 48.1)       # 35% withheld, then 26% on the rest
    assert not dividends.in_band(100.0, 40.0)
    assert dividends.in_window(day(100), day(100) + timedelta(days=77))  # a London lag


# ---------- confirm ----------


def confirm(ticker="AAA", ex=None, **extra):
    body = {"ticker": ticker, "ex_date": ex.isoformat(), **extra}
    return client.post("/api/portfolio/dividends/confirm", json=body)


def test_confirm_creates_the_dividend_like_a_hand_typed_one(no_network, monkeypatch):
    # The cash ledger reads the ticker's (cached) info for its currency, as
    # it always has; the suggestion endpoints never do.
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})
    add(Setting(key="base_currency", value="USD"))
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    r = confirm(ex=day(70))
    assert r.status_code == 201
    tx = r.json()
    assert (tx["ticker"], tx["type"], tx["date"], tx["quantity"], tx["price"], tx["fees"]) == (
        "AAA", "DIVIDEND", day(70).isoformat(), 0.0, 5.5, 0.0)
    assert tx["notes"] == f"ex-date {day(70).isoformat()}: 10 x 0.55 USD gross"
    assert open_keys() == []

    # Read everywhere as any DIVIDEND: the list, the cash ledger.
    listed_rows = client.get("/api/portfolio/transactions").json()
    assert [t["type"] for t in listed_rows] == ["DIVIDEND", "BUY"]
    assert listed_rows[0]["currency"] == "USD"
    cash = client.get("/api/portfolio/cash").json()
    assert cash["positions"][0]["dividends"] == 5.5


def test_confirm_takes_the_amount_and_date_the_owner_types(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    r = confirm(ex=day(70), amount=4.68, paid_on=day(45).isoformat(), notes="net of 15%")
    assert r.status_code == 201
    assert (r.json()["date"], r.json()["price"], r.json()["notes"]) == (
        day(45).isoformat(), 4.68, "net of 15%")


@pytest.mark.parametrize("extra,code", [
    ({"paid_on": (TODAY + timedelta(days=3)).isoformat()}, 422),  # the front door's date rule
    ({"paid_on": "1969-12-31"}, 422),
    ({"amount": 0}, 422),
    ({"amount": -5}, 422),
])
def test_confirm_is_held_to_the_same_rules_as_the_form(no_network, extra, code):
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    assert confirm(ex=day(70), **extra).status_code == code
    assert dividend_rows() == []
    assert open_keys() == [("AAA", day(70).isoformat(), 5.5)]  # still open


def test_confirm_of_something_not_suggested_is_refused(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    paid("AAA", day(50), 5.5)  # already recorded
    assert confirm(ex=day(70)).status_code == 404
    assert confirm(ex=day(71)).status_code == 404
    assert dividend_rows() == [(day(50), 5.5)]


def test_confirm_twice_makes_one_transaction(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    first, second = confirm(ex=day(70)), confirm(ex=day(70), amount=1.0)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["id"] == first.json()["id"]
    assert dividend_rows() == [(day(70), 5.5)]


def test_confirm_in_two_tabs_at_once_makes_one_transaction(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    start = threading.Barrier(4)
    answers = []

    def go():
        start.wait()
        r = TestClient(app).post("/api/portfolio/dividends/confirm",
                                 json={"ticker": "AAA", "ex_date": day(70).isoformat()})
        answers.append((r.status_code, r.json().get("id")))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(code for code, _ in answers) == [200, 200, 200, 201]
    assert len({tx_id for _, tx_id in answers}) == 1
    assert dividend_rows() == [(day(70), 5.5)]


def test_the_unique_key_catches_a_confirm_that_slipped_past_the_check(no_network, monkeypatch):
    # Both requests found no decision; the other one committed first. This
    # one's insert hits the unique key, its transaction is rolled back with
    # it, and it answers with the other one's transaction.
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    real = dividends.decision_for
    calls = {"n": 0}

    def late(db, ticker, ex_date):
        calls["n"] += 1
        if calls["n"] == 1:
            with SessionLocal() as other:
                tx = Transaction(ticker="AAA", type=TxType.DIVIDEND, date=day(70), price=5.5)
                other.add(tx)
                other.flush()
                other.add(DividendDecision(ticker="AAA", ex_date=day(70), status="confirmed",
                                           transaction_id=tx.id))
                other.commit()
            return None
        return real(db, ticker, ex_date)

    monkeypatch.setattr(dividends, "decision_for", late)
    monkeypatch.setattr(dividends, "build", lambda db, txs=None, today=None: dividends.Book(
        open=[dividends.Suggestion("AAA", day(70), 10, 0.55, 5.5, "USD")]))
    r = confirm(ex=day(70))
    assert r.status_code == 200
    assert dividend_rows() == [(day(70), 5.5)]


def test_a_confirm_that_lands_while_another_commits_answers_with_its_transaction(
    no_network, monkeypatch
):
    # The window CI hit (one of four simultaneous confirms answered 404):
    # this request found no decision, then the other one committed, so the
    # suggestion is no longer open when this one looks for it. It answers
    # 200 with the other one's transaction, like a second click.
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    real = dividends.decision_for
    calls = {"n": 0}
    made = {}

    def late(db, ticker, ex_date):
        calls["n"] += 1
        if calls["n"] == 1:
            with SessionLocal() as other:
                tx = Transaction(ticker="AAA", type=TxType.DIVIDEND, date=day(70), price=5.5)
                other.add(tx)
                other.flush()
                other.add(DividendDecision(ticker="AAA", ex_date=day(70), status="confirmed",
                                           transaction_id=tx.id))
                other.commit()
                made["id"] = tx.id
            return None
        return real(db, ticker, ex_date)

    monkeypatch.setattr(dividends, "decision_for", late)
    r = confirm(ex=day(70))
    assert r.status_code == 200
    assert r.json()["id"] == made["id"]
    assert dividend_rows() == [(day(70), 5.5)]


# ---------- a confirmed suggestion stays confirmed ----------


def test_a_confirmed_dividend_edited_down_or_moved_stays_confirmed(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(200), 1.0))
    tx = confirm(ex=day(200)).json()
    edited = {k: tx[k] for k in ("ticker", "type", "quantity", "fees", "notes")}
    # 40% lower and dated far outside the matching window.
    r = client.put(f"/api/portfolio/transactions/{tx['id']}",
                   json={**edited, "price": 6.0, "date": day(10).isoformat()})
    assert r.status_code == 200
    assert open_keys() == []


def test_deleting_the_confirmed_transaction_brings_the_suggestion_back(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(200), 1.0))
    tx = confirm(ex=day(200)).json()
    assert client.delete(f"/api/portfolio/transactions/{tx['id']}").status_code == 204
    assert open_keys() == [("AAA", day(200).isoformat(), 10.0)]
    with SessionLocal() as db:
        assert db.scalars(select(DividendDecision)).all() == []
    assert confirm(ex=day(200)).status_code == 201  # and it can be confirmed again


def test_turning_the_confirmed_row_into_something_else_reopens_it(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(200), 1.0))
    tx = confirm(ex=day(200)).json()
    r = client.put(f"/api/portfolio/transactions/{tx['id']}", json={
        "ticker": "BBB", "type": "DIVIDEND", "date": tx["date"], "quantity": 0,
        "price": 10.0, "fees": 0, "notes": ""})
    assert r.status_code == 200
    assert open_keys() == [("AAA", day(200).isoformat(), 10.0)]


def test_a_confirmed_row_does_not_cover_another_suggestion(no_network):
    # Confirmed for one ex-date, the row is that ex-date's: the fuzzy match
    # must not also count it for the next payment.
    buy("AAA", day(300), 10)
    listed("AAA", (day(120), 1.0), (day(60), 1.0))
    confirm(ex=day(120), paid_on=day(55).isoformat())
    assert open_keys() == [("AAA", day(60).isoformat(), 10.0)]


# ---------- dismiss ----------


def keys(*pairs):
    return {"items": [{"ticker": t, "ex_date": d.isoformat()} for t, d in pairs]}


def test_dismiss_is_remembered_and_restore_brings_it_back(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(200), 1.0), (day(100), 1.0))
    r = client.post("/api/portfolio/dividends/dismiss", json=keys(("aaa", day(200)), ("AAA", day(1))))
    assert r.json() == {"changed": 1}
    body = suggestions()
    assert [s["ex_date"] for s in body["suggestions"]] == [day(100).isoformat()]
    assert [s["ex_date"] for s in body["dismissed"]] == [day(200).isoformat()]
    assert client.post("/api/portfolio/dividends/dismiss", json=keys(("AAA", day(200)))).json() == {"changed": 0}
    assert confirm(ex=day(200)).status_code == 409

    assert client.post("/api/portfolio/dividends/restore", json=keys(("AAA", day(200)))).json() == {"changed": 1}
    assert len(suggestions()["suggestions"]) == 2


def test_a_dismissed_suggestion_stays_dismissed_when_yahoo_revises_it(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(200), 1.0))
    client.post("/api/portfolio/dividends/dismiss", json=keys(("AAA", day(200))))
    with SessionLocal() as db:  # next day Yahoo moves the ex-date and revises the amount
        db.delete(db.get(DividendEvent, ("AAA", day(200))))
        db.add(DividendEvent(ticker="AAA", ex_date=day(199), amount=1.1))
        db.commit()
    body = suggestions()
    assert body["suggestions"] == []
    assert [s["ex_date"] for s in body["dismissed"]] == [day(199).isoformat()]
    # Restore finds it under the new date too.
    assert client.post("/api/portfolio/dividends/restore", json=keys(("AAA", day(199)))).json() == {"changed": 1}


# ---------- a split the book does not include yet ----------


def test_suggestions_wait_while_a_split_is_unsettled_and_are_right_after_apply(no_network):
    # 10 shares bought before a 2-for-1. Yahoo lists every dividend on
    # today's basis: the real 1.00 per old share before the split is 0.50.
    split_day = day(150)
    buy("AAA", day(300), 10, price=100.0)
    add(PriceBar(ticker="AAA", date=day(300), close=50.0))
    add(SplitEvent(ticker="AAA", date=split_day, ratio=2.0))
    listed("AAA", (day(250), 0.5), (day(100), 0.5))

    body = suggestions()
    assert body["suggestions"] == []  # 10 x 0.5 would be half of what was paid
    assert body["waiting"] == [
        {"ticker": "AAA", "reason": "split", "detail": f"2-for-1 on {split_day.isoformat()}"}]
    assert client.post("/api/portfolio/dividends/confirm",
                       json={"ticker": "AAA", "ex_date": day(250).isoformat()}).status_code == 404

    r = client.post("/api/portfolio/splits", json={
        "ticker": "AAA", "ratio": 2.0, "effective_date": split_day.isoformat()})
    assert r.status_code == 200
    body = suggestions()
    assert body["waiting"] == []
    # On the adjusted basis: 20 shares x 0.5 = 10.00, what was really paid.
    assert open_keys() == [("AAA", day(100).isoformat(), 10.0), ("AAA", day(250).isoformat(), 10.0)]


def test_a_dismissed_split_offer_releases_the_suggestions(no_network):
    # The owner says the trades are right as they are: the suggestions use them.
    buy("AAA", day(300), 20, price=50.0)
    add(SplitEvent(ticker="AAA", date=day(150), ratio=2.0))   # no closes: a "check"
    listed("AAA", (day(100), 0.5))
    assert suggestions()["waiting"][0]["reason"] == "split"
    add(SplitDecision(ticker="AAA", effective_date=day(150), ratio=2.0, status="dismissed"))
    assert open_keys() == [("AAA", day(100).isoformat(), 10.0)]


# ---------- units and currencies ----------


def test_a_pence_ticker_lands_in_pounds(no_network):
    add(TickerMeta(ticker="AAA.L", currency="GBp"))
    fx.forget_stored()
    buy("AAA.L", day(300), 100, price=37.0)      # typed in pounds, as the form says
    listed("AAA.L", (day(100), 29.18))           # Yahoo: pence per share
    body = suggestions()["suggestions"]
    assert body == [{"ticker": "AAA.L", "ex_date": day(100).isoformat(), "shares": 100.0,
                     "per_share": pytest.approx(0.2918), "amount": 29.18, "currency": "GBP"}]
    tx = confirm("AAA.L", ex=day(100)).json()
    assert tx["price"] == 29.18
    # The recorded row reads like a hand-typed one: GBP, main units.
    row = next(t for t in client.get("/api/portfolio/transactions").json() if t["id"] == tx["id"])
    assert row["currency"] == "GBP"


def test_a_london_ticker_of_unknown_unit_waits(no_network):
    buy("AAA.L", day(300), 100, price=37.0)
    listed("AAA.L", (day(100), 29.18))
    body = suggestions()
    assert body["suggestions"] == []
    assert body["waiting"] == [{"ticker": "AAA.L", "reason": "unit", "detail": ""}]


def test_a_dividend_listed_in_another_currency_waits(no_network):
    add(TickerMeta(ticker="AAA.L", currency="GBp"))
    fx.forget_stored()
    buy("AAA.L", day(300), 100, price=37.0)
    listed("AAA.L", (day(100), 0.39), currency="USD")
    body = suggestions()
    assert body["suggestions"] == []
    assert body["waiting"] == [{"ticker": "AAA.L", "reason": "currency", "detail": ""}]


# ---------- a statement that brings the confirmed payment ----------


STATEMENT = """\
date,ticker,type,quantity,price,fees,notes
{paid},AAA,DIVIDEND,0,4.68,0,
{other},AAA,DIVIDEND,0,4.70,0,
"""


def test_an_import_skips_the_payment_already_confirmed_from_a_suggestion(no_network):
    buy("AAA", day(300), 10)
    listed("AAA", (day(120), 0.55), (day(40), 0.55))
    confirm(ex=day(120))  # recorded on the ex-date, gross 5.50
    content = STATEMENT.format(paid=(day(120) + timedelta(days=25)).isoformat(),
                               other=(day(40) + timedelta(days=25)).isoformat())

    preview = client.post("/api/portfolio/import/preview", json={"content": content}).json()
    assert any("already confirmed this dividend" in w for w in preview["warnings"])
    result = client.post("/api/portfolio/import", json={"content": content}).json()
    assert (result["imported"], result["skipped_duplicates"]) == (1, 1)
    assert dividend_rows() == [(day(120), 5.5), (day(40) + timedelta(days=25), 4.70)]
    assert open_keys() == []


# ---------- other readers ----------


def test_holdings_stay_a_list_with_a_session_on_every_row(stub_market):
    buy("AAA", day(300), 10)
    listed("AAA", (day(70), 0.55))
    add(SplitEvent(ticker="AAA", date=day(150), ratio=2.0))
    rows = client.get("/api/portfolio/holdings").json()
    assert isinstance(rows, list) and rows
    assert all("session" in r for r in rows)


# ---------- the Income panel ----------


def income():
    return client.get("/api/portfolio/income").json()


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def test_income_with_no_dividends_is_empty_but_well_formed(no_network):
    buy("AAA", day(300), 10)
    body = income()
    assert len(body["months"]) == 24 and all(m["total"] == 0 for m in body["months"])
    assert body["months"][-1]["key"] == month_key(TODAY)
    assert (body["years"], body["tickers"], body["holdings"]) == ([], [], [])
    assert (body["recorded_count"], body["last_12m"], body["forward_12m"]) == (0, 0.0, None)


def test_income_converts_each_payment_at_its_own_dates_rate(no_network):
    add(Setting(key="base_currency", value="EUR"))
    # USD -> EUR: 0.80 a year and a half ago, 0.90 since three months ago.
    add(PriceBar(ticker="USDEUR=X", date=day(600), close=0.80),
        PriceBar(ticker="USDEUR=X", date=day(90), close=0.90))
    buy("AAA", day(700), 10)
    paid("AAA", day(400), 10.0)    # at 0.80
    paid("AAA", day(30), 10.0)     # at 0.90
    paid("AAA", day(5), 20.0)      # at 0.90
    body = income()
    assert body["base_currency"] == "EUR"
    assert body["recorded_count"] == 3
    assert (body["last_12m"], body["prior_12m"]) == (27.0, 8.0)
    by_year = {y["key"]: y["total"] for y in body["years"]}
    assert sum(by_year.values()) == pytest.approx(35.0)
    months = {m["key"]: m for m in body["months"]}
    assert months[month_key(day(5))]["by_ticker"]["AAA"] >= 18.0
    assert body["unconverted"] == []


def test_income_without_a_stored_rate_says_so_instead_of_guessing(no_network):
    add(Setting(key="base_currency", value="EUR"))
    buy("AAA", day(300), 10)
    paid("AAA", day(30), 10.0)
    body = income()
    assert body["recorded_count"] == 0 and body["unconverted"] == ["USD"]


def test_income_estimate_and_yield_on_cost(no_network):
    add(Setting(key="base_currency", value="USD"))
    buy("AAA", day(500), 100, price=40.0)
    buy("BBB", day(500), 10, price=10.0)    # pays nothing: not a row
    listed("AAA", (day(400), 0.4), (day(300), 0.5), (day(200), 0.5), (day(100), 0.5), (day(10), 0.5))
    paid("AAA", day(180), 50.0)
    body = income()
    assert body["holdings"] == [{
        "ticker": "AAA", "currency": "USD", "shares": 100.0,
        "dps_12m": 2.0,                       # the four ex-dates of the last 12 months
        "forward": 200.0, "forward_base": 200.0,
        "yield_on_cost_pct": 5.0,             # 2.00 / 40.00
        "received_12m": 50.0, "note": "",
    }]
    assert body["forward_12m"] == 200.0 and body["forward_incomplete"] is False


def test_income_estimate_waits_for_an_unsettled_split(no_network):
    buy("AAA", day(500), 10, price=100.0)
    add(SplitEvent(ticker="AAA", date=day(150), ratio=2.0))
    listed("AAA", (day(100), 0.5))
    body = income()
    assert body["holdings"][0]["note"] == "split"
    assert body["holdings"][0]["forward"] is None and body["forward_incomplete"] is True
