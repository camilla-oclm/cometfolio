"""The Goal findings of the 2026-12-22 code review: C1 (a target date out of
reach), C3 (the base currency switched under a plan), C4 (an outside asset
dated before the plan's start), C5 (trades with no deposits recorded) and G7
(plan vs actual by whole months). Generic tickers and made-up numbers."""
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import CashFlow, GoalEtaLog, GoalPlan, Setting, Transaction, TxType
from app.services import advisor, goal

client = TestClient(app)
TODAY = date.today()


@pytest.fixture
def db():
    """The app's own (isolated) database, shared with the API client."""
    with SessionLocal() as session:
        yield session


def month_start(offset: int) -> date:
    """The first of the month `offset` months ago (negative = ahead)."""
    idx = TODAY.year * 12 + (TODAY.month - 1) - offset
    return date(idx // 12, idx % 12 + 1, 1)


def ym(day: date) -> str:
    return day.strftime("%Y-%m")


def step(day: date, monthly: float) -> dict:
    return {"from": day.isoformat(), "monthly": monthly}


def flow(db, day: date, amount: float, ccy: str = "USD") -> None:
    db.add(CashFlow(date=day, amount=amount, currency=ccy, notes=""))
    db.commit()


def save(**body) -> dict:
    r = client.put("/api/goal", json={"expected_return_pct": 0, **body})
    assert r.status_code == 200, r.text
    return r.json()


def page() -> dict:
    r = client.get("/api/goal")
    assert r.status_code == 200, r.text
    return r.json()


def book(db, market, flows=((4, 2000), (3, 500))) -> None:
    """Ten AAA bought at 100 four months ago, priced 120 today; a close every
    weekday, climbing 0.2 a day; the deposits as (months ago, amount)."""
    market["quotes"]["AAA"] = {"price": 120.0, "prev_close": 119.0}
    idx = pd.date_range(TODAY - timedelta(days=130), TODAY - timedelta(days=1), freq="B")
    market["closes"] = pd.DataFrame(
        {"AAA": [100.0 + i * 0.2 for i in range(len(idx))],
         "SPY": [400.0 + i for i in range(len(idx))]}, index=idx)
    db.add(Transaction(ticker="AAA", type=TxType.BUY, date=month_start(4), quantity=10, price=100.0))
    for off, amount in flows:
        db.add(CashFlow(date=month_start(off), amount=amount, currency="USD", notes=""))
    db.commit()


def euro_rate(market, past=0.5, now=0.5) -> None:
    market["closes"]["USDEUR=X"] = [past] * len(market["closes"].index)
    market["quotes"]["USDEUR=X"] = {"price": now, "prev_close": now}


def switch_base(ccy: str) -> None:
    assert client.put("/api/settings", json={"base_currency": ccy}).status_code == 200


# ---------- C1: a target date the steps don't reach ----------

def test_a_date_out_of_reach_says_what_is_missing(db, stub_market):
    """The next step starts on the 1st of next month, so no month is left to
    add to: the answer is what is missing, never "0 a month needed"."""
    flow(db, month_start(3), 1_000)
    g = save(target_amount=100_000, target_date=ym(month_start(-24)),
             schedule=[step(month_start(3), 500), step(month_start(-1), 600)])
    req = g["required"]
    assert req["monthly"] is None
    # 1,000 today and 24 months at 600 = 15,400 of the 100,000.
    assert g["projections"][23]["expected"] == pytest.approx(15_400.0)
    assert req["shortfall"] == pytest.approx(84_600.0)
    assert (req["date"], req["months"]) == (ym(month_start(-24)), 24)
    # The date sets nothing, so the typed amount stays the plan and its panel stays.
    assert g["plan_source"] == "monthly"
    assert g["assumed_monthly_contribution"] == 500.0
    assert g["schedule"] == [step(month_start(3), 500), step(month_start(-1), 600)]
    assert g["plan_tracking"]["planned_monthly"] == 500.0
    assert g["plan"] is not None and g["track"] is not None


def test_the_readers_of_the_plan_see_the_typed_amount(db, stub_market):
    """The Advisor page's deposit strip and the report's digest."""
    book(db, stub_market)
    save(target_amount=100_000, target_date=ym(month_start(-24)),
         schedule=[step(month_start(3), 500), step(month_start(-1), 600)])
    assert client.get("/api/advisor/today").json()["next_cash"]["planned_monthly"] == 500.0
    assert "the plan deposits 500.00 USD a month" in advisor.build_digest(db)


def test_an_unset_amount_keeps_the_panel_when_the_date_is_out_of_reach(db, stub_market):
    """In date mode the form leaves the step in force blank, stored as 0."""
    flow(db, month_start(3), 1_000)
    g = save(target_amount=100_000, target_date=ym(month_start(-24)),
             schedule=[step(month_start(3), 0), step(month_start(-1), 600)])
    assert g["required"]["shortfall"] == pytest.approx(84_600.0)
    assert g["plan_tracking"] is not None
    assert g["plan_tracking"]["planned_monthly"] == 0.0


def test_a_planned_step_that_reaches_the_date_still_needs_nothing(db, stub_market):
    """The accepted reading: the steps get there by themselves, 0 is right."""
    flow(db, month_start(3), 1_000)
    g = save(target_amount=10_000, target_date=ym(month_start(-24)),
             schedule=[step(month_start(3), 500), step(month_start(-1), 600)])
    assert g["required"] == {"date": ym(month_start(-24)), "months": 24, "monthly": 0.0}
    assert g["plan_source"] == "target_date"
    assert g["assumed_monthly_contribution"] == 0.0 and g["plan_tracking"] is None


def test_a_month_left_to_add_to_is_still_solved(db, stub_market):
    flow(db, month_start(3), 1_000)
    g = save(target_amount=100_000, target_date=ym(month_start(-24)),
             schedule=[step(month_start(3), 500), step(month_start(-2), 600)])
    # One month at the asked amount, 23 at 600.
    assert g["required"]["monthly"] == pytest.approx(100_000 - 1_000 - 23 * 600)
    assert "shortfall" not in g["required"]


def test_the_missing_amount_is_counted_against_the_inflated_target(db, stub_market):
    flow(db, month_start(3), 1_000)
    g = save(target_amount=100_000, target_date=ym(month_start(-24)), inflation_pct=10,
             schedule=[step(month_start(3), 500), step(month_start(-1), 600)])
    assert g["required"]["target_at_date"] == pytest.approx(121_000.0)
    assert g["required"]["shortfall"] == pytest.approx(121_000.0 - 15_400.0)


# ---------- C3: the base currency switched under a plan ----------

def _usd_plan(db, market, past=0.5, now=0.5) -> dict:
    book(db, market)
    euro_rate(market, past, now)
    return save(target_amount=20_000, schedule=[step(month_start(3), 100)])


def test_a_base_switch_works_the_start_wealth_out_again_in_place(db, stub_market):
    usd = _usd_plan(db, stub_market)
    before = db.query(GoalPlan).one()
    row_id, set_at, eta = before.id, before.created_at, before.eta_months
    switch_base("EUR")
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(usd["plan"]["wealth"] * 0.5)
    # Every figure of the comparison is in the new base: half the market move.
    assert g["track"]["return_gap"] == pytest.approx(usd["track"]["return_gap"] * 0.5)
    assert g["track"]["actual"] == pytest.approx(g["total_wealth"])
    db.expire_all()
    row = db.query(GoalPlan).one()
    assert (row.id, row.created_at) == (row_id, set_at)  # the same plan, set when it was
    assert row.currency == "EUR"
    assert row.wealth == pytest.approx(usd["plan"]["wealth"] * 0.5)
    assert row.eta_months == g["plan"]["eta_months"] > eta  # half as much to start from


def test_saving_the_goal_in_the_new_base_works_it_out_too(db, stub_market):
    usd = _usd_plan(db, stub_market)
    switch_base("EUR")
    g = save(target_amount=20_000, schedule=[step(month_start(3), 100)])
    assert g["plan"]["wealth"] == pytest.approx(usd["plan"]["wealth"] * 0.5)
    assert g["currency"] == {"goal": "EUR", "mismatch": False}


def test_the_start_wealth_uses_the_start_days_rate(db, stub_market):
    usd = _usd_plan(db, stub_market, past=0.5, now=0.8)
    switch_base("EUR")
    assert page()["plan"]["wealth"] == pytest.approx(usd["plan"]["wealth"] * 0.5)


def test_a_read_that_does_not_record_neither_writes_nor_mixes_currencies(db, stub_market):
    usd = _usd_plan(db, stub_market)
    switch_base("EUR")
    # The digest's kind of read: no anchor in this currency yet, nothing written.
    g = goal.build_goal(db, "EUR")
    assert g["plan"] is None and g["track"] is None
    # The chart's own read runs beside the page's: right figures, no write.
    t = client.get("/api/goal/track").json()
    assert t["plan"]["wealth"] == pytest.approx(usd["plan"]["wealth"] * 0.5)
    drawn = [p for p in t["points"] if p["plan"] is not None]
    assert drawn[0]["plan"] == drawn[0]["actual"] == pytest.approx(usd["plan"]["wealth"] * 0.5)
    db.expire_all()
    row = db.query(GoalPlan).one()
    assert (row.currency, row.wealth) == ("USD", pytest.approx(usd["plan"]["wealth"]))


def test_without_a_rate_nothing_is_stored_and_the_next_read_tries_again(db, stub_market):
    """The value history keeps an unconvertible currency at 1:1: good enough
    for a chart, not for a figure that is stored once."""
    book(db, stub_market)
    usd = save(target_amount=20_000, schedule=[step(month_start(3), 100)])
    switch_base("EUR")  # no USDEUR rate anywhere
    g = page()
    assert g["plan"] is None and g["track"] is None
    assert client.get("/api/goal/track").json() == {"plan": None, "points": []}
    db.expire_all()
    assert db.query(GoalPlan).one().currency == "USD"
    euro_rate(stub_market)
    assert page()["plan"]["wealth"] == pytest.approx(usd["plan"]["wealth"] * 0.5)


def test_the_monthly_log_says_its_currency(db, stub_market):
    _usd_plan(db, stub_market)
    db.add(GoalEtaLog(month=ym(month_start(1)), logged_on=month_start(1), currency="USD",
                      wealth=2_000.0, target_amount=50_000.0))
    db.commit()
    switch_base("EUR")
    assert [r["currency"] for r in page()["eta_log"]] == ["USD", "USD"]


# ---------- C4: an outside asset dated on or before the plan's start ----------

def _asset(day: date, value=100_000.0, kind="property", ccy="USD") -> int:
    r = client.post("/api/goal/assets", json={
        "name": f"Asset {day}", "kind": kind, "currency": ccy, "value": value, "date": day.isoformat()})
    assert r.status_code == 200, r.text
    return r.json()["assets"][-1]["id"]


def _split(g: dict) -> tuple:
    """What the panel calls market, deposits and outside money."""
    t = g["track"]
    return t["return_gap"], t["deposit_gap"], t["outside_change"]


@pytest.fixture
def planned(db, stub_market):
    book(db, stub_market)
    return save(target_amount=500_000, schedule=[step(month_start(3), 100)])


def test_a_backdated_asset_joins_the_start_wealth(db, planned):
    plan = planned["plan"]
    asset = _asset(month_start(12))
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(plan["wealth"] + 100_000)
    assert g["plan"]["id"] == plan["id"]
    assert _split(g) == _split(planned)  # neither a gain nor a deposit
    # Its value corrected, then a debt, then gone: the start follows each time.
    client.post(f"/api/goal/assets/{asset}/values",
                json={"value": 60_000, "date": month_start(12).isoformat()})
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(plan["wealth"] + 60_000) and _split(g) == _split(planned)
    client.put(f"/api/goal/assets/{asset}", json={"kind": "debt"})
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(plan["wealth"] - 60_000) and _split(g) == _split(planned)
    client.delete(f"/api/goal/assets/{asset}")
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(plan["wealth"]) and _split(g) == _split(planned)


def test_a_value_on_the_start_day_counts_as_the_start(db, planned):
    _asset(month_start(3))
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(planned["plan"]["wealth"] + 100_000)
    assert _split(g) == _split(planned)


def test_an_asset_added_the_day_the_plan_starts_counts_as_the_start(db, stub_market):
    flow(db, TODAY, 1_000)
    save(target_amount=50_000, schedule=[step(TODAY, 100)])
    _asset(TODAY, 4_000, kind="savings")
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(5_000.0)
    assert g["track"]["gap"] == g["track"]["outside_change"] == g["track"]["return_gap"] == 0.0


def test_a_removed_or_added_earlier_value_moves_the_start(db, planned):
    asset = _asset(month_start(2), 5_000)  # after the start: outside money that came later
    assert _split(page()) == (*_split(planned)[:2], 5_000.0)
    r = client.post(f"/api/goal/assets/{asset}/values",
                    json={"value": 4_000, "date": month_start(6).isoformat()})
    assert r.status_code == 200
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(planned["plan"]["wealth"] + 4_000)
    assert _split(g) == (*_split(planned)[:2], 1_000.0)
    client.delete(f"/api/goal/assets/{asset}/values/{month_start(6).isoformat()}")
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(planned["plan"]["wealth"])
    assert _split(g) == (*_split(planned)[:2], 5_000.0)


def test_a_new_currency_on_a_backdated_asset_moves_the_start(db, planned, stub_market):
    euro_rate(stub_market)  # one dollar is half a euro
    asset = _asset(month_start(6), 1_000)
    client.put(f"/api/goal/assets/{asset}", json={"currency": "EUR"})
    g = page()
    assert g["plan"]["wealth"] == pytest.approx(planned["plan"]["wealth"] + 2_000)
    assert _split(g) == _split(planned)


def test_the_chart_read_beside_the_page_has_the_new_start(db, planned):
    _asset(month_start(12))
    # The page asks for the goal and the chart at once: whichever comes first is right.
    t = client.get("/api/goal/track").json()
    assert t["plan"]["wealth"] == pytest.approx(planned["plan"]["wealth"] + 100_000)


def test_a_value_after_the_start_or_a_new_name_leaves_the_start_alone(db, planned):
    asset = _asset(month_start(2), 5_000)
    client.put(f"/api/goal/assets/{asset}", json={"name": "Renamed"})
    db.expire_all()
    row = db.query(GoalPlan).one()
    assert (row.currency, row.wealth) == ("USD", pytest.approx(planned["plan"]["wealth"]))


# ---------- C5: trades with no deposits recorded ----------

def test_without_recorded_flows_past_days_count_no_cash_either(db, stub_market):
    """Today's total leaves cash out when no deposit is recorded (the trades
    alone would make it a debt); the start and the chart do the same."""
    book(db, stub_market, flows=())
    g = save(target_amount=50_000, schedule=[step(month_start(2), 100)])
    assert g["cash_total"] is None and g["total_wealth"] == pytest.approx(1_200.0)
    closes = stub_market["closes"]["AAA"]
    start_close = float(closes[closes.index <= pd.Timestamp(month_start(2))].iloc[-1])
    assert g["plan"]["wealth"] == pytest.approx(start_close * 10, abs=0.01)
    pts = [p for p in client.get("/api/goal/track").json()["points"] if p["actual"] is not None]
    day = [p for p in pts if p["date"].endswith("T23:59")][-1]
    assert day["actual"] == pytest.approx(float(closes.iloc[-1]) * 10, abs=0.01)


def test_with_one_flow_recorded_the_cash_counts_on_every_day(db, stub_market):
    flow(db, date(2026, 3, 10), 500)
    db.add(Transaction(ticker="AAA", type=TxType.BUY, date=date(2026, 3, 2), quantity=1, price=100.0))
    db.commit()
    assert goal.cash_series(db, "USD", [date(2026, 3, 5), date(2026, 3, 12)]) == [-100.0, 400.0]


# ---------- G7: plan vs actual by whole months ----------

def _on_plan(deposits, start: date, today: date, monthly=500.0, steps=None) -> dict:
    """plan_track for a book of cash alone at 0%: the deposits as (day, amount)."""
    before = sum(a for d, a in deposits if (d.year, d.month) == (start.year, start.month) and d <= start)
    this_month = sum(a for d, a in deposits if (d.year, d.month) == (today.year, today.month) and d > start)
    since = sum(a for d, a in deposits if start < d)
    wealth = sum(a for d, a in deposits if d <= start)
    return goal.plan_track(
        today, start, wealth, monthly, 0, actual=wealth + since, deposits_since=since,
        steps=steps, before_start=before, this_month=this_month,
    )


@pytest.mark.parametrize("start_day", [1, 8, 20])
@pytest.mark.parametrize("pay_day", [1, 8, 15, 28])
def test_a_deposit_every_month_on_any_day_never_reads_behind(start_day, pay_day):
    """The plan starts in January and 500 comes in every month on the same
    day (January's may be in the start wealth already). Looked at on any
    later day of the year, the deposits are on plan."""
    start = date(2026, 1, start_day)
    every = [(date(2026, m, pay_day), 500.0) for m in range(1, 13)]
    day = start
    while day.year == 2026:
        t = _on_plan([(d, a) for d, a in every if d <= day], start, day)
        assert t["deposit_gap"] == 0.0 and t["gap"] == 0.0, (start, day, t)
        day += timedelta(days=1)


def test_a_missed_month_counts_once_it_is_over():
    start = date(2026, 1, 1)
    paid = [(date(2026, 1, 5), 500.0)]
    assert _on_plan(paid, start, date(2026, 2, 28))["deposit_gap"] == 0.0
    t = _on_plan(paid, start, date(2026, 3, 1))
    assert (t["planned_deposits"], t["deposit_gap"], t["gap"]) == (1_000.0, -500.0, -500.0)
    # Half of this month's amount in: half of it counts, no more.
    t = _on_plan([*paid, (date(2026, 2, 3), 200.0)], start, date(2026, 2, 10))
    assert (t["planned_deposits"], t["deposit_gap"]) == (700.0, 0.0)
    # More than planned is ahead at once.
    assert _on_plan([*paid, (date(2026, 2, 3), 800.0)], start, date(2026, 2, 10))["deposit_gap"] == 300.0


def test_a_change_inside_a_month_counts_like_the_panel_does():
    start = date(2026, 1, 1)
    steps = [(start, 300.0), (date(2026, 3, 16), 900.0)]
    t = _on_plan([], start, date(2026, 4, 1), monthly=300.0, steps=steps)
    assert t["planned_deposits"] == pytest.approx(
        300 * 2 + goal._planned_in_month(steps, 2026, 3), abs=0.01)


def test_each_months_amount_earns_from_the_end_of_its_month():
    """At a real return a deposit counts from its month's last day, so paying
    earlier in the month can only put you ahead."""
    t = goal.plan_track(date(2026, 3, 31), date(2026, 1, 1), 10_000, 500, 12,
                        actual=0.0, deposits_since=0.0)
    months = lambda a, b: (b - a).days / goal.DAYS_PER_MONTH  # noqa: E731
    end = date(2026, 3, 31)
    want = 10_000 * 1.12 ** (months(date(2026, 1, 1), end) / 12) + sum(
        500 * 1.12 ** (months(d, end) / 12) for d in (date(2026, 1, 31), date(2026, 2, 28)))
    assert t["planned_now"] == pytest.approx(want, abs=0.01)
    # The drawn line, which spreads the amount over the days, meets it when a month ends.
    line = goal.plan_value(10_000, 500, 12, months(date(2026, 1, 1), date(2026, 3, 1)))
    t = goal.plan_track(date(2026, 3, 1), date(2026, 1, 1), 10_000, 500, 12, 0.0, 0.0)
    assert t["planned_now"] == pytest.approx(line, abs=35)


def test_the_track_and_the_contribution_plan_agree(db, stub_market):
    """Three completed months at 200 planned, 150 in each, nothing yet this
    month: both panels say 150 short, and neither counts this month."""
    for off in (3, 2, 1):
        flow(db, month_start(off) + timedelta(days=4), 150)
    g = save(target_amount=50_000, schedule=[step(month_start(3), 200)])
    assert g["plan_tracking"]["shortfall"] == pytest.approx(150.0)
    assert g["track"]["deposit_gap"] == pytest.approx(-150.0)
    assert g["track"]["gap"] == pytest.approx(-150.0)
    flow(db, month_start(1) + timedelta(days=6), 150)  # caught up
    g = page()
    assert g["plan_tracking"]["on_plan"] is True
    assert g["track"]["deposit_gap"] == g["track"]["gap"] == 0.0


def test_the_drawn_plan_line_stays_continuous(db, stub_market):
    book(db, stub_market)
    save(target_amount=50_000, schedule=[step(month_start(3), 304.375)])  # 10 a day
    pts = [p for p in client.get("/api/goal/track").json()["points"]
           if p["plan"] is not None and p["date"].endswith("T23:59")]
    days = [date.fromisoformat(p["date"][:10]) for p in pts]
    slopes = [(b["plan"] - a["plan"]) / (e - d).days
              for a, b, d, e in zip(pts, pts[1:], days, days[1:])]
    assert slopes and all(s == pytest.approx(10.0, abs=0.02) for s in slopes)
