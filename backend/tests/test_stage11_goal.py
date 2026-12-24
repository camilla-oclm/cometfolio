"""Stage 11 (goal): assets and debts outside the broker (E4) and the inflation
setting (E5). Generic names and tickers only."""
import json
import math
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import (
    CashFlow,
    GoalEtaLog,
    OtherAsset,
    OtherAssetValue,
    Setting,
    Transaction,
    TxType,
)
from app.services import advisor, goal, other_assets

client = TestClient(app)
TODAY = date.today()


@pytest.fixture
def db_session():
    """The app's own (isolated) database, so the API and the services see the
    same rows."""
    with SessionLocal() as session:
        yield session


def set_goal(db, target=None, monthly=None, ret=None, **more):
    rows = {
        "goal_target_amount": target,
        "goal_monthly_contribution": monthly,
        "goal_expected_return_pct": ret,
        **more,
    }
    for k, v in rows.items():
        if v is not None:
            db.add(Setting(key=k, value=str(v)))
    db.commit()


def month_start(offset: int) -> date:
    idx = TODAY.year * 12 + (TODAY.month - 1) - offset
    return date(idx // 12, idx % 12 + 1, 1)


def add_asset(db, name="Savings account", kind="savings", ccy="USD", values=((None, 1000.0),)):
    a = OtherAsset(name=name, kind=kind, currency=ccy)
    db.add(a)
    db.flush()
    for d, v in values:
        db.add(OtherAssetValue(asset_id=a.id, date=d or TODAY, value=v))
    db.commit()
    return a


def book(db, stub_market):
    """A small broker book: AAA bought, deposits, quotes and a close series."""
    stub_market["quotes"]["AAA"] = {"price": 120.0, "prev_close": 119.0}
    idx = pd.date_range(TODAY - timedelta(days=120), periods=90, freq="B")
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0 + i * 0.2 for i in range(len(idx))],
         "SPY": [400.0 + i for i in range(len(idx))]}, index=idx)
    db.add(Transaction(ticker="AAA", type=TxType.BUY, date=month_start(4), quantity=10, price=100.0))
    for off, amount in [(4, 2000), (3, 500), (2, 500), (1, 300)]:
        db.add(CashFlow(date=month_start(off), amount=amount, currency="USD", notes=""))
    db.commit()


# ---------- E4: the model and the sign ----------

def test_a_debt_counts_negative_and_a_saving_positive(db_session, stub_market):
    add_asset(db_session, "Savings account", "savings", values=[(None, 1000.0)])
    add_asset(db_session, "Flat", "property", values=[(None, 200_000.0)])
    add_asset(db_session, "Pension", "pension", values=[(None, 5000.0)])
    add_asset(db_session, "Car loan", "debt", values=[(None, 3000.0)])
    out = goal.build_goal(db_session, "USD")["outside"]
    assert out["total"] == pytest.approx(1000 + 200_000 + 5000 - 3000)
    by_name = {a["name"]: a for a in out["assets"]}
    assert by_name["Car loan"]["base_value"] == pytest.approx(-3000.0)  # owed, stored positive
    assert by_name["Car loan"]["latest"]["value"] == 3000.0
    assert by_name["Savings account"]["base_value"] == pytest.approx(1000.0)


def test_the_latest_value_on_or_before_the_day_counts(db_session, stub_market):
    add_asset(db_session, values=[
        (TODAY - timedelta(days=90), 1000.0),
        (TODAY - timedelta(days=30), 1500.0),
    ])
    assert goal.build_goal(db_session, "USD")["outside"]["total"] == 1500.0
    values = other_assets._values_by_asset(db_session)
    only = next(iter(values.values()))
    assert other_assets.value_on(only, TODAY - timedelta(days=60)).value == 1000.0
    assert other_assets.value_on(only, TODAY - timedelta(days=91)) is None


def test_total_wealth_is_broker_plus_outside(db_session, stub_market):
    book(db_session, stub_market)
    set_goal(db_session, target=50_000, ret=5)
    before = goal.build_goal(db_session, "USD")
    add_asset(db_session, "Savings account", values=[(None, 4000.0)])
    add_asset(db_session, "Loan", "debt", values=[(None, 1500.0)])
    after = goal.build_goal(db_session, "USD")
    assert after["broker_wealth"] == before["total_wealth"]
    assert after["total_wealth"] == pytest.approx(before["total_wealth"] + 2500.0)
    assert after["current_value"] == before["current_value"]
    assert after["cash_total"] == before["cash_total"]
    # An outside asset is not a gain: the P&L against deposits stays the broker's.
    assert after["invested_pnl"] == before["invested_pnl"]
    assert after["progress_pct"] > before["progress_pct"]


# ---------- E4 / decision 5: broker-only readers do not move ----------

def test_dashboard_summary_and_digest_do_not_see_outside_assets(db_session, stub_market):
    book(db_session, stub_market)
    set_goal(db_session, target=50_000, monthly=300, ret=5)
    summary_before = client.get("/api/portfolio/summary").text
    digest_before = advisor.build_digest(db_session)
    assert "total wealth (holdings + cash)" in digest_before
    risk_before = client.get("/api/risk").text

    add_asset(db_session, "Savings account", values=[(None, 4000.0)])
    add_asset(db_session, "Flat", "property", ccy="USD", values=[(None, 150_000.0)])
    add_asset(db_session, "Loan", "debt", values=[(None, 9000.0)])

    assert client.get("/api/portfolio/summary").text == summary_before
    assert advisor.build_digest(db_session) == digest_before
    assert client.get("/api/risk").text == risk_before
    # ...while the Goal page does count them.
    page = client.get("/api/goal").json()
    assert page["total_wealth"] == pytest.approx(page["broker_wealth"] + 4000 + 150_000 - 9000)


def test_the_digest_reads_the_goal_broker_only(db_session, stub_market):
    book(db_session, stub_market)
    set_goal(db_session, target=50_000, monthly=300, ret=5)
    add_asset(db_session, values=[(None, 10_000.0)])
    only = goal.build_goal(db_session, "USD", include_outside=False)
    full = goal.build_goal(db_session, "USD")
    assert only["total_wealth"] == full["broker_wealth"]
    assert only["outside"]["total"] == 0.0
    assert f"{full['total_wealth']:,.2f}" not in advisor.build_digest(db_session)


# ---------- E4: currency ----------

def test_a_foreign_asset_converts_at_todays_rate(db_session, stub_market):
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.25, "prev_close": 1.25}
    add_asset(db_session, "Pension", "pension", ccy="EUR", values=[(None, 1000.0)])
    out = goal.build_goal(db_session, "USD")["outside"]
    assert out["total"] == pytest.approx(1250.0)
    assert out["unconverted"] == []


def test_a_currency_with_no_rate_is_left_out_and_named(db_session, stub_market):
    add_asset(db_session, "Savings account", values=[(None, 1000.0)])
    add_asset(db_session, "Offshore", ccy="XYZ", values=[(None, 777.0)])
    page = goal.build_goal(db_session, "USD")
    assert page["outside"]["total"] == 1000.0          # never counted at 1:1
    assert page["outside"]["unconverted"] == ["Offshore"]
    assert page["total_wealth"] == 1000.0
    line = next(a for a in page["outside"]["assets"] if a["name"] == "Offshore")
    assert line["base_value"] is None


# ---------- E4: the track chart steps on each value ----------

def _actual_on(track, day):
    """The actual line's last point on or before `day`."""
    stamp = day.isoformat()
    pts = [p for p in track["points"] if p["date"][:10] <= stamp and p["actual"] is not None]
    return pts[-1]["actual"]


def _plan_book(db, stub_market):
    book(db, stub_market)
    set_goal(db, target=50_000, monthly=300, ret=5)
    goal.build_goal(db, "USD", record=True)  # anchors the plan


def test_the_track_steps_up_on_each_new_value(db_session, stub_market):
    _plan_book(db_session, stub_market)
    base = goal.plan_vs_actual(db_session, "USD", "SPY")
    d1, d2 = TODAY - timedelta(days=50), TODAY - timedelta(days=20)
    asset = add_asset(db_session, values=[(d1, 1000.0)])
    stepped = goal.plan_vs_actual(db_session, "USD", "SPY")
    before = d1 - timedelta(days=3)
    after = d1 + timedelta(days=3)
    assert _actual_on(stepped, before) == _actual_on(base, before)      # nothing before the first value
    assert _actual_on(stepped, after) == pytest.approx(_actual_on(base, after) + 1000.0)
    # A second value replaces the first from its day on.
    db_session.add(OtherAssetValue(asset_id=asset.id, date=d2, value=1800.0))
    db_session.commit()
    stepped = goal.plan_vs_actual(db_session, "USD", "SPY")
    mid, late = d2 - timedelta(days=3), d2 + timedelta(days=3)
    assert _actual_on(stepped, mid) == pytest.approx(_actual_on(base, mid) + 1000.0)
    assert _actual_on(stepped, late) == pytest.approx(_actual_on(base, late) + 1800.0)
    # The live point at the end carries the latest value.
    live = [p for p in stepped["points"] if p["actual"] is not None and not p["date"].endswith("T23:59")][-1]
    assert live["actual"] == pytest.approx(goal.build_goal(db_session, "USD")["total_wealth"], abs=0.01)


def test_a_value_added_for_an_earlier_date_changes_the_past_steps(db_session, stub_market):
    _plan_book(db_session, stub_market)
    base = goal.plan_vs_actual(db_session, "USD", "SPY")
    asset = add_asset(db_session, values=[(TODAY - timedelta(days=20), 1000.0)])
    day = TODAY - timedelta(days=45)
    assert _actual_on(goal.plan_vs_actual(db_session, "USD", "SPY"), day) == _actual_on(base, day)
    db_session.add(OtherAssetValue(asset_id=asset.id, date=TODAY - timedelta(days=60), value=400.0))
    db_session.commit()
    assert _actual_on(goal.plan_vs_actual(db_session, "USD", "SPY"), day) == pytest.approx(
        _actual_on(base, day) + 400.0)


def test_a_past_day_uses_that_days_rate_like_the_cash_does(db_session, stub_market):
    _plan_book(db_session, stub_market)
    idx = stub_market["closes"].index
    stub_market["closes"]["EURUSD=X"] = [1.10] * len(idx)   # the rate on past days
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.30, "prev_close": 1.30}  # today's
    base = goal.plan_vs_actual(db_session, "USD", "SPY")
    add_asset(db_session, "Pension", "pension", ccy="EUR",
              values=[(TODAY - timedelta(days=50), 1000.0)])
    stepped = goal.plan_vs_actual(db_session, "USD", "SPY")
    day = TODAY - timedelta(days=30)
    assert _actual_on(stepped, day) == pytest.approx(_actual_on(base, day) + 1100.0)
    live = [p for p in stepped["points"] if p["actual"] is not None and not p["date"].endswith("T23:59")][-1]
    assert live["actual"] == pytest.approx(
        goal.build_goal(db_session, "USD")["total_wealth"], abs=0.01)  # today at 1.30
    assert goal.build_goal(db_session, "USD")["outside"]["total"] == pytest.approx(1300.0)


# ---------- E4: not a deposit, not a return ----------

def test_an_outside_asset_is_not_a_deposit_for_the_pace_or_the_plan(db_session, stub_market):
    book(db_session, stub_market)
    set_goal(db_session, target=50_000, monthly=400, ret=5)
    before = goal.build_goal(db_session, "USD", record=True)
    add_asset(db_session, "Savings account", values=[(TODAY - timedelta(days=10), 8000.0)])
    add_asset(db_session, "Loan", "debt", values=[(TODAY - timedelta(days=5), 2000.0)])
    after = goal.build_goal(db_session, "USD", record=True)

    assert after["cash_flows"] == before["cash_flows"]
    assert after["pace"] == before["pace"]
    assert after["assumed_monthly_contribution"] == before["assumed_monthly_contribution"]
    # Deposits, the window and the pace are the same; only the dates move, as
    # they should, because there is more wealth to start from.
    moves = {"eta_planned", "eta_actual", "slip_months"}
    pt0, pt1 = before["plan_tracking"], after["plan_tracking"]
    assert {k: v for k, v in pt1.items() if k not in moves} == {
        k: v for k, v in pt0.items() if k not in moves}
    assert pt1["eta_planned"]["months"] < pt0["eta_planned"]["months"]
    assert after["plan"]["wealth"] == before["plan"]["wealth"]  # same anchor: no re-anchor
    assert after["plan"]["id"] == before["plan"]["id"]
    t0, t1 = before["track"], after["track"]
    assert t1["deposits_since"] == t0["deposits_since"]
    assert t1["deposit_gap"] == t0["deposit_gap"]
    assert t1["planned_now"] == t0["planned_now"]
    # The wealth moved by exactly the outside net; none of it is called a return.
    assert t1["gap"] == pytest.approx(t0["gap"] + 6000.0, abs=0.01)
    assert t1["outside_change"] == pytest.approx(6000.0)
    assert t1["return_gap"] == t0["return_gap"]


def test_the_required_contribution_moves_only_with_the_wealth(db_session, stub_market):
    target_month = f"{TODAY.year + 2}-{TODAY.month:02d}"
    set_goal(db_session, target=100_000, ret=0, goal_target_date=target_month)
    db_session.add(CashFlow(date=month_start(1), amount=10_000, currency="USD", notes=""))
    db_session.commit()
    n = goal.months_until(TODAY, target_month)
    assert goal.build_goal(db_session, "USD")["required"]["monthly"] == pytest.approx(
        (100_000 - 10_000) / n, abs=0.01)
    add_asset(db_session, values=[(None, 30_000.0)])
    assert goal.build_goal(db_session, "USD")["required"]["monthly"] == pytest.approx(
        (100_000 - 40_000) / n, abs=0.01)


def test_the_monthly_log_now_includes_outside_assets(db_session, stub_market):
    book(db_session, stub_market)
    set_goal(db_session, target=50_000, monthly=300, ret=5)
    broker = goal.build_goal(db_session, "USD")["total_wealth"]
    add_asset(db_session, values=[(None, 7000.0)])
    assert goal.log_eta(db_session, "USD") is True
    row = db_session.get(GoalEtaLog, f"{TODAY.year:04d}-{TODAY.month:02d}")
    assert row.wealth == pytest.approx(broker + 7000.0, abs=0.01)


# ---------- E4: the API ----------

def test_assets_api_add_edit_value_delete(db_session, stub_market):
    r = client.post("/api/goal/assets", json={
        "name": "Savings account", "kind": "savings", "currency": "usd", "value": 2500})
    assert r.status_code == 200, r.text
    listing = r.json()
    assert listing["total"] == 2500.0 and listing["count"] == 1
    assert "debt" in listing["kinds"]
    asset = listing["assets"][0]
    assert asset["currency"] == "USD" and asset["latest"]["date"] == TODAY.isoformat()

    # A new value on another day; the latest one counts.
    older = (TODAY - timedelta(days=40)).isoformat()
    r = client.post(f"/api/goal/assets/{asset['id']}/values", json={"value": 2000, "date": older})
    assert r.json()["total"] == 2500.0
    assert len(r.json()["assets"][0]["values"]) == 2
    # One value per date: the same day replaces.
    r = client.post(f"/api/goal/assets/{asset['id']}/values", json={"value": 2600})
    assert r.json()["total"] == 2600.0 and len(r.json()["assets"][0]["values"]) == 2

    r = client.put(f"/api/goal/assets/{asset['id']}", json={"name": "Rainy day", "kind": "debt"})
    assert r.json()["assets"][0]["name"] == "Rainy day"
    assert r.json()["total"] == -2600.0

    r = client.delete(f"/api/goal/assets/{asset['id']}/values/{older}")
    assert len(r.json()["assets"][0]["values"]) == 1
    # The only value cannot go: delete the asset instead.
    assert client.delete(f"/api/goal/assets/{asset['id']}/values/{TODAY.isoformat()}").status_code == 409
    r = client.delete(f"/api/goal/assets/{asset['id']}")
    assert r.json()["count"] == 0
    with SessionLocal() as db:
        assert db.query(OtherAssetValue).count() == 0
    assert client.delete(f"/api/goal/assets/{asset['id']}").status_code == 404


@pytest.mark.parametrize("body", [
    {"name": " ", "kind": "savings", "currency": "USD", "value": 1},
    {"name": "X", "kind": "crypto", "currency": "USD", "value": 1},
    {"name": "X", "kind": "savings", "currency": "US", "value": 1},
    {"name": "X", "kind": "savings", "currency": "USD", "value": -5},
    {"name": "X", "kind": "savings", "currency": "USD", "value": 1,
     "date": (TODAY + timedelta(days=2)).isoformat()},
])
def test_assets_api_refuses_bad_input(db_session, body):
    assert client.post("/api/goal/assets", json=body).status_code == 422


def test_the_goal_endpoint_carries_the_assets_and_the_track_steps(db_session, stub_market):
    _plan_book(db_session, stub_market)
    client.post("/api/goal/assets", json={
        "name": "Flat", "kind": "property", "currency": "USD", "value": 5000,
        "date": (TODAY - timedelta(days=30)).isoformat()})
    page = client.get("/api/goal").json()
    assert page["outside"]["total"] == 5000.0
    track = client.get("/api/goal/track").json()
    assert _actual_on(track, TODAY - timedelta(days=10)) > 5000.0


# ---------- E4: the migration's models ----------

def test_one_value_per_asset_per_date(db_session):
    from sqlalchemy.exc import IntegrityError
    a = add_asset(db_session)
    db_session.add(OtherAssetValue(asset_id=a.id, date=TODAY, value=5.0))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# ---------- E5: inflation ----------

def level(pct, months):
    return (1 + pct / 100) ** (months / 12)


INFLATION_ONLY = {"inflation_pct", "inflation", "target", "deflator", "target_at_date"}


def strip(obj):
    """A payload without the keys inflation adds."""
    if isinstance(obj, dict):
        return {k: strip(v) for k, v in obj.items() if k not in INFLATION_ONLY}
    if isinstance(obj, list):
        return [strip(v) for v in obj]
    return obj


def test_with_no_rate_the_payloads_carry_nothing_of_inflation(db_session, stub_market):
    book(db_session, stub_market)
    set_goal(db_session, target=50_000, monthly=400, ret=6,
             goal_target_date=f"{TODAY.year + 3}-{TODAY.month:02d}")
    page = goal.build_goal(db_session, "USD", record=True)
    track = goal.plan_vs_actual(db_session, "USD", "SPY")
    assert "inflation" not in page and "inflation_pct" not in page["config"]
    assert "target_at_date" not in page["required"]
    assert all("target" not in r and "deflator" not in r for r in page["projections"])
    assert page == strip(page) and track == strip(track)


def test_a_set_zero_is_on_and_gives_the_numbers_of_off(db_session, stub_market):
    book(db_session, stub_market)
    sched = [{"from": month_start(4).isoformat(), "monthly": 400},
             {"from": (TODAY + timedelta(days=60)).isoformat(), "monthly": 700}]
    set_goal(db_session, target=50_000, ret=6, goal_schedule=json.dumps(sched))
    off = goal.build_goal(db_session, "USD", record=True)
    off_track = goal.plan_vs_actual(db_session, "USD", "SPY")
    db_session.add(Setting(key="goal_inflation_pct", value="0"))
    db_session.commit()
    on = goal.build_goal(db_session, "USD", record=True)
    on_track = goal.plan_vs_actual(db_session, "USD", "SPY")
    assert on["config"]["inflation_pct"] == 0.0 and on["inflation"]["rate_pct"] == 0.0
    assert on["inflation"]["target_at_eta"] == 50_000
    on_p, off_p = strip(on), strip(off)
    for point in on_track["points"]:
        point["date"] = point["date"][:10]  # a minute may roll over between the two builds
    for point in off_track["points"]:
        point["date"] = point["date"][:10]
    assert on_p == off_p
    assert strip(on_track)["plan"] == off_track["plan"]
    assert [p["actual"] for p in strip(on_track)["points"]] == [p["actual"] for p in off_track["points"]]


def test_inflation_pushes_the_eta_later_a_hand_checked_case(db_session, stub_market):
    # 0% return, 100 a month from nothing, target 1,000 in today's money.
    set_goal(db_session, target=1000, monthly=100, ret=0)
    assert goal.build_goal(db_session, "USD")["eta"]["expected"]["months"] == 10
    db_session.add(Setting(key="goal_inflation_pct", value="12"))
    db_session.commit()
    page = goal.build_goal(db_session, "USD")
    # Month n needs 1000 x 1.12^(n/12): month 11 needs 1109.48 against 1100,
    # month 12 needs 1120 against 1200. So the ETA is month 12, not 10.
    assert 1000 * level(12, 11) == pytest.approx(1109.48, abs=0.01)
    assert page["eta"]["expected"]["months"] == 12
    assert page["inflation"]["eta_months"] == 12
    assert page["inflation"]["years_to_eta"] == 1.0
    assert page["inflation"]["target_at_eta"] == pytest.approx(1120.0, abs=0.01)
    assert page["inflation"]["target_today"] == 1000
    # The page's other ETAs use the rising target as well.
    assert page["plan_tracking"] is None or page["plan_tracking"]["eta_planned"]["months"] == 12


def test_the_eta_is_the_first_month_the_rising_target_is_met_not_todays(db_session, stub_market):
    set_goal(db_session, target=1000, monthly=100, ret=0, goal_inflation_pct=12)
    page = goal.build_goal(db_session, "USD")
    rows = page["projections"]
    n = page["eta"]["expected"]["months"]
    assert rows[n - 1]["expected"] >= rows[n - 1]["target"]
    assert rows[n - 2]["expected"] < rows[n - 2]["target"]
    # Today's target was already passed at month 10: the fixed point is later.
    assert rows[9]["expected"] >= 1000 and rows[9]["expected"] < rows[9]["target"]


def test_required_contribution_is_solved_against_the_inflated_target(db_session, stub_market):
    target_month = f"{TODAY.year + 1}-{TODAY.month:02d}"
    set_goal(db_session, target=1000, ret=0, goal_target_date=target_month)
    n = goal.months_until(TODAY, target_month)
    assert n == 12
    off = goal.build_goal(db_session, "USD")["required"]
    assert off["monthly"] == pytest.approx(1000 / 12, abs=0.01) and "target_at_date" not in off
    db_session.add(Setting(key="goal_inflation_pct", value="12"))
    db_session.commit()
    on = goal.build_goal(db_session, "USD")["required"]
    # 1000 today is 1000 x 1.12 = 1120 in twelve months: 1120 / 12 = 93.33 a month.
    assert on["target_at_date"] == pytest.approx(1120.0, abs=0.01)
    assert on["monthly"] == pytest.approx(93.34, abs=0.01)  # rounded up to the cent
    # With the plan that amount, the path lands on the inflated target at that month.
    page = goal.build_goal(db_session, "USD")
    assert page["eta"]["expected"]["months"] == 12


def test_required_with_a_planned_increase_uses_the_inflated_target(db_session, stub_market):
    target_month = f"{TODAY.year + 1}-{TODAY.month:02d}"
    later = (TODAY + timedelta(days=400)).isoformat()   # after the date: no effect
    sched = [{"from": TODAY.isoformat(), "monthly": 50}, {"from": later, "monthly": 900}]
    set_goal(db_session, target=1200, ret=0, goal_target_date=target_month,
             goal_schedule=json.dumps(sched), goal_inflation_pct=0)
    flat = goal.build_goal(db_session, "USD")["required"]["monthly"]
    db_session.query(Setting).filter_by(key="goal_inflation_pct").update({"value": "10"})
    db_session.commit()
    page = goal.build_goal(db_session, "USD")
    assert page["required"]["target_at_date"] == pytest.approx(1320.0, abs=0.01)
    assert page["required"]["monthly"] > flat
    assert page["required"]["monthly"] == pytest.approx(1320 / 12, abs=0.2)


def test_a_rising_target_never_reached_says_so_and_stops(db_session, stub_market):
    # 10 a month against a target that grows 50% a year: never within 40 years.
    set_goal(db_session, target=1000, monthly=10, ret=0, goal_inflation_pct=50)
    page = goal.build_goal(db_session, "USD")
    assert page["eta"]["expected"]["months"] is None
    assert page["inflation"]["eta_months"] is None
    assert page["inflation"]["years_to_eta"] is None and page["inflation"]["target_at_eta"] is None
    assert page["inflation"]["horizon_months"] == goal.MAX_MONTHS
    assert len(page["projections"]) <= goal.MAX_MONTHS


def test_real_is_nominal_over_the_price_level(db_session, stub_market):
    set_goal(db_session, target=1000, monthly=100, ret=0, goal_inflation_pct=12)
    rows = goal.build_goal(db_session, "USD")["projections"]
    row = rows[11]  # month 12
    assert row["expected"] == pytest.approx(1200.0)
    assert row["expected"] * row["deflator"] == pytest.approx(1200 / 1.12, abs=0.01)
    assert row["target"] == pytest.approx(1120.0, abs=0.01)
    # In today's money the target is flat: target x deflator == 1000.
    assert row["target"] * row["deflator"] == pytest.approx(1000.0, abs=0.01)


def test_inflation_works_on_the_months_like_the_return_does(db_session, stub_market):
    # The yearly rate compounds as (1 + p)^(1/12) per month, so 12 months is
    # exactly one year and 24 months two years.
    assert goal.price_level(3.0, 12) == pytest.approx(1.03)
    assert goal.price_level(3.0, 24) == pytest.approx(1.03 ** 2)
    assert goal.price_level(3.0, 1) == pytest.approx((1 + ((1.03) ** (1 / 12) - 1)))
    assert goal.price_level(-5.0, 12) == pytest.approx(0.95)


def test_the_plan_eta_follows_the_rising_target(db_session, stub_market):
    set_goal(db_session, target=1000, ret=0,
             goal_schedule=json.dumps([{"from": TODAY.isoformat(), "monthly": 100}]))
    assert goal.build_goal(db_session, "USD", record=True)["plan"]["eta_months"] == 10
    db_session.add(Setting(key="goal_inflation_pct", value="12"))
    db_session.commit()
    page = goal.build_goal(db_session, "USD", record=True)
    assert page["plan"]["eta_months"] == 12
    assert goal.plan_vs_actual(db_session, "USD", "SPY")["plan"]["eta_months"] == 12


def test_negative_inflation_lets_the_target_fall(db_session, stub_market):
    set_goal(db_session, target=1000, monthly=100, ret=0, goal_inflation_pct=-5)
    page = goal.build_goal(db_session, "USD")
    assert page["eta"]["expected"]["months"] == 10   # 1000 x 0.95^(10/12) = 958 < 1000
    assert page["inflation"]["target_at_eta"] == pytest.approx(1000 * 0.95 ** (10 / 12), abs=0.01)


def test_the_inflation_setting_api(db_session, stub_market):
    set_goal(db_session, target=1000, monthly=100, ret=0)
    assert "inflation" not in client.get("/api/goal").json()
    r = client.put("/api/goal", json={"inflation_pct": 3})
    assert r.status_code == 200 and r.json()["config"]["inflation_pct"] == 3.0
    assert r.json()["config"]["target_amount"] == 1000   # the rest untouched
    assert client.put("/api/goal", json={"inflation_pct": 0}).json()["inflation"]["rate_pct"] == 0.0
    assert client.put("/api/goal", json={"inflation_pct": 51}).status_code == 422
    assert client.put("/api/goal", json={"inflation_pct": -5.5}).status_code == 422
    assert client.put("/api/goal", json={"inflation_pct": -5}).status_code == 200
    # null clears it: off again, the payload as before.
    r = client.put("/api/goal", json={"inflation_pct": None})
    assert "inflation" not in r.json() and "inflation_pct" not in r.json()["config"]
    # Omitted leaves it alone.
    client.put("/api/goal", json={"inflation_pct": 2})
    assert client.put("/api/goal", json={"expected_return_pct": 4}).json()["config"]["inflation_pct"] == 2.0


def test_inflation_alone_is_not_a_goal(db_session):
    client.put("/api/goal", json={"inflation_pct": 2})
    with SessionLocal() as db:
        assert goal.goal_is_set(db) is False


def test_the_rising_target_search_matches_a_brute_force(db_session):
    for ret, monthly, start, target, pct in [(6, 300, 2000, 20_000, 3), (0, 50, 0, 500, 8),
                                             (4, 400, 500, 9_000, 10),
                                             (4, 120, 500, 9_000, 25)]:
        i = (1 + ret / 100) ** (1 / 12) - 1
        v, series, brute = start, [], None
        for m in range(1, goal.MAX_MONTHS + 1):
            v = v * (1 + i) + monthly
            series.append(v)
            if brute is None and v >= target * (1 + pct / 100) ** (m / 12):
                brute = m
        assert goal._months_to_rising_target(series, target, pct, monthly) == brute
        # The plan path's fractional crossing lies in the same month.
        eta = goal.schedule_eta_rising(start, [(0.0, float(monthly))], float(ret), target, pct)
        if brute is None:
            assert eta is None  # the last case never gets there
        else:
            assert eta is not None and math.ceil(eta - 1e-9) == brute
