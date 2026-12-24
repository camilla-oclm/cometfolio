"""Stage 3 (cash ledger): cash-flow kinds (E7), exchanges (E8), editing (F2),
the export round trip (A2) and the base-currency change (A8)."""
import importlib.util
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

from app.database import SessionLocal
from app.main import app
from app.models import CashFlow, Setting, Transaction, TxType
from app.services import advisor, cash, goal, importer
from app.services.portfolio import build_history

client = TestClient(app)


def post_flow(day="2026-01-05", amount=100.0, currency="USD", notes="", **extra):
    return client.post(
        "/api/cashflows",
        json={"date": day, "amount": amount, "currency": currency, "notes": notes, **extra},
    )


def kinds_in_db():
    with SessionLocal() as db:
        return [(f.kind, f.amount, f.currency, f.pair_id)
                for f in db.scalars(select(CashFlow).order_by(CashFlow.id)).all()]


# ---------- E7: the migration fills kind from what is stored ----------


# ---------- E7: the importer sets kind ----------

STATEMENT = (
    "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
    "2026-01-08T10:00:00Z,,CASH TOP-UP,,,USD 1000,USD,1.0\n"
    "2026-01-09T10:00:00Z,,CASH WITHDRAWAL,,,USD -200,USD,1.0\n"
    "2026-01-10T10:00:00Z,,STOCKS PROMOTION REWARD,,,USD 3,USD,1.0\n"
    "2026-01-11T10:00:00Z,,INTEREST,,,USD 0.5,USD,1.0\n"
)


def test_importer_sets_the_kind_from_the_statement_row():
    flows = importer.parse_statement(STATEMENT).cash_flows
    assert [f.kind for f in flows] == ["deposit", "withdrawal", "reward", "interest"]


def test_statement_commit_stores_the_kind():
    r = client.post("/api/portfolio/import", json={"content": STATEMENT, "mapping": {}})
    assert r.json()["imported_cash_flows"] == 4
    assert [k[0] for k in kinds_in_db()] == ["deposit", "withdrawal", "reward", "interest"]


def test_a_flow_added_by_hand_gets_its_kind_from_the_sign_or_the_request():
    assert post_flow(amount=100).json()["kind"] == "deposit"
    assert post_flow(amount=-40).json()["kind"] == "withdrawal"
    assert post_flow(amount=2, kind="interest").json()["kind"] == "interest"
    assert post_flow(amount=3, kind="reward").json()["kind"] == "reward"
    assert post_flow(amount=-3, kind="deposit").status_code == 422
    assert post_flow(amount=3, kind="withdrawal").status_code == 422
    assert post_flow(amount=3, kind="exchange").status_code == 422
    assert post_flow(amount=3, kind="bonus").status_code == 422


# ---------- E7: what counts as money put in ----------

def _mixed(db):
    db.add_all([
        CashFlow(date=date(2026, 1, 8), amount=1000, currency="USD", notes="", kind="deposit"),
        CashFlow(date=date(2026, 1, 9), amount=-100, currency="USD", notes="",
                 kind="withdrawal"),
        CashFlow(date=date(2026, 1, 10), amount=7, currency="USD", notes="Interest",
                 kind="interest"),
        CashFlow(date=date(2026, 1, 11), amount=3, currency="USD", notes="Promotion reward",
                 kind="reward"),
        CashFlow(date=date(2026, 1, 12), amount=-500, currency="USD", notes="",
                 kind="exchange", pair_id=1),
        CashFlow(date=date(2026, 1, 12), amount=460, currency="EUR", notes="",
                 kind="exchange", pair_id=1),
    ])
    db.commit()


def test_goal_net_deposited_counts_only_deposits_and_withdrawals(db_session, stub_market):
    _mixed(db_session)
    flows = goal.cash_flow_totals(db_session, "USD")
    assert flows["count"] == 2
    assert flows["deposited"] == pytest.approx(1000)
    assert flows["withdrawn"] == pytest.approx(100)
    assert flows["net"] == pytest.approx(900)


def test_first_flow_date_skips_interest_and_exchanges(db_session):
    db_session.add_all([
        CashFlow(date=date(2025, 12, 1), amount=1, currency="USD", notes="", kind="interest"),
        CashFlow(date=date(2025, 12, 2), amount=-5, currency="USD", notes="", kind="exchange",
                 pair_id=1),
        CashFlow(date=date(2026, 1, 8), amount=10, currency="USD", notes="", kind="deposit"),
    ])
    db_session.commit()
    assert goal.first_flow_date(db_session) == date(2026, 1, 8)


def test_deposit_pace_and_deposits_since_ignore_income_and_exchanges(db_session, stub_market):
    _mixed(db_session)
    buckets, first = goal._monthly_net_flows(db_session, "USD")
    assert buckets == {"2026-01": pytest.approx(900)}
    assert first == date(2026, 1, 8)
    assert goal._deposits_since(db_session, "USD", date(2026, 1, 1)) == pytest.approx(900)


def test_history_net_deposited_line_ignores_income_and_exchanges(stub_market):
    idx = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"])
    stub_market["closes"] = pd.DataFrame(
        {"AAPL": [100.0, 101.0, 102.0], "SPY": [500.0, 505.0, 510.0],
         "EURUSD=X": [1.1, 1.1, 1.1]}, index=idx)
    stub_market["info"]["AAPL"] = {"currency": "USD"}
    txs = [Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 5), quantity=1,
                       price=100.0, fees=0.0)]
    flows = [
        CashFlow(date=date(2026, 1, 5), amount=1000, currency="USD", notes="", kind="deposit"),
        CashFlow(date=date(2026, 1, 6), amount=5, currency="USD", notes="", kind="interest"),
        CashFlow(date=date(2026, 1, 6), amount=4, currency="USD", notes="", kind="reward"),
        CashFlow(date=date(2026, 1, 7), amount=-300, currency="USD", notes="", kind="exchange",
                 pair_id=1),
        CashFlow(date=date(2026, 1, 7), amount=270, currency="EUR", notes="", kind="exchange",
                 pair_id=1),
    ]
    pts = build_history(txs, benchmark="SPY", base_currency="USD", cash_flows=flows)
    assert [p.net_deposited for p in pts] == [1000.0, 1000.0, 1000.0]


def test_cash_balances_keep_counting_every_kind(db_session, stub_market):
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.1, "prev_close": 1.1}
    _mixed(db_session)
    report = cash.build_cash_positions(db_session, "USD")
    by = {p.currency: p.balance for p in report.positions}
    assert by["USD"] == pytest.approx(1000 - 100 + 7 + 3 - 500)
    assert by["EUR"] == pytest.approx(460)


def test_digest_cash_lines_count_deposits_and_withdrawals_only(db_session, stub_market):
    from tests.test_advisor import seed_portfolio

    seed_portfolio(db_session, stub_market)
    day = date.today()
    db_session.add_all([
        CashFlow(date=day, amount=500, currency="USD", notes="", kind="deposit"),
        CashFlow(date=day, amount=9, currency="USD", notes="", kind="interest"),
        CashFlow(date=day, amount=-80, currency="USD", notes="", kind="exchange", pair_id=1),
        CashFlow(date=day, amount=70, currency="EUR", notes="", kind="exchange", pair_id=1),
    ])
    db_session.commit()
    digest = advisor.build_digest(db_session, "journal")
    assert "Net external cash this period: 500.00 USD across 1 flow(s)" in digest
    assert "Interest and rewards this period: 9.00 USD" in digest


def test_goal_pnl_now_counts_interest_as_income(db_session, stub_market):
    db_session.add_all([
        CashFlow(date=date(2026, 1, 8), amount=1000, currency="USD", notes="", kind="deposit"),
        CashFlow(date=date(2026, 1, 9), amount=50, currency="USD", notes="", kind="interest"),
    ])
    db_session.commit()
    payload = goal.build_goal(db_session, "USD")
    # Cash is 1050 (every kind), money put in is 1000: the 50 is a gain.
    assert payload["total_wealth"] == pytest.approx(1050)
    assert payload["invested_pnl"] == pytest.approx(50)
    assert payload["cash_flows"]["net"] == pytest.approx(1000)


# ---------- E8: exchanges ----------

def exchange(day="2026-02-03", **over):
    body = {"date": day, "from_currency": "EUR", "from_amount": 500,
            "to_currency": "USD", "to_amount": 540, "notes": ""}
    body.update(over)
    return client.post("/api/cashflows/exchange", json=body)


def test_exchange_makes_two_rows_sharing_a_pair_id():
    r = exchange()
    assert r.status_code == 201
    rows = r.json()
    assert len(rows) == 2
    assert rows[0]["pair_id"] == rows[1]["pair_id"]
    assert rows[0]["pair_id"] is not None
    got = {(x["currency"], x["amount"], x["kind"]) for x in rows}
    assert got == {("EUR", -500.0, "exchange"), ("USD", 540.0, "exchange")}
    assert {x["date"] for x in rows} == {"2026-02-03"}


def test_exchange_refuses_the_same_currency_zero_and_future_dates():
    assert exchange(to_currency="EUR").status_code == 422
    assert exchange(from_amount=0).status_code == 422
    assert exchange(from_amount=-5).status_code == 422
    assert exchange(to_amount=0).status_code == 422
    future = (date.today() + timedelta(days=2)).isoformat()
    assert exchange(day=future).status_code == 422
    assert kinds_in_db() == []


def test_two_exchanges_get_different_pair_ids():
    a = exchange().json()[0]["pair_id"]
    b = exchange(day="2026-02-04").json()[0]["pair_id"]
    assert a != b


def test_deleting_one_side_deletes_both():
    rows = exchange().json()
    keep = post_flow(amount=10).json()["id"]
    assert client.delete(f"/api/cashflows/{rows[0]['id']}").status_code == 204
    left = [f["id"] for f in client.get("/api/cashflows").json()]
    assert left == [keep]


def test_editing_one_side_edits_both():
    rows = exchange().json()
    eur = next(r for r in rows if r["currency"] == "EUR")
    usd = next(r for r in rows if r["currency"] == "USD")
    r = client.put(f"/api/cashflows/{eur['id']}", json={
        "date": "2026-02-05", "amount": -400, "currency": "EUR", "notes": "fx desk",
        "partner_amount": 432,
    })
    assert r.status_code == 200
    listed = {f["id"]: f for f in client.get("/api/cashflows").json()}
    assert listed[eur["id"]]["amount"] == -400 and listed[usd["id"]]["amount"] == 432
    assert listed[eur["id"]]["date"] == listed[usd["id"]]["date"] == "2026-02-05"
    assert listed[usd["id"]]["notes"] == "fx desk"
    assert listed[usd["id"]]["kind"] == "exchange"
    # A sign flip or a same-currency edit would break the pair.
    bad = client.put(f"/api/cashflows/{eur['id']}", json={
        "date": "2026-02-05", "amount": 400, "currency": "EUR", "notes": ""})
    assert bad.status_code == 422
    bad = client.put(f"/api/cashflows/{eur['id']}", json={
        "date": "2026-02-05", "amount": -400, "currency": "USD", "notes": ""})
    assert bad.status_code == 422


def test_old_withdrawal_plus_deposit_in_two_currencies_is_offered_as_an_exchange():
    w = post_flow("2026-03-01", -500, "EUR").json()
    d = post_flow("2026-03-01", 540, "USD").json()
    post_flow("2026-03-02", 100, "USD")                  # another day: not offered
    post_flow("2026-03-03", -10, "EUR")
    post_flow("2026-03-03", 10, "EUR")                   # same currency: not offered
    cands = client.get("/api/cashflows/pair-candidates").json()
    assert len(cands) == 1
    assert cands[0]["withdrawal_id"] == w["id"] and cands[0]["deposit_id"] == d["id"]
    r = client.post("/api/cashflows/pair", json={"first_id": w["id"], "second_id": d["id"]})
    assert r.status_code == 200
    kinds = kinds_in_db()
    assert [k[0] for k in kinds[:2]] == ["exchange", "exchange"]
    assert kinds[0][3] == kinds[1][3] and kinds[0][3] is not None
    assert client.get("/api/cashflows/pair-candidates").json() == []


def test_pairing_refuses_what_is_not_an_exchange():
    a = post_flow("2026-03-01", -500, "EUR").json()
    b = post_flow("2026-03-02", 540, "USD").json()      # other day
    c = post_flow("2026-03-01", 540, "EUR").json()      # same currency
    i = post_flow("2026-03-01", 5, "USD", kind="interest").json()
    for first, second in [(a, b), (a, c), (a, i), (a, a)]:
        r = client.post("/api/cashflows/pair",
                        json={"first_id": first["id"], "second_id": second["id"]})
        assert r.status_code == 422, (first, second)
    assert client.post("/api/cashflows/pair",
                       json={"first_id": a["id"], "second_id": 999}).status_code == 404


# ---------- F2: edit a flow ----------

def test_put_changes_a_flow_and_keeps_its_kind_in_step_with_the_sign():
    fid = post_flow(amount=100, notes="old").json()["id"]
    r = client.put(f"/api/cashflows/{fid}", json={
        "date": "2026-01-06", "amount": -60, "currency": "eur", "notes": "new"})
    assert r.status_code == 200
    body = r.json()
    assert (body["date"], body["amount"], body["currency"], body["notes"]) == (
        "2026-01-06", -60, "EUR", "new")
    assert body["kind"] == "withdrawal"
    r = client.put(f"/api/cashflows/{fid}", json={
        "date": "2026-01-06", "amount": 2, "currency": "EUR", "notes": "", "kind": "interest"})
    assert r.json()["kind"] == "interest"


def test_put_keeps_a_negative_interest_row_negative_and_interest():
    fid = post_flow(amount=-0.2, kind="interest", notes="charged").json()["id"]
    r = client.put(f"/api/cashflows/{fid}", json={
        "date": "2026-01-05", "amount": -0.2, "currency": "USD", "notes": "fee"})
    assert r.status_code == 200
    assert r.json()["amount"] == -0.2 and r.json()["kind"] == "interest"


def test_put_refuses_bad_input_and_unknown_ids():
    fid = post_flow().json()["id"]
    ok = {"date": "2026-01-06", "amount": 5, "currency": "USD", "notes": ""}
    assert client.put("/api/cashflows/999", json=ok).status_code == 404
    assert client.put(f"/api/cashflows/{fid}", json={**ok, "amount": 0}).status_code == 422
    assert client.put(f"/api/cashflows/{fid}", json={**ok, "currency": "US"}).status_code == 422
    future = (date.today() + timedelta(days=2)).isoformat()
    assert client.put(f"/api/cashflows/{fid}", json={**ok, "date": future}).status_code == 422
    assert client.put(f"/api/cashflows/{fid}",
                      json={**ok, "date": "1969-12-31"}).status_code == 422
    assert client.put(f"/api/cashflows/{fid}", json={**ok, "kind": "exchange"}).status_code == 422


# ---------- A2: the export carries the cash rows ----------

def _ledgers():
    with SessionLocal() as db:
        txs = sorted(
            (t.date, t.ticker, t.type.value, round(t.quantity, 6), round(t.price, 4),
             round(t.fees, 6), t.notes) for t in db.scalars(select(Transaction)).all())
        flows = db.scalars(select(CashFlow).order_by(CashFlow.id)).all()
        by_pair: dict = {}
        for f in flows:
            if f.pair_id is not None:
                by_pair.setdefault(f.pair_id, []).append((f.currency, f.amount))
        pairs = sorted(sorted(v) for v in by_pair.values())
        rows = sorted((f.date, f.amount, f.currency, f.kind, f.notes, f.pair_id is not None)
                      for f in flows)
        return txs, rows, pairs


def _seed_everything():
    client.post("/api/portfolio/transactions", json={
        "ticker": "AAPL", "type": "BUY", "date": "2026-01-05", "quantity": 3.5,
        "price": 101.25, "fees": 0.5, "notes": "first, with a comma"})
    client.post("/api/portfolio/transactions", json={
        "ticker": "AAPL", "type": "DIVIDEND", "date": "2026-02-05", "quantity": 0,
        "price": 4.2, "fees": 0, "notes": ""})
    post_flow("2026-01-02", 1000, "EUR", "Deposit")
    post_flow("2026-01-04", -50, "EUR", "Withdrawal, partial")
    post_flow("2026-01-06", 0.4, "EUR", "Interest", kind="interest")
    post_flow("2026-01-07", 3, "USD", "Promotion reward", kind="reward")
    exchange("2026-01-08")
    exchange("2026-01-08", from_amount=100, to_amount=108)   # a second one, same day


def test_export_has_a_currency_column_and_the_cash_rows():
    _seed_everything()
    lines = client.get("/api/portfolio/export.csv").text.strip().splitlines()
    assert lines[0] == "date,ticker,type,quantity,price,fees,notes,currency,pair"
    body = "\n".join(lines)
    for t in ("DEPOSIT", "WITHDRAWAL", "INTEREST", "REWARD", "EXCHANGE"):
        assert f",{t}," in body, t


def test_export_then_import_into_an_empty_database_gives_identical_ledgers(tmp_path):
    _seed_everything()
    before = _ledgers()
    exported = client.get("/api/portfolio/export.csv").text

    # A second, empty database behind the same app.
    from app.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'other.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    real = SessionLocal.kw.get("bind")
    SessionLocal.configure(bind=engine)
    try:
        assert _ledgers() == ([], [], [])
        r = client.post("/api/portfolio/import", json={"content": exported, "mapping": {}})
        assert r.status_code == 200, r.text
        assert r.json()["imported_cash_flows"] == 8
        assert _ledgers() == before
        assert len(before[2]) == 2           # both exchange pairs came back as pairs
    finally:
        SessionLocal.configure(bind=real)
        engine.dispose()


def test_export_then_import_into_the_same_database_skips_every_row():
    _seed_everything()
    before = _ledgers()
    exported = client.get("/api/portfolio/export.csv").text
    body = client.post("/api/portfolio/import", json={"content": exported, "mapping": {}}).json()
    assert body["imported"] == 0 and body["imported_cash_flows"] == 0
    assert body["skipped_duplicates"] == 2 and body["skipped_duplicate_flows"] == 8
    assert _ledgers() == before


def test_the_old_generic_csv_without_the_new_columns_still_imports():
    csv_text = "date,ticker,type,quantity,price,fees,notes\n2026-01-05,AAPL,BUY,2,100,0,x\n"
    assert client.post("/api/portfolio/import", json={"content": csv_text, "mapping": {}}
                       ).json()["imported"] == 1


def test_a_bad_cash_row_or_a_lone_exchange_side_is_skipped_with_a_warning():
    csv_text = (
        "date,ticker,type,quantity,price,fees,notes,currency,pair\n"
        "2026-01-05,,DEPOSIT,,100,,,US,\n"
        "2026-01-05,,EXCHANGE,,-100,,,EUR,7\n"
        "2026-01-05,,DEPOSIT,,100,,,USD,\n"
    )
    res = importer.parse_statement(csv_text)
    assert len(res.cash_flows) == 1
    assert len(res.warnings) == 2


# ---------- A8: the base currency change ----------

def _set(key, value):
    with SessionLocal() as db:
        db.add(Setting(key=key, value=value))
        db.commit()


def test_base_currency_impact_names_what_is_not_converted():
    r = client.get("/api/settings/base-currency-impact").json()
    assert r["items"] == []
    _set("goal_target_amount", "250000")
    _set("conduct_min_trade_amount", "50")
    client.put("/api/goal", json={"schedule": [{"from": "2026-01-01", "monthly": 800}]})
    r = client.get("/api/settings/base-currency-impact").json()
    assert r["base_currency"] == "USD"
    by = {i["key"]: i for i in r["items"]}
    assert by["goal_target"]["value"] == 250000
    assert by["monthly_plan"]["value"] == 800
    assert by["conduct_minimum"]["value"] == 50
    assert all(i["label"] for i in r["items"])


def test_goal_remembers_the_currency_it_was_set_in():
    assert client.get("/api/goal").json()["currency"] == {"goal": None, "mismatch": False}
    client.put("/api/goal", json={"target_amount": 250000})
    assert client.get("/api/goal").json()["currency"] == {"goal": "USD", "mismatch": False}
    client.put("/api/settings", json={"base_currency": "EUR"})
    cur = client.get("/api/goal").json()["currency"]
    assert cur == {"goal": "USD", "mismatch": True}
    # Saving the goal again in the new base re-anchors it.
    client.put("/api/goal", json={"target_amount": 230000})
    assert client.get("/api/goal").json()["currency"] == {"goal": "EUR", "mismatch": False}


def test_an_existing_goal_without_a_remembered_currency_takes_the_base_in_force():
    _set("goal_target_amount", "250000")      # set before the upgrade: nothing remembered
    # The base is changed before anyone read the goal: the old base is still kept.
    client.put("/api/settings", json={"base_currency": "EUR"})
    assert client.get("/api/goal").json()["currency"] == {"goal": "USD", "mismatch": True}


def test_no_goal_means_no_remembered_currency_and_no_banner():
    client.put("/api/settings", json={"base_currency": "EUR"})
    assert client.get("/api/goal").json()["currency"] == {"goal": None, "mismatch": False}
