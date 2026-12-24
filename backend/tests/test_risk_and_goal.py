from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app.models import CashFlow, Setting, Transaction, TxType
from app.services.goal import build_goal
from app.services.risk import build_risk


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


# ---------- risk ----------

def make_closes(days: int, drift: float = 0.001):
    idx = pd.date_range(date(2026, 1, 5), periods=days, freq="B")
    rng = np.random.default_rng(42)
    aapl = 100 * np.cumprod(1 + drift + rng.normal(0, 0.01, days))
    spy = 400 * np.cumprod(1 + drift / 2 + rng.normal(0, 0.006, days))
    return pd.DataFrame({"AAPL": aapl, "SPY": spy}, index=idx)


def test_risk_metrics_computed_with_enough_history(stub_market):
    closes = make_closes(60)
    stub_market["closes"] = closes
    stub_market["quotes"]["AAPL"] = {
        "price": float(closes["AAPL"].iloc[-1]),
        "prev_close": float(closes["AAPL"].iloc[-2]),
    }
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 10, 100.0)]

    report = build_risk(txs, base_currency="USD", benchmark="SPY")
    m = report["metrics"]
    assert m["sample_days"] == 60
    # Annualized return is exactly the period return compounded to a year.
    assert m["period_return_pct"] is not None
    expected_ann = (1 + m["period_return_pct"] / 100) ** (252 / 60) - 1
    assert m["annualized_return_pct"] == pytest.approx(expected_ann * 100, abs=0.1)
    assert m["annualized_volatility_pct"] is not None and m["annualized_volatility_pct"] > 0
    assert m["max_drawdown_pct"] is not None and m["max_drawdown_pct"] <= 0
    assert m["beta"] is not None
    assert m["worst_day_pct"] <= m["best_day_pct"]
    assert len(report["drawdown"]) == 60


def test_risk_concentration_single_position_flags(stub_market):
    closes = make_closes(30)
    stub_market["closes"] = closes
    stub_market["quotes"]["AAPL"] = {"price": 110.0, "prev_close": 109.0}
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 10, 100.0)]

    report = build_risk(txs, base_currency="USD")
    assert report["weights"][0]["weight_pct"] == pytest.approx(100.0)
    assert report["hhi"] == pytest.approx(1.0)
    assert report["effective_positions"] == pytest.approx(1.0)
    assert any("single-stock" in f["text"] for f in report["flags"])


def _themes(*themes, watched=frozenset()):
    """A risk_config()-shaped dict: (name, tickers, cap) per theme."""
    return {
        "themes": [
            {"id": i + 1, "name": n, "tickers": set(t), "cap_pct": c, "color": i}
            for i, (n, t, c) in enumerate(themes)
        ],
        "watched": set(watched),
    }


def test_risk_themes_measured_and_flagged_against_their_caps(stub_market):
    """The investor's named cross-sector themes: each theme's member weights
    summed, a breach flag only when that theme has a cap and is over it —
    the concentration sector taxonomy can't see (the 2026-08-11 finding: a
    75%-capped cluster at 84% while the page warned about a 50% sector)."""
    closes = make_closes(30)
    closes["MSFT"] = closes["AAPL"] * 0.5
    stub_market["closes"] = closes
    stub_market["quotes"]["AAPL"] = {"price": 110.0, "prev_close": 109.0}
    stub_market["quotes"]["MSFT"] = {"price": 55.0, "prev_close": 54.0}
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 30, 100.0),  # ~75.7% of value
        tx("MSFT", TxType.BUY, date(2026, 1, 5), 19.3, 50.0),
    ]

    report = build_risk(
        txs, base_currency="USD",
        themes=_themes(("software", {"MSFT"}, 50.0), ("megacap tech", {"AAPL"}, 70.0)),
    )
    # Largest share first, whatever order the themes came in.
    assert [t["name"] for t in report["themes"]] == ["megacap tech", "software"]
    big, small = report["themes"]
    assert big["tickers"] == ["AAPL"]
    assert big["pct"] == pytest.approx(report["weights"][0]["weight_pct"], abs=0.01)
    assert big["pct"] > 70.0 and small["pct"] < 50.0
    assert big["id"] == 2 and big["color"] == 1
    breach = [f for f in report["flags"] if "above your 70% cap" in f["text"]]
    assert breach and breach[0]["level"] == "warn"
    assert "Theme 'megacap tech'" in breach[0]["text"]
    # The breach leads the list — the sharpest signal first — and the theme
    # within its cap raises nothing.
    assert report["flags"][0] is breach[0]
    assert not any("50% cap" in f["text"] for f in report["flags"])
    # Every holding is in a theme: nothing unthemed.
    assert report["unthemed"] == [] and report["unthemed_pct"] == 0

    # Two themes over their caps: the one furthest over leads.
    both = build_risk(
        txs, base_currency="USD",
        themes=_themes(("software", {"MSFT"}, 5.0), ("megacap tech", {"AAPL"}, 70.0)),
    )
    caps = [f["text"] for f in both["flags"] if "cap." in f["text"]]
    assert caps[0].startswith("Theme 'software'") and caps[1].startswith("Theme 'megacap")

    # Without a cap: measured, no flag.
    uncapped = build_risk(
        txs, base_currency="USD", themes=_themes(("t", {"AAPL"}, None))
    )
    assert uncapped["themes"][0]["cap_pct"] is None
    assert not any("cap" in f["text"] for f in uncapped["flags"])

    # Dead entries and the unthemed side: a member matching neither a
    # holding nor the watchlist is surfaced; watchlisted-but-unheld is fine.
    ghost = build_risk(
        txs, base_currency="USD",
        themes=_themes(("t", {"AAPL", "ZZZZ", "WATCHED"}, None), watched={"WATCHED"}),
    )
    assert ghost["themes"][0]["unmatched"] == ["ZZZZ"]
    assert ghost["unthemed"] == ["MSFT"]
    assert ghost["unthemed_pct"] == pytest.approx(100 - ghost["themes"][0]["pct"], abs=0.02)

    # No theme exists: an empty list, and no holding reads as "unthemed".
    none = build_risk(txs, base_currency="USD")
    assert none["themes"] == [] and none["unthemed"] == []


def test_risk_theme_held_but_unpriced_member_is_not_a_dead_entry(stub_market):
    """A member the vendor can't price right now is still held: it goes in
    its own "unpriced" bucket (excluded from the sum), never in "unmatched"
    — the dead-entry label would brand a live position "typo or delisted?"
    over a quote hiccup, and enough unpriced members could shrink the sum
    below the cap (2026-08-11 panel finding)."""
    stub_market["quotes"]["AAPL"] = {"price": 110.0, "prev_close": 109.0}
    txs = [
        tx("AAPL", TxType.BUY, date(2026, 1, 5), 30, 100.0),
        tx("GHOSTQ", TxType.BUY, date(2026, 1, 5), 10, 50.0),  # no quote today
    ]
    report = build_risk(
        txs, base_currency="USD", themes=_themes(("t", {"AAPL", "GHOSTQ"}, 70.0))
    )
    c = report["themes"][0]
    assert c["unpriced"] == ["GHOSTQ"]
    assert c["unmatched"] == []          # held — not dead
    assert c["tickers"] == ["AAPL"]      # the sum counts only priced members
    assert c["pct"] == pytest.approx(100.0, abs=0.01)
    # Unpriced is not "unthemed" either: it has a theme.
    assert report["unthemed"] == []


def test_risk_handles_no_market_data(stub_market):
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 10, 100.0)]
    report = build_risk(txs, base_currency="USD")
    assert report["metrics"]["annualized_volatility_pct"] is None
    assert report["drawdown"] == []
    # Unpriced holding flagged rather than silently dropped
    assert any("AAPL" in f["text"] for f in report["flags"])


# ---------- goal ----------

def set_goal(db, target=None, monthly=None, ret=None):
    rows = {
        "goal_target_amount": target,
        "goal_monthly_contribution": monthly,
        "goal_expected_return_pct": ret,
    }
    for k, v in rows.items():
        if v is not None:
            db.add(Setting(key=k, value=str(v)))
    db.commit()


def test_goal_projection_zero_return_is_linear(db_session, stub_market):
    set_goal(db_session, target=1000, monthly=100, ret=0)
    payload = build_goal(db_session, "USD")
    # 0% return, 100/month from 0 -> exactly 10 months to 1000
    assert payload["eta"]["expected"]["months"] == 10
    assert payload["projections"][0]["expected"] == pytest.approx(100.0)
    assert payload["projections"][9]["expected"] == pytest.approx(1000.0)
    # conservative (-3%) slower, optimistic (+3%) at least as fast
    assert payload["eta"]["conservative"]["months"] >= 10
    assert payload["eta"]["optimistic"]["months"] <= 10


def test_goal_cash_flow_totals_convert_currency(db_session, stub_market):
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.20, "prev_close": 1.20}
    db_session.add(CashFlow(date=date(2026, 2, 5), amount=500, currency="EUR", notes=""))
    db_session.add(CashFlow(date=date(2026, 2, 8), amount=-100, currency="EUR", notes=""))
    db_session.add(CashFlow(date=date(2026, 3, 8), amount=200, currency="USD", notes=""))
    db_session.commit()

    payload = build_goal(db_session, "USD")
    flows = payload["cash_flows"]
    assert flows["count"] == 3
    assert flows["deposited"] == pytest.approx(500 * 1.2 + 200)
    assert flows["withdrawn"] == pytest.approx(100 * 1.2)
    assert flows["net"] == pytest.approx(500 * 1.2 - 100 * 1.2 + 200)
    assert flows["first_date"] == "2026-02-05"


def test_goal_without_target_returns_config_only(db_session, stub_market):
    payload = build_goal(db_session, "USD")
    assert payload["config"]["target_amount"] is None
    assert payload["projections"] == []
    assert payload["progress_pct"] is None
    assert payload["reached"] is False


def test_update_goal_sets_clears_and_leaves_fields(db_session):
    from app.routers.goal import GoalConfigIn, read_goal, update_goal

    from app.routers.goal import ScheduleStepIn

    step = ScheduleStepIn(monthly=500, **{"from": "2026-02-05"})
    update_goal(GoalConfigIn(target_amount=100000, schedule=[step]), db_session)
    cfg = read_goal(db_session)["config"]
    assert cfg["target_amount"] == 100000
    assert cfg["schedule"] == [{"from": "2026-02-05", "monthly": 500.0}]

    # Explicit null clears the target; the omitted schedule is left unchanged.
    update_goal(GoalConfigIn(target_amount=None), db_session)
    cfg = read_goal(db_session)["config"]
    assert cfg["target_amount"] is None      # cleared, not silently ignored
    assert cfg["schedule"] == [{"from": "2026-02-05", "monthly": 500.0}]  # untouched (absent from the payload)


def test_update_goal_rejects_non_positive_target(db_session):
    from fastapi import HTTPException

    from app.routers.goal import GoalConfigIn, update_goal

    with pytest.raises(HTTPException) as exc:
        update_goal(GoalConfigIn(target_amount=0), db_session)
    assert exc.value.status_code == 422


def test_goal_includes_derived_cash_in_wealth_and_pnl(db_session, stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    db_session.add(CashFlow(date=date(2026, 1, 2), amount=1500.0, currency="USD", notes=""))
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=10, price=100.0))
    db_session.commit()
    set_goal(db_session, target=10_000, ret=0)

    payload = build_goal(db_session, "USD")
    assert payload["current_value"] == pytest.approx(1200.0)   # holdings
    assert payload["cash_total"] == pytest.approx(500.0)       # 1500 in - 1000 invested
    assert payload["total_wealth"] == pytest.approx(1700.0)
    # Idle cash no longer drags the metric: equals unrealized gain here.
    assert payload["invested_pnl"] == pytest.approx(200.0)
    assert payload["progress_pct"] == pytest.approx(17.0)
    # Projections compound from total wealth (plus month-1 contribution).
    assert payload["projections"][0]["expected"] == pytest.approx(
        1700.0 + payload["assumed_monthly_contribution"]
    )


def test_goal_reports_rsu_vest_value_beside_the_untouched_pnl(db_session, stub_market):
    """Granted stock lifts wealth without a deposit, so "P&L vs net deposits"
    carries it as if it were a gain. The payload names that part — converted
    like every other trade amount — and leaves the P&L number as it was."""
    stub_market["quotes"]["AAPL"] = {"price": 100.0, "prev_close": 100.0}
    stub_market["quotes"]["AMZN"] = {"price": 200.0, "prev_close": 200.0}
    db_session.add(CashFlow(date=date(2026, 1, 2), amount=1000.0, currency="USD", notes=""))
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=5, price=100.0))
    db_session.add(Transaction(ticker="AMZN", type=TxType.RSU, date=date(2026, 2, 9),
                               quantity=3.75, price=200.0))
    db_session.commit()

    payload = build_goal(db_session, "USD")
    # Flat prices: the whole "P&L" is the 750 of vested stock.
    assert payload["total_wealth"] == pytest.approx(1750.0)   # 500 + 750 held, 500 cash
    assert payload["invested_pnl"] == pytest.approx(750.0)
    assert payload["rsu_vest_value"] == pytest.approx(750.0)

    # Base currency EUR: the USD grant converts at today's rate, like trades.
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.25, "prev_close": 1.25}
    assert build_goal(db_session, "EUR")["rsu_vest_value"] == pytest.approx(600.0)


def test_goal_rsu_vest_value_is_zero_without_grants(db_session, stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=10, price=100.0))
    db_session.commit()
    assert build_goal(db_session, "USD")["rsu_vest_value"] == 0.0
    assert build_goal(db_session, "USD")["invested_pnl"] is None  # unchanged


def test_goal_falls_back_to_holdings_without_flows(db_session, stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=10, price=100.0))
    db_session.commit()
    set_goal(db_session, target=10_000, ret=0)

    payload = build_goal(db_session, "USD")
    assert payload["cash_total"] is None          # trades-only ledger is meaningless
    assert payload["total_wealth"] == pytest.approx(1200.0)
    assert payload["invested_pnl"] is None        # no deposits recorded


def _month_start(offset: int) -> date:
    """First day of the month `offset` months before the current one."""
    today = date.today()
    idx = today.year * 12 + (today.month - 1) - offset
    return date(idx // 12, idx % 12 + 1, 1)


def test_goal_plan_tracking_behind_plan(db_session, stub_market):
    set_goal(db_session, target=10_000, monthly=200, ret=0)
    # History starts 4 months back (outside the window); the last three
    # completed months deposited 100 / 50 / 0 -> pace 50/mo vs 200 planned.
    db_session.add(CashFlow(date=_month_start(4), amount=200, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(3), amount=100, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(2), amount=50, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(0), amount=20, currency="USD", notes=""))
    db_session.commit()

    pt = build_goal(db_session, "USD")["plan_tracking"]
    assert pt["window_months"] == 3
    assert pt["planned_monthly"] == pytest.approx(200.0)
    assert pt["actual_monthly"] == pytest.approx(50.0)
    assert pt["monthly_gap"] == pytest.approx(150.0)
    assert pt["shortfall"] == pytest.approx(450.0)  # 3 x 200 - 150
    assert pt["on_plan"] is False
    assert pt["this_month_net"] == pytest.approx(20.0)
    assert pt["this_month_remaining"] == pytest.approx(180.0)
    # The slower pace lands later; slip is the difference between the ETAs.
    assert pt["eta_actual"]["months"] > pt["eta_planned"]["months"]
    assert pt["slip_months"] == pt["eta_actual"]["months"] - pt["eta_planned"]["months"]


def test_goal_plan_tracking_on_plan(db_session, stub_market):
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    for off in (1, 2, 3):
        db_session.add(
            CashFlow(date=_month_start(off), amount=150, currency="USD", notes="")
        )
    db_session.commit()

    pt = build_goal(db_session, "USD")["plan_tracking"]
    assert pt["on_plan"] is True
    assert pt["shortfall"] == 0.0
    assert pt["actual_monthly"] == pytest.approx(150.0)
    assert pt["monthly_gap"] == pytest.approx(-50.0)
    # An ahead-of-plan pace can only pull the date in, never push it out.
    assert pt["slip_months"] <= 0


def test_goal_plan_tracking_absent_without_monthly(db_session, stub_market):
    set_goal(db_session, target=10_000, ret=0)
    db_session.add(CashFlow(date=_month_start(2), amount=100, currency="USD", notes=""))
    db_session.commit()
    assert build_goal(db_session, "USD")["plan_tracking"] is None


def test_goal_plan_tracking_young_history_has_no_pace(db_session, stub_market):
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(0), amount=40, currency="USD", notes=""))
    db_session.commit()

    pt = build_goal(db_session, "USD")["plan_tracking"]
    assert pt["window_months"] == 0
    assert pt["actual_monthly"] is None
    assert pt["on_plan"] is None
    assert pt["this_month_net"] == pytest.approx(40.0)
    assert pt["this_month_remaining"] == pytest.approx(60.0)


def test_goal_uses_observed_savings_rate_when_no_contribution_set(db_session, stub_market):
    months_back = 4
    today = date.today()
    first = (today.replace(day=1) - timedelta(days=months_back * 31)).replace(day=5)
    db_session.add(CashFlow(date=first, amount=500, currency="USD", notes=""))
    db_session.commit()
    set_goal(db_session, target=10_000, ret=0)

    payload = build_goal(db_session, "USD")
    assert payload["config"]["schedule"] == [] and payload["plan_source"] == "observed"
    assert payload["assumed_monthly_contribution"] == pytest.approx(
        500 / payload["cash_flows"]["months_active"], abs=0.01
    )


def test_goal_average_runs_over_completed_months_and_paces_the_eta(db_session, stub_market):
    # First flow five months back, one last month, one this month: the
    # average divides the completed months' net by their count (5) and
    # ignores the half-finished current month; the ETA at the actual pace
    # runs at that long-run average, while the banner still reads the last
    # three months (2026-09-14).
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(5), amount=1000, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(1), amount=100, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(0), amount=999, currency="USD", notes=""))
    db_session.commit()

    payload = build_goal(db_session, "USD")
    flows = payload["cash_flows"]
    assert flows["months_active"] == 5
    assert flows["avg_monthly_net"] == pytest.approx(220.0)  # (1000 + 100) / 5
    assert flows["net"] == pytest.approx(2099.0)  # the total still counts this month
    pt = payload["plan_tracking"]
    assert pt["pace_monthly"] == pytest.approx(220.0)
    assert pt["actual_monthly"] == pytest.approx(33.33, abs=0.01)  # the 3-month window: 0 / 0 / 100
    assert pt["on_plan"] is False  # behind over the window ...
    # ... yet the long-run pace beats the 100/month plan, so the date pulls in.
    assert pt["eta_actual"]["months"] < pt["eta_planned"]["months"]
    assert pt["slip_months"] < 0
    assert payload["reached"] is False


def test_goal_reached_reads_as_such(db_session, stub_market):
    set_goal(db_session, target=100, monthly=10, ret=0)
    db_session.add(CashFlow(date=_month_start(1), amount=500, currency="USD", notes=""))
    db_session.commit()
    payload = build_goal(db_session, "USD")
    assert payload["reached"] is True
    assert payload["progress_pct"] >= 100


def test_goal_carries_the_books_realized_return(db_session, stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    bought = date.today() - timedelta(days=200)  # under a year, whenever this runs
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=bought,
                               quantity=10, price=100.0))
    db_session.commit()
    set_goal(db_session, target=10_000, ret=0)
    rr = build_goal(db_session, "USD")["realized_return"]
    assert rr is not None
    assert rr["pct"] == pytest.approx(20.0, abs=0.5)  # 100 -> 120, cumulative under a year
    assert rr["since"] == bought.isoformat()
    assert rr["annualized"] is False
    # Under a year the realized rate is a cumulative move — no scenario from it yet.
    assert "realized" not in build_goal(db_session, "USD")["eta"]


def test_goal_required_monthly_matches_the_projection():
    from app.services.goal import _project, required_monthly
    # 0% return: the plain gap spread over the months.
    assert required_monthly(1_000, 10_000, 0, 18) == pytest.approx(500.0)
    # 12% a year: the closed form lands the projection exactly on the target.
    need = required_monthly(5_000, 50_000, 12, 60)
    assert _project(5_000, 12, need)[59] == pytest.approx(50_000, rel=1e-9)
    # A balance that gets there by itself needs nothing.
    assert required_monthly(60_000, 50_000, 12, 60) == 0.0


def test_goal_target_date_sets_the_plan_it_tracks(db_session, stub_market):
    # No monthly amount typed: the date's required contribution is the plan
    # the page projects and tracks (a typed amount would win over it).
    today = date.today()
    ym = f"{today.year + 2:04d}-{today.month:02d}"  # 24 months out
    set_goal(db_session, target=10_000, ret=0)
    db_session.add(Setting(key="goal_target_date", value=ym))
    db_session.add(CashFlow(date=_month_start(2), amount=1_000, currency="USD", notes=""))
    db_session.commit()

    payload = build_goal(db_session, "USD")
    assert payload["config"]["target_date"] == ym
    req = payload["required"]
    assert req["months"] == 24
    assert req["monthly"] == pytest.approx((10_000 - 1_000) / 24, abs=0.01)
    assert payload["plan_source"] == "target_date"
    assert payload["assumed_monthly_contribution"] == pytest.approx(req["monthly"], abs=0.01)
    assert payload["plan_tracking"]["planned_monthly"] == pytest.approx(req["monthly"], abs=0.01)
    # Landing on the date: the expected ETA is the target month.
    assert payload["eta"]["expected"]["months"] == 24
    assert payload["eta"]["expected"]["date"] == ym


def test_goal_milestone_is_the_next_round_mark_short_of_the_target(db_session, stub_market):
    from app.services.goal import next_milestone
    assert next_milestone(5_900, 1_000_000) == 10_000
    assert next_milestone(12_000, 1_000_000) == 25_000
    assert next_milestone(900_000, 1_000_000) is None  # the target itself is next
    assert next_milestone(5_000, 8_000) is None

    set_goal(db_session, target=750_000, monthly=900, ret=0)
    db_session.add(CashFlow(date=_month_start(2), amount=4_000, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(1), amount=2_000, currency="USD", notes=""))
    db_session.commit()
    payload = build_goal(db_session, "USD")
    ms = payload["milestone"]
    assert ms["amount"] == 10_000
    assert ms["is_target"] is False
    assert ms["progress_pct"] == pytest.approx(60.0)
    assert ms["eta_plan"]["months"] == 5  # 6,000 + 900/month -> 10,000
    assert ms["pace_monthly"] == pytest.approx(3_000.0)  # (4,000 + 2,000) / 2 completed months
    assert ms["eta_pace"]["months"] == 2  # 6,000 + 3,000/month
    # The projections carry the pace curve beside the plan's.
    assert payload["projections"][0]["expected"] == pytest.approx(6_900.0)
    assert payload["projections"][0]["pace"] == pytest.approx(9_000.0)


def test_goal_milestone_absent_once_reached(db_session, stub_market):
    set_goal(db_session, target=100, monthly=10, ret=0)
    db_session.add(CashFlow(date=_month_start(1), amount=500, currency="USD", notes=""))
    db_session.commit()
    payload = build_goal(db_session, "USD")
    assert payload["reached"] is True
    assert payload["milestone"] is None


def test_update_goal_validates_and_clears_the_target_date(db_session):
    from fastapi import HTTPException

    from app.routers.goal import GoalConfigIn, update_goal

    with pytest.raises(HTTPException):
        update_goal(GoalConfigIn(target_date="2040-13"), db_session)
    with pytest.raises(HTTPException):
        update_goal(GoalConfigIn(target_date="2020-01"), db_session)
    out = update_goal(GoalConfigIn(target_amount=10_000, target_date=" 2040-01 "), db_session)
    assert out["config"]["target_date"] == "2040-01"
    assert out["required"]["date"] == "2040-01"
    assert out["required"]["monthly"] > 0
    out = update_goal(GoalConfigIn(target_date=None), db_session)
    assert out["config"]["target_date"] is None
    assert out["required"] is None


def test_goal_target_date_lands_on_the_date_at_a_real_return(db_session, stub_market):
    # The required amount is rounded up to the cent: at 8% the plan's ETA is
    # the target month itself, never the month after.
    today = date.today()
    ym = f"{today.year + 5:04d}-{today.month:02d}"  # 60 months out
    set_goal(db_session, target=50_000, ret=8)
    db_session.add(Setting(key="goal_target_date", value=ym))
    db_session.add(CashFlow(date=_month_start(1), amount=5_000, currency="USD", notes=""))
    db_session.commit()
    payload = build_goal(db_session, "USD")
    assert payload["required"]["months"] == 60
    assert payload["eta"]["expected"]["months"] == 60
    assert payload["eta"]["expected"]["date"] == ym


# ---------- goal track (2026-09-14) ----------

def test_goal_anchors_the_plan_once_and_measures_against_it(db_session, stub_market):
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(1), amount=1_000, currency="USD", notes=""))
    db_session.commit()
    # A plain read never writes; a recorded read anchors the plan once.
    assert build_goal(db_session, "USD")["plan"] is None
    first = build_goal(db_session, "USD", record=True)
    p1 = first["plan"]
    assert p1["wealth"] == pytest.approx(1_000.0)  # the cash on the start day
    assert p1["contribution"] == 100.0
    assert p1["eta_months"] == 90  # (10,000 - 1,000) / 100
    # The plan runs from the first deposit by default; it was set today.
    assert p1["anchored_on"] == _month_start(1).isoformat()
    assert p1["set_on"] == date.today().isoformat()
    assert first["plan_start"] == _month_start(1).isoformat()
    assert build_goal(db_session, "USD", record=True)["plan"]["id"] == p1["id"]
    # The start day's deposit covers that month's amount and this month is not
    # over: nothing is missing yet, as the Contribution plan panel says.
    from app.services.goal import DAYS_PER_MONTH
    track = first["track"]
    months = (date.today() - _month_start(1)).days / DAYS_PER_MONTH
    assert track["months_elapsed"] == pytest.approx(months, abs=0.02)
    assert track["planned_now"] == pytest.approx(1_000.0)
    assert track["deposits_since"] == track["planned_deposits"] == 0.0
    assert track["gap"] == track["return_gap"] == 0.0
    assert first["plan_tracking"]["on_plan"] is True
    # The recorded read also logged this month's forecast, once.
    assert [r["month"] for r in first["eta_log"]] == [date.today().strftime("%Y-%m")]
    # A changed plan replaces the row — one row, no history (2026-09-14 evening).
    from app.models import GoalPlan
    db_session.query(Setting).filter_by(key="goal_monthly_contribution").update({"value": "200"})
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    p2 = payload["plan"]
    assert p2["id"] != p1["id"] and p2["contribution"] == 200.0
    assert db_session.query(GoalPlan).count() == 1
    # Flipped back: a fresh anchor, still one row.
    db_session.query(Setting).filter_by(key="goal_monthly_contribution").update({"value": "100"})
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    assert payload["plan"]["id"] not in (p1["id"], p2["id"]) and payload["plan"]["contribution"] == 100.0
    assert db_session.query(GoalPlan).count() == 1
    # Without a plan there is nothing to measure against — the row stays.
    db_session.query(Setting).filter_by(key="goal_monthly_contribution").update({"value": ""})
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    assert payload["plan"] is None and payload["track"] is None
    assert db_session.query(GoalPlan).count() == 1


def test_goal_track_splits_the_gap_into_deposits_and_the_market():
    from app.services.goal import DAYS_PER_MONTH, plan_track
    # Anchored three calendar months ago at 1,000 with 100/month at 0%: the
    # plan expects 1,300 by now; 1,450 with 250 deposited means the deposits
    # fell 50 short and the market gave 200.
    today, anchored = date(2026, 4, 1), date(2026, 1, 1)
    t = plan_track(today, anchored, 1_000, 100, 0, actual=1_450, deposits_since=250)
    assert t["months_elapsed"] == pytest.approx((today - anchored).days / DAYS_PER_MONTH, abs=0.01)
    assert t["planned_now"] == pytest.approx(1_300, abs=2)
    assert t["gap"] == pytest.approx(150, abs=2)
    assert t["deposit_gap"] == pytest.approx(-50, abs=2)
    assert t["return_gap"] == pytest.approx(200, abs=2)
    # At a real return the closed form matches the monthly projection.
    from app.services.goal import _project, plan_value
    assert plan_value(5_000, 200, 9, 24) == pytest.approx(_project(5_000, 9, 200)[23], rel=1e-9)


def test_goal_cash_series_replays_the_ledger_by_date(db_session, stub_market):
    from app.services.goal import cash_series
    d0, d1, d2 = date(2026, 3, 2), date(2026, 3, 10), date(2026, 3, 20)
    db_session.add(CashFlow(date=d0, amount=1_000, currency="USD", notes=""))
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=d1, quantity=5, price=100.0, fees=1))
    db_session.add(Transaction(ticker="AAPL", type=TxType.DIVIDEND, date=d2, price=12.0))
    db_session.commit()
    assert cash_series(db_session, "USD", [d0, d1, d2]) == [1_000.0, 499.0, 511.0]
    assert cash_series(db_session, "USD", [date(2026, 1, 1)]) == [0.0]


def test_goal_eta_log_writes_one_row_per_month(db_session, stub_market):
    from app.services.goal import log_eta
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(1), amount=1_000, currency="USD", notes=""))
    db_session.commit()
    assert log_eta(db_session, "USD") is True
    assert log_eta(db_session, "USD") is False
    rows = build_goal(db_session, "USD")["eta_log"]
    assert len(rows) == 1
    assert rows[0]["month"] == date.today().strftime("%Y-%m")
    assert rows[0]["eta_plan_months"] == 90  # (10,000 - 1,000) / 100 a month
    assert rows[0]["eta_pace_months"] == 9  # the 1,000/month pace of the one completed month
    assert rows[0]["wealth"] == pytest.approx(1_000.0)


def test_goal_realized_scenario_needs_a_year_of_history(db_session, stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    db_session.add(CashFlow(date=date(2025, 1, 2), amount=1_000, currency="USD", notes=""))
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 5),
                               quantity=10, price=100.0))
    db_session.commit()
    set_goal(db_session, target=100_000, monthly=100, ret=7)
    payload = build_goal(db_session, "USD")
    assert payload["realized_return"]["annualized"] is True
    assert "realized" in payload["eta"]
    assert payload["projections"][0]["realized"] is not None


def test_goal_plan_vs_actual_series_without_price_history(db_session, stub_market):
    from app.services.goal import plan_vs_actual
    assert plan_vs_actual(db_session, "USD", "SPY") == {"plan": None, "points": []}
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(1), amount=1_000, currency="USD", notes=""))
    db_session.commit()
    build_goal(db_session, "USD", record=True)
    out = plan_vs_actual(db_session, "USD", "SPY")
    assert out["plan"]["wealth"] == pytest.approx(1_000.0)
    # No holdings history yet: the anchor moment, the live wealth now (the
    # same cash), then the plan drawn ahead — two actual points from day one.
    assert out["points"][0]["actual"] == pytest.approx(1_000.0)
    assert "T" in out["points"][0]["date"]
    assert out["points"][1]["actual"] == pytest.approx(1_000.0)
    assert out["points"][1]["date"] >= out["points"][0]["date"]
    assert out["points"][-1]["actual"] is None
    assert out["points"][-1]["plan"] > out["points"][0]["plan"]


def test_goal_plan_start_setting_moves_the_anchor(db_session, stub_market):
    from app.services.goal import wealth_on
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(3), amount=600, currency="USD", notes=""))
    db_session.add(CashFlow(date=_month_start(1), amount=400, currency="USD", notes=""))
    db_session.commit()
    # Default: from the first deposit, at the cash of that day.
    payload = build_goal(db_session, "USD", record=True)
    assert payload["plan"]["anchored_on"] == _month_start(3).isoformat()
    assert payload["plan"]["wealth"] == pytest.approx(600.0)
    assert payload["track"]["deposits_since"] == pytest.approx(400.0)
    # An explicit start re-anchors at the wealth on that day (both deposits in).
    db_session.add(Setting(key="goal_plan_start", value=_month_start(1).isoformat()))
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    assert payload["plan_start"] == _month_start(1).isoformat()
    assert payload["config"]["schedule"] == [{"from": _month_start(1).isoformat(), "monthly": 100.0}]
    assert payload["plan"]["anchored_on"] == _month_start(1).isoformat()
    assert payload["plan"]["wealth"] == pytest.approx(1_000.0)
    assert payload["track"]["deposits_since"] == 0.0
    from app.models import GoalPlan
    assert db_session.query(GoalPlan).count() == 1  # replaced, not kept as history
    # Today's wealth is the live figure; a day before anything is 0.
    today = date.today()
    assert wealth_on(db_session, "USD", today, today, 1_234.5, []) == 1_234.5
    assert wealth_on(db_session, "USD", date(2025, 1, 1), today, 1_234.5, []) == 0.0


def test_update_goal_takes_one_schedule_and_validates_it(db_session):
    """One list of steps (2026-09-15): the earlier cadences, the amount in
    force today and the planned increases, sorted on save, one per day, the
    first on or before today (it is the plan's start)."""
    from fastapi import HTTPException

    from app.routers.goal import GoalConfigIn, ScheduleStepIn, update_goal
    step = lambda monthly, day: ScheduleStepIn(monthly=monthly, **{"from": day})  # noqa: E731
    today = date.today()
    tomorrow = (today + timedelta(days=1)).isoformat()
    later_day = (today + timedelta(days=60)).isoformat()
    base = dict(target_amount=10_000)
    for bad in (
        [step(-1, "2026-02-05")],
        [step(50, "2026-13-01")],
        [step(50, "2026-02-05"), step(60, "2026-02-05")],  # two steps on one day
        [step(50, tomorrow)],  # the first step is the start: not in the future
        [step(50, tomorrow), step(60, later_day)],
    ):
        with pytest.raises(HTTPException):
            update_goal(GoalConfigIn(**base, schedule=bad), db_session)
    # Any order in, date order out.
    out = update_goal(
        GoalConfigIn(**base, schedule=[step(300, later_day), step(100, "2026-02-05"), step(200, tomorrow)]),
        db_session,
    )
    rows = [
        {"from": "2026-02-05", "monthly": 100.0}, {"from": tomorrow, "monthly": 200.0},
        {"from": later_day, "monthly": 300.0},
    ]
    assert out["config"]["schedule"] == rows and out["schedule"] == rows
    assert out["plan_start"] == "2026-02-05"
    assert out["assumed_monthly_contribution"] == 100.0 and out["plan_source"] == "monthly"
    assert db_session.get(Setting, "goal_schedule").value == (
        f'[{{"from":"2026-02-05","monthly":100.0}},{{"from":"{tomorrow}","monthly":200.0}},'
        f'{{"from":"{later_day}","monthly":300.0}}]'
    )
    # Omitted leaves it; [] clears it (the observed pace then); so does null.
    out = update_goal(GoalConfigIn(expected_return_pct=5), db_session)
    assert len(out["config"]["schedule"]) == 3
    out = update_goal(GoalConfigIn(schedule=[]), db_session)
    assert out["config"]["schedule"] == [] and out["schedule"] is None
    assert out["plan_source"] == "observed"
    update_goal(GoalConfigIn(schedule=[step(100, "2026-02-05")]), db_session)
    out = update_goal(GoalConfigIn(schedule=None), db_session)
    assert out["config"]["schedule"] == []


# ---------- the contribution schedule (2026-09-14 evening) ----------

def test_goal_schedule_steps_through_its_cadences():
    from datetime import datetime, time

    from app.services.goal import (
        DAYS_PER_MONTH, _offsets, plan_value, schedule_eta, schedule_from, schedule_value,
    )
    start = date(2026, 1, 1)
    # 500/month for six months, then 1,000 — the path carries the first
    # segment's value into the second (one continuous path).
    change = start + timedelta(days=round(6 * DAYS_PER_MONTH))
    steps = schedule_from(start, [{"monthly": 500.0, "until": change}], 1_000.0)
    assert steps == [(start, 500.0), (change, 1_000.0)]
    offsets = _offsets(steps, datetime.combine(start, time(0, 0)))
    assert offsets[0] == (0.0, 500.0) and offsets[1][0] == pytest.approx(6.0, abs=0.02)
    six = offsets[1][0]
    assert schedule_value(1_000, offsets, 9, 12) == pytest.approx(
        plan_value(plan_value(1_000, 500, 9, six), 1_000, 9, 12 - six), rel=1e-9
    )
    # Inside the first segment nothing of the second counts.
    assert schedule_value(1_000, offsets, 9, 3) == pytest.approx(plan_value(1_000, 500, 9, 3))
    # One step is the closed form itself.
    one = _offsets([(start, 200.0)], datetime.combine(start, time(0, 0)))
    assert schedule_value(5_000, one, 9, 24) == pytest.approx(plan_value(5_000, 200, 9, 24))
    # A step the start moved past is empty and dropped.
    assert schedule_from(change, [{"monthly": 500.0, "until": change}], 1_000.0) == [(change, 1_000.0)]
    # The ETA is where the path itself reaches the target: at 0% the sums
    # are exact — 500 x six + 1,000 x n = 9,000 from 1,000 -> n = 9 - six/2.
    assert schedule_eta(1_000, offsets, 0, 10_000) == pytest.approx(six + 9 - six / 2, abs=1e-6)
    assert schedule_eta(1_000, offsets, 0, 3_000) == pytest.approx(4.0)  # inside the first segment
    assert schedule_eta(12_000, offsets, 0, 10_000) == 0.0  # already there
    assert schedule_eta(1_000, one, 0, 10_000_000) is None  # not within 40 years
    # At a real return the solved months agree with the projection's month count.
    from app.services.goal import _months_to_target, _project
    n = _months_to_target(_project(1_000, 9, 200), 10_000, 200)
    m = schedule_eta(1_000, one, 9, 10_000)
    assert n - 1 <= m <= n


def test_goal_plan_eta_is_where_its_own_path_reaches_the_target(db_session, stub_market):
    """The row's ETA used to be the forecast from today's wealth; a plan the
    actual has fallen behind reaches the target earlier than that."""
    from datetime import datetime, time

    from app.services.goal import _crossing_month, _offsets, schedule_eta
    set_goal(db_session, target=750_000, monthly=900, ret=10)
    db_session.add(CashFlow(date=date(2026, 2, 5), amount=412.30, currency="USD", notes=""))
    db_session.commit()
    plan = build_goal(db_session, "USD", record=True)["plan"]
    assert plan["anchored_on"] == "2026-02-05" and plan["wealth"] == pytest.approx(412.30)
    eta = schedule_eta(
        412.30, _offsets([(date(2026, 2, 5), 900.0)], datetime.combine(date(2026, 2, 5), time(0, 0))),
        10, 750_000,
    )
    assert 255 < eta < 256  # ~21 years from February 2026
    assert plan["eta_date"] == _crossing_month(date(2026, 2, 5), eta) == "2047-05"
    assert plan["eta_months"] == 256
    assert plan["schedule"] == [{"from": "2026-02-05", "monthly": 900.0}]


def test_goal_contribution_steps_shape_the_plan_and_its_row(db_session, stub_market):
    from app.models import GoalPlan
    from app.services.goal import DAYS_PER_MONTH
    set_goal(db_session, target=100_000, monthly=1_000, ret=0)
    start = _month_start(6)
    change = _month_start(2)
    db_session.add(CashFlow(date=start, amount=500, currency="USD", notes=""))
    db_session.add(Setting(key="goal_contribution_steps", value=f'[{{"monthly": 500, "until": "{change.isoformat()}"}}]'))
    db_session.commit()

    payload = build_goal(db_session, "USD", record=True)
    assert payload["config"]["schedule"] == [
        {"from": start.isoformat(), "monthly": 500.0}, {"from": change.isoformat(), "monthly": 1_000.0},
    ]
    assert payload["schedule"] == [
        {"from": start.isoformat(), "monthly": 500.0},
        {"from": change.isoformat(), "monthly": 1_000.0},
    ]
    plan = payload["plan"]
    assert plan["contribution"] == 1_000.0 and plan["schedule"] == payload["schedule"]
    row = db_session.get(GoalPlan, plan["id"])
    assert row.schedule == (
        f'[{{"from":"{start.isoformat()}","monthly":500.0}},{{"from":"{change.isoformat()}","monthly":1000.0}}]'
    )
    # The deposits the plan assumed over the completed months: 500 a month
    # until the change, 1,000 since. The start month's 500 came in on the
    # start day, so it is in the start wealth.
    track = payload["track"]
    assert track["planned_deposits"] == pytest.approx(500 * 3 + 1_000 * 2, abs=0.01)
    assert track["planned_now"] == pytest.approx(500 + track["planned_deposits"], abs=0.01)
    # The Contribution plan's window judges each month at its cadence: the
    # last three completed months ran 500 / 500 / 1,000 (the change month
    # onward at 1,000, the month before at 500).
    pt = payload["plan_tracking"]
    assert pt["window_months"] == 3
    assert pt["planned_monthly"] == 1_000.0
    assert pt["window_planned_monthly"] == pytest.approx((500 + 1_000 + 1_000) / 3, abs=0.01)
    assert pt["actual_monthly"] == 0.0
    assert pt["shortfall"] == pytest.approx(2_500.0, abs=0.01)
    assert pt["monthly_gap"] == pytest.approx(pt["window_planned_monthly"])
    assert pt["this_month_planned"] == 1_000.0
    # The track chart's plan line steps too: the point at the change is
    # the 500 path's value there, later points climb faster.
    from app.services.goal import plan_vs_actual
    pts = [p for p in plan_vs_actual(db_session, "USD", "SPY")["points"] if p["plan"] is not None]
    ahead = [p for p in pts if p["actual"] is None]
    assert len(ahead) >= 3
    slopes = [b["plan"] - a["plan"] for a, b in zip(ahead, ahead[1:])]
    assert all(s == pytest.approx(1_000 * DAYS_PER_MONTH / DAYS_PER_MONTH, abs=40) for s in slopes)
    # A changed schedule is a changed plan: the row is replaced.
    db_session.query(Setting).filter_by(key="goal_contribution_steps").update(
        {"value": f'[{{"monthly": 600, "until": "{change.isoformat()}"}}]'}
    )
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    assert payload["plan"]["id"] != plan["id"]
    assert payload["plan"]["schedule"][0]["monthly"] == 600.0
    assert db_session.query(GoalPlan).count() == 1
    # Cleared, the plan is one amount from the start again — still one row.
    db_session.query(Setting).filter_by(key="goal_contribution_steps").update({"value": ""})
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    assert payload["plan"]["schedule"] == [{"from": start.isoformat(), "monthly": 1_000.0}]
    assert db_session.query(GoalPlan).count() == 1


def test_goal_window_prorates_a_mid_month_change_and_the_plans_start(db_session, stub_market):
    from calendar import monthrange

    from app.services.goal import _planned_in_month
    y, m = 2026, 3
    days = monthrange(y, m)[1]
    steps = [(date(2026, 1, 10), 300.0), (date(y, m, 16), 900.0)]
    # March: 15 days at 300, the rest at 900.
    assert _planned_in_month(steps, y, m) == pytest.approx((300 * 15 + 900 * (days - 15)) / days)
    assert _planned_in_month(steps, 2026, 2) == 300.0
    assert _planned_in_month(steps, 2026, 4) == 900.0
    # The start month counts the whole first amount (one monthly transfer,
    # due within the month); the months before it count nothing.
    assert _planned_in_month(steps, 2026, 1) == 300.0
    assert _planned_in_month(steps, 2025, 12) == 0.0
    # A plan started after the flow history began is judged from its start
    # only: the window clamps to the completed months since it.
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    for off in (5, 4, 3, 2, 1):
        db_session.add(CashFlow(date=_month_start(off), amount=100, currency="USD", notes=""))
    db_session.add(Setting(key="goal_plan_start", value=_month_start(1).isoformat()))
    db_session.commit()
    pt = build_goal(db_session, "USD")["plan_tracking"]
    assert pt["window_months"] == 1
    assert pt["on_plan"] is True


def test_goal_reads_a_plan_stored_the_old_way_and_the_first_save_retires_it(db_session, stub_market):
    """A plan as the four older settings stored it: 200 until today, 420 typed as the current amount, 310
    from tomorrow, 420 from October. It reads as the same four steps (the
    one-day step included, so the deploy re-anchors nothing); saved as one
    list it is the same plan, and the split settings are cleared."""
    from app.models import GoalPlan
    from app.routers.goal import GoalConfigIn, ScheduleStepIn, update_goal
    today = date.today()
    tomorrow = today + timedelta(days=1)
    later = date(today.year + 1, 10, 1)
    set_goal(db_session, target=300_000, monthly=420, ret=10)
    db_session.add(CashFlow(date=date(2026, 2, 5), amount=350, currency="USD", notes=""))
    db_session.add(Setting(key="goal_plan_start", value="2026-03-01"))
    db_session.add(Setting(
        key="goal_contribution_steps", value=f'[{{"monthly":200.0,"until":"{today.isoformat()}"}}]',
    ))
    db_session.add(Setting(
        key="goal_contribution_later",
        value=f'[{{"monthly":310.0,"from":"{tomorrow.isoformat()}"}},{{"monthly":420.0,"from":"{later.isoformat()}"}}]',
    ))
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    steps = [
        {"from": "2026-03-01", "monthly": 200.0}, {"from": today.isoformat(), "monthly": 420.0},
        {"from": tomorrow.isoformat(), "monthly": 310.0}, {"from": later.isoformat(), "monthly": 420.0},
    ]
    assert payload["config"]["schedule"] == steps and payload["schedule"] == steps
    assert payload["plan_start"] == "2026-03-01"
    assert payload["assumed_monthly_contribution"] == 420.0  # the one-day step, in force today
    row_id = payload["plan"]["id"]
    as_in = lambda rows: [ScheduleStepIn(monthly=r["monthly"], **{"from": r["from"]}) for r in rows]  # noqa: E731
    out = update_goal(GoalConfigIn(schedule=as_in(steps)), db_session)
    assert out["plan"]["id"] == row_id and out["schedule"] == steps
    assert db_session.query(GoalPlan).count() == 1
    for key in ("goal_plan_start", "goal_contribution_steps", "goal_monthly_contribution", "goal_contribution_later"):
        assert (db_session.get(Setting, key).value or "") == ""
    # Dropping the one-day step is a changed plan: a new row, 200 in force
    # today, 310 from tomorrow.
    out = update_goal(GoalConfigIn(schedule=as_in([steps[0], steps[2], steps[3]])), db_session)
    assert out["plan"]["id"] != row_id and out["assumed_monthly_contribution"] == 200.0
    assert out["plan_tracking"]["planned_monthly"] == 200.0
    assert db_session.query(GoalPlan).count() == 1


# ---------- one plan row, and the planned increases (2026-09-14 evening) ----------

def test_goal_keeps_one_plan_row_and_prunes_the_rest(db_session, stub_market):
    from datetime import datetime

    from app.models import GoalPlan
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(2), amount=1_000, currency="USD", notes=""))
    # Two rows from before the one-row rule: an older plan and the current one.
    for contribution in (50.0, 100.0):
        db_session.add(GoalPlan(
            anchored_on=_month_start(2), created_at=datetime(2026, 1, 1), currency="USD",
            wealth=1_000.0, contribution=contribution, expected_return_pct=0.0,
            target_amount=10_000.0, target_date="", plan_source="monthly",
        ))
    db_session.commit()
    # A plain read never writes: both rows stay, the newest is the plan.
    payload = build_goal(db_session, "USD")
    assert payload["plan"]["contribution"] == 100.0 and "plans" not in payload
    assert db_session.query(GoalPlan).count() == 2
    # A recorded read keeps the plan in force and drops the rest.
    payload = build_goal(db_session, "USD", record=True)
    rows = db_session.query(GoalPlan).all()
    assert payload["plan"]["contribution"] == 100.0
    assert len(rows) == 1 and rows[0].contribution == 100.0


def test_goal_later_steps_lift_the_projection_the_eta_and_the_plans_path(db_session, stub_market):
    from app.services.goal import amount_in_force
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    start = _month_start(1)
    bump = _month_start(-3)  # the first of the month three months ahead
    db_session.add(CashFlow(date=start, amount=1_000, currency="USD", notes=""))
    db_session.add(Setting(key="goal_contribution_later", value=f'[{{"monthly": 400, "from": "{bump.isoformat()}"}}]'))
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    assert payload["config"]["schedule"] == [
        {"from": start.isoformat(), "monthly": 100.0}, {"from": bump.isoformat(), "monthly": 400.0},
    ]
    steps = [{"from": start.isoformat(), "monthly": 100.0}, {"from": bump.isoformat(), "monthly": 400.0}]
    assert payload["schedule"] == steps and payload["plan"]["schedule"] == steps
    # Today the plan is still 100 a month — the checks and the digest read that.
    assert payload["assumed_monthly_contribution"] == 100.0
    assert payload["plan_tracking"]["planned_monthly"] == 100.0
    assert payload["plan"]["contribution"] == 100.0
    sched = [(start, 100.0), (bump, 400.0)]
    assert amount_in_force(sched, date.today()) == 100.0
    assert amount_in_force(sched, bump) == 400.0
    assert amount_in_force(sched, date(2020, 1, 1)) == 100.0
    # The projection climbs 100 a month until the bump month (its third
    # entry — the first is next month), 400 a month from it, at 0% return.
    exp = [p["expected"] for p in payload["projections"]]
    assert exp[:4] == pytest.approx([1_100.0, 1_200.0, 1_600.0, 2_000.0])
    # 1,200 after two months, then (10,000 - 1,200) / 400 = 22 more.
    assert payload["eta"]["expected"]["months"] == 24
    # The plan's own path reaches the target far sooner than 100 a month would (90 months).
    assert payload["plan"]["eta_months"] < 30


def test_goal_required_amount_with_a_later_step_lands_on_the_date(db_session, stub_market):
    import json
    import math

    from app.services.goal import required_monthly, required_monthly_schedule
    today = date.today()
    bump = _month_start(-6)  # 800 a month from six months ahead
    later = [{"monthly": 800.0, "from": bump}]
    need = required_monthly_schedule(1_000, 20_000, 6, 24, today, later)
    plain = required_monthly(1_000, 20_000, 6, 24)
    # A later step above the level amount lowers what the months before it need;
    # one below it raises them (the later months carry less).
    assert 0 < need < plain
    assert required_monthly_schedule(1_000, 20_000, 6, 24, today, [{"monthly": 100.0, "from": bump}]) > plain
    # A later step equal to the level amount changes nothing; none is the closed form itself.
    assert required_monthly_schedule(1_000, 20_000, 6, 24, today, [{"monthly": plain, "from": bump}]) == pytest.approx(plain, rel=1e-9)
    assert required_monthly_schedule(1_000, 20_000, 6, 24, today, []) == pytest.approx(plain, rel=1e-9)
    # A later step that gets there by itself needs nothing before it.
    assert required_monthly_schedule(1_000, 20_000, 6, 24, today, [{"monthly": 5_000.0, "from": bump}]) == 0.0
    # Through the page: the required amount, and the expected curve lands on the date.
    set_goal(db_session, target=20_000, ret=6)
    db_session.add(Setting(key="goal_target_date", value=_month_start(-24).strftime("%Y-%m")))
    db_session.add(Setting(key="goal_contribution_later", value=json.dumps([{"monthly": 800, "from": bump.isoformat()}])))
    db_session.add(CashFlow(date=today, amount=1_000, currency="USD", notes=""))
    db_session.commit()
    payload = build_goal(db_session, "USD")
    assert payload["required"]["months"] == 24
    assert payload["required"]["monthly"] == pytest.approx(math.ceil(round(need * 100, 6)) / 100)
    assert payload["plan_source"] == "target_date"
    exp = [p["expected"] for p in payload["projections"]]
    assert exp[22] < 20_000 <= exp[23] + 0.01
    assert payload["eta"]["expected"]["months"] == 24


def test_goal_later_step_already_begun_is_the_amount_in_force(db_session, stub_market):
    set_goal(db_session, target=10_000, monthly=100, ret=0)
    db_session.add(CashFlow(date=_month_start(3), amount=500, currency="USD", notes=""))
    # An increase whose day came last month: the plan is 250 now, whatever the field says.
    db_session.add(Setting(key="goal_contribution_later", value=f'[{{"monthly": 250, "from": "{_month_start(1).isoformat()}"}}]'))
    db_session.commit()
    payload = build_goal(db_session, "USD", record=True)
    pt = payload["plan_tracking"]
    assert pt["planned_monthly"] == 250.0 and pt["this_month_planned"] == 250.0
    assert payload["plan"]["contribution"] == 250.0
    assert payload["assumed_monthly_contribution"] == 250.0
    # The window judged last month at 250 and the two before at 100.
    assert pt["window_months"] == 3
    assert pt["window_planned_monthly"] == pytest.approx((100 + 100 + 250) / 3, abs=0.01)


def test_goal_schedule_rolls_with_time(db_session, stub_market):
    """A step whose day has come is simply the amount in force — no "later"
    row to retype; the same rows save again unchanged (the three-part form
    refused a planned increase dated yesterday)."""
    from app.routers.goal import GoalConfigIn, ScheduleStepIn, update_goal
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    set_goal(db_session, target=10_000, ret=0)
    db_session.add(CashFlow(date=_month_start(3), amount=500, currency="USD", notes=""))
    db_session.commit()
    rows = [
        ScheduleStepIn(monthly=100, **{"from": _month_start(3).isoformat()}),
        ScheduleStepIn(monthly=250, **{"from": yesterday}),
    ]
    out = update_goal(GoalConfigIn(schedule=rows), db_session)
    assert out["assumed_monthly_contribution"] == 250.0
    assert out["plan_tracking"]["planned_monthly"] == 250.0
    assert out["plan"]["contribution"] == 250.0
    row_id = out["plan"]["id"]
    again = update_goal(GoalConfigIn(schedule=rows), db_session)
    assert again["plan"]["id"] == row_id
    assert again["config"]["schedule"] == out["config"]["schedule"]
    # The day a step comes is not a changed plan (2026-09-16): a row anchored
    # while 100 was in force stays the row, and reports 250 as in force now.
    from app.models import GoalPlan
    db_session.get(GoalPlan, row_id).contribution = 100.0
    db_session.commit()
    again = build_goal(db_session, "USD", record=True)
    assert again["plan"]["id"] == row_id and again["plan"]["contribution"] == 250.0
    assert db_session.query(GoalPlan).count() == 1


def test_goal_pace_is_relative_to_the_plan(db_session, stub_market):
    """500 a month for eight completed months,
    deposited a shade above it, the plan stepping up to 1,000 from tomorrow.
    The flat average pace (520) against the 1,000 ahead read 68 months late
    under a plan on track; relative to the plan the pace is 104% of it —
    the curve, the timeline and the milestone run the schedule at that
    ratio, and the figure shown is today's cadence at it."""
    from app.routers.goal import GoalConfigIn, ScheduleStepIn, update_goal
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    set_goal(db_session, target=100_000, ret=0)
    for off in range(8, 0, -1):
        db_session.add(CashFlow(date=_month_start(off), amount=520, currency="USD", notes=""))
    db_session.commit()
    out = update_goal(
        GoalConfigIn(schedule=[
            ScheduleStepIn(monthly=500, **{"from": _month_start(8).isoformat()}),
            ScheduleStepIn(monthly=1_000, **{"from": tomorrow}),
        ]),
        db_session,
    )
    assert out["cash_flows"]["avg_monthly_net"] == pytest.approx(520.0)
    assert out["pace"] == {"monthly": 520.0, "ratio": 1.04}  # 500 in force today x 1.04
    pt = out["plan_tracking"]
    assert pt["pace_ratio"] == pytest.approx(1.04) and pt["pace_monthly"] == pytest.approx(520.0)
    # The pace curve climbs 1,040 a month once the 1,000 step is in —
    # above the plan's 1,000, not the flat 520.
    pr = out["projections"]
    assert pr[1]["pace"] - pr[0]["pace"] == pytest.approx(1_040.0)
    assert pr[1]["expected"] - pr[0]["expected"] == pytest.approx(1_000.0)
    # Ahead of plan reads ahead: the pace ETA is no later than the plan's.
    assert pt["slip_months"] <= 0
    assert out["milestone"]["pace_ratio"] == pytest.approx(1.04)
    assert out["milestone"]["eta_pace"]["months"] <= out["milestone"]["eta_plan"]["months"]
    # A flat plan from the first deposit is the average pace itself (the
    # other tests' numbers): 520 a month, ratio 1.04 of the 500.
    out = update_goal(GoalConfigIn(schedule=[ScheduleStepIn(monthly=500, **{"from": _month_start(8).isoformat()})]), db_session)
    assert out["pace"]["monthly"] == pytest.approx(out["cash_flows"]["avg_monthly_net"])
    assert out["projections"][1]["pace"] - out["projections"][0]["pace"] == pytest.approx(520.0)


def test_goal_date_mode_computes_the_step_in_force(db_session, stub_market):
    """With a target date the schedule's step in force today is what the
    date needs (the planned increases fixed); the typed amount waits for
    the date to be cleared. A date with no steps is one step from the
    first deposit."""
    from app.routers.goal import GoalConfigIn, ScheduleStepIn, update_goal
    from app.services.goal import required_monthly_schedule
    today = date.today()
    ym = f"{today.year + 2:04d}-{today.month:02d}"  # 24 months out
    bump = _month_start(-6)
    set_goal(db_session, target=20_000, ret=6)
    db_session.add(CashFlow(date=_month_start(2), amount=1_000, currency="USD", notes=""))
    db_session.commit()
    out = update_goal(
        GoalConfigIn(target_date=ym, schedule=[
            ScheduleStepIn(monthly=100, **{"from": _month_start(2).isoformat()}),
            ScheduleStepIn(monthly=800, **{"from": bump.isoformat()}),
        ]),
        db_session,
    )
    need = required_monthly_schedule(
        out["total_wealth"], 20_000, 6, 24, today, [{"monthly": 800.0, "from": bump}],
    )
    assert out["plan_source"] == "target_date"
    assert out["required"]["monthly"] == pytest.approx(need, abs=0.01)
    assert out["config"]["schedule"][0]["monthly"] == 100.0  # typed, kept
    assert out["schedule"][0]["monthly"] == out["required"]["monthly"]  # in force: computed
    assert out["schedule"][1] == {"from": bump.isoformat(), "monthly": 800.0}
    assert out["assumed_monthly_contribution"] == out["required"]["monthly"]
    assert out["eta"]["expected"]["months"] == 24
    # The date cleared, the typed amount is the plan again.
    out = update_goal(GoalConfigIn(target_date=None), db_session)
    assert out["plan_source"] == "monthly" and out["schedule"][0]["monthly"] == 100.0
    # A date with no steps: one step from the first deposit at what it needs.
    out = update_goal(GoalConfigIn(target_date=ym, schedule=[]), db_session)
    assert out["schedule"] == [{"from": _month_start(2).isoformat(), "monthly": out["required"]["monthly"]}]
