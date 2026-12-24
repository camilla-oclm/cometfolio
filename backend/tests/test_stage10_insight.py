"""Stage 10: What moved it (E3) and the deposit split (E6). Generic tickers
only, everything offline (prices stubbed)."""
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Theme, TickerTheme, Transaction, TxType
from app.services import deposit_split
from app.services import portfolio as engine

client = TestClient(app)
IDX4 = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"])


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def moves(report):
    return {r["ticker"]: r["contribution_pp"] for r in report["contributions"]}


# ------------------------------------------------------------------ E3

def test_contributions_add_up_to_twr_with_a_mid_period_deposit(stub_market):
    """Plain weight x return sums overshoot once money lands mid-period:
    AAA doubles after a 3x top-up, so it alone is the whole +100%."""
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, 100.0, 100.0, 200.0], "SPY": [400.0] * 4}, index=IDX4
    )
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("AAA", TxType.BUY, date(2026, 1, 7), 3, 100.0, id=2),
    ]
    rep = engine.build_contribution(txs, since=None)
    assert rep["twr_pct"] == pytest.approx(100.0, abs=0.01)
    assert moves(rep)["AAA"] == pytest.approx(100.0, abs=0.01)
    assert rep["sum_pp"] == pytest.approx(rep["twr_pct"], abs=0.01)


def test_two_names_sum_to_the_return(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, 105.0, 110.0, 120.0], "BBB": [50.0, 49.0, 48.0, 45.0],
         "SPY": [400.0] * 4}, index=IDX4,
    )
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("BBB", TxType.BUY, date(2026, 1, 5), 2, 50.0, id=2),
    ]
    rep = engine.build_contribution(txs)
    # AAA +20 of 200 = +10pp, BBB -10 of 200 = -5pp, total +5%.
    assert moves(rep) == pytest.approx({"AAA": 10.0, "BBB": -5.0}, abs=0.01)
    assert rep["twr_pct"] == pytest.approx(5.0, abs=0.01)
    assert [r["ticker"] for r in rep["contributions"]] == ["AAA", "BBB"]  # gains first


def test_dividend_is_credited_to_the_ticker_that_paid_it(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0] * 4, "BBB": [100.0] * 4, "SPY": [400.0] * 4}, index=IDX4
    )
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("BBB", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=2),
        tx("AAA", TxType.DIVIDEND, date(2026, 1, 7), price=10.0, id=3),
    ]
    rep = engine.build_contribution(txs)
    # 10 on 200 = +5%, all of it AAA's.
    assert moves(rep).get("AAA") == pytest.approx(5.0, abs=0.01)
    assert "BBB" not in moves(rep)
    assert rep["twr_pct"] == pytest.approx(5.0, abs=0.01)
    assert rep["sum_pp"] == pytest.approx(5.0, abs=0.01)


def test_position_closed_in_the_period_still_counts(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, 110.0, 120.0, 120.0], "BBB": [50.0] * 4, "SPY": [400.0] * 4},
        index=IDX4,
    )
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("BBB", TxType.BUY, date(2026, 1, 5), 2, 50.0, id=2),
        tx("AAA", TxType.SELL, date(2026, 1, 7), 1, 120.0, id=3),  # exits at 120
    ]
    rep = engine.build_contribution(txs)
    # +5pp while held, +5pp on the exit day (sold above the prior close);
    # BBB never moved.
    assert moves(rep) == pytest.approx({"AAA": 10.0}, abs=0.01)
    assert rep["twr_pct"] == pytest.approx(10.0, abs=0.01)
    assert rep["sum_pp"] == pytest.approx(rep["twr_pct"], abs=0.01)


def test_unpriced_ticker_is_outside_the_return_and_listed(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, 110.0, 120.0, 130.0], "SPY": [400.0] * 4}, index=IDX4
    )
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("ZZZ", TxType.BUY, date(2026, 1, 5), 5, 10.0, id=2),  # no price history
    ]
    rep = engine.build_contribution(txs)
    assert rep["unpriced"] == ["ZZZ"]
    assert "ZZZ" not in moves(rep)
    assert rep["twr_pct"] == pytest.approx(30.0, abs=0.01)


def test_anchor_is_the_first_day_on_or_after_the_cutoff_and_not_in_the_window(stub_market):
    """The chart rebases on its first point in the window, so its return runs
    from that point's close: a cutoff of Jan 6 measures Jan 6 -> Jan 8."""
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, 150.0, 165.0, 198.0], "SPY": [400.0] * 4}, index=IDX4
    )
    txs = [tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1)]
    rep = engine.build_contribution(txs, since=date(2026, 1, 6))
    assert rep["anchor"] == date(2026, 1, 6)
    assert rep["as_of"] == date(2026, 1, 8)
    assert rep["twr_pct"] == pytest.approx(32.0, abs=0.01)   # 150 -> 198
    assert moves(rep)["AAA"] == pytest.approx(32.0, abs=0.01)
    # A cutoff on a weekend-style gap lands on the next priced day.
    assert engine.build_contribution(txs, since=date(2026, 1, 4))["anchor"] == date(2026, 1, 5)


def test_book_with_no_history_and_a_window_with_no_days_are_empty(stub_market):
    empty = engine.build_contribution([])
    assert empty["contributions"] == [] and empty["twr_pct"] is None
    stub_market["closes"] = pd.DataFrame({"AAA": [100.0] * 4, "SPY": [400.0] * 4}, index=IDX4)
    txs = [tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1)]
    future = engine.build_contribution(txs, since=date(2026, 2, 1))
    assert future["anchor"] is None and future["contributions"] == []
    flat = engine.build_contribution(txs)  # prices never move: nothing moved
    assert flat["contributions"] == [] and flat["twr_pct"] == 0.0


def test_the_share_card_still_leaves_dividends_out_of_sector_moves(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0] * 4, "SPY": [400.0] * 4}, index=IDX4
    )
    stub_market["info"] = {"AAA": {"sector": "Technology"}}
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, id=1),
        tx("AAA", TxType.DIVIDEND, date(2026, 1, 7), price=10.0, id=2),
    ]
    card = engine.build_share_card(txs, period="max")
    assert card.twr_pct == pytest.approx(10.0, abs=0.01)
    assert {s.name: s.move_pp for s in card.sectors}["Technology"] == pytest.approx(0.0, abs=0.01)


def test_flows_helper_keeps_its_three_results_and_adds_dividends_per_ticker(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0] * 4, "BBB": [100.0] * 4, "SPY": [400.0] * 4}, index=IDX4
    )
    txs = [
        tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0, fees=1.0, id=1),
        tx("AAA", TxType.DIVIDEND, date(2026, 1, 7), price=3.0, id=2),
        tx("BBB", TxType.DIVIDEND, date(2026, 1, 7), price=4.0, id=3),
    ]
    frame = engine._market_frame(
        [t for t in txs if t.type != TxType.DIVIDEND], "SPY", "USD", with_cost=False
    )
    flows, divs, fees = engine._daily_flows(txs, frame)
    assert float(divs.sum()) == pytest.approx(3.0)   # BBB is unpriced here: no frame column
    _, _, _, divs_by = engine._daily_flows_detailed(txs, frame)
    assert float(divs_by["AAA"].sum()) == pytest.approx(3.0)
    assert float(fees.sum()) == pytest.approx(1.0)


# --- the same window as the Dashboard chart

def _chart_window_return(points, cut):
    """chartWindow.ts windowPerformance: the points dated on or after the
    cutoff, rebased on the first; the return is last / first - 1."""
    win = [p for p in points if cut is None or p["date"] >= cut]
    return (win[-1]["portfolio"] / win[0]["portfolio"] - 1.0) * 100.0


def test_panel_total_equals_the_chart_return_for_every_pill(stub_market):
    today = datetime.now(timezone.utc).date()
    idx = pd.bdate_range(today - timedelta(days=430), today)
    rng = np.random.default_rng(7)
    n = len(idx)
    closes = pd.DataFrame(
        {
            "AAA": 100 * np.cumprod(1 + rng.normal(0.001, 0.015, n)),
            "BBB": 50 * np.cumprod(1 + rng.normal(0.0005, 0.02, n)),
            "CCC": 20 * np.cumprod(1 + rng.normal(0.0, 0.02, n)),
            "SPY": 400 * np.cumprod(1 + rng.normal(0.0005, 0.008, n)),
        },
        index=idx,
    )
    stub_market["closes"] = closes
    add(
        tx("AAA", TxType.BUY, idx[3].date(), 10, 100.0),
        tx("BBB", TxType.BUY, idx[60].date(), 40, 50.0, fees=2.0),     # deposit mid-history
        tx("AAA", TxType.BUY, idx[200].date(), 5, 120.0),               # another deposit
        tx("AAA", TxType.DIVIDEND, idx[250].date(), price=12.0),
        tx("CCC", TxType.BUY, idx[260].date(), 30, 20.0),
        tx("BBB", TxType.SELL, idx[300].date(), 15, 55.0, fees=1.0),    # partial exit
        tx("CCC", TxType.SELL, idx[n - 15].date(), 30, 21.0),           # closed in the window
    )
    points = client.get("/api/portfolio/performance").json()
    assert len(points) > 300
    for label, days in [("1mo", 30), ("3mo", 91), ("6mo", 182), ("1y", 365), ("all", None)]:
        cut = None if days is None else (today - timedelta(days=days)).isoformat()
        chart = _chart_window_return(points, cut)
        url = f"/api/portfolio/contribution?period={label}"
        sent = client.get(url + (f"&since={cut}" if cut else "")).json()
        fell_back = client.get(url).json()   # the server's own rule gives the same window
        for rep in (sent, fell_back):
            assert rep["twr_pct"] == pytest.approx(chart, abs=0.02), label
            assert rep["sum_pp"] == pytest.approx(chart, abs=0.03), label
            assert sum(r["contribution_pp"] for r in rep["contributions"]) == pytest.approx(
                rep["twr_pct"], abs=0.03
            ), label
        assert sent == fell_back
    # A wide window and a narrow one genuinely differ (the check isn't vacuous).
    wide = client.get("/api/portfolio/contribution?period=all").json()
    narrow = client.get("/api/portfolio/contribution?period=1mo").json()
    assert wide["twr_pct"] != narrow["twr_pct"]
    assert wide["anchor"] < narrow["anchor"]


def test_contribution_endpoint_since_wins_and_bad_period_is_refused(stub_market):
    stub_market["closes"] = pd.DataFrame(
        {"AAA": [100.0, 150.0, 165.0, 198.0], "SPY": [400.0] * 4}, index=IDX4
    )
    add(tx("AAA", TxType.BUY, date(2026, 1, 5), 1, 100.0))
    r = client.get("/api/portfolio/contribution?period=1mo&since=2026-01-06")
    assert r.status_code == 200
    assert r.json()["anchor"] == "2026-01-06"
    assert client.get("/api/portfolio/contribution?period=2w").status_code == 422
    assert client.get("/api/portfolio/contribution?since=nope").status_code == 422
    assert client.get("/api/portfolio/contribution").status_code == 200  # defaults to 1mo


def test_contribution_endpoint_on_an_empty_book():
    r = client.get("/api/portfolio/contribution?period=all")
    assert r.status_code == 200
    body = r.json()
    assert body["contributions"] == [] and body["twr_pct"] is None


# ------------------------------------------------------------------ E6

def test_water_fill_levels_the_gaps():
    # Gaps 260 and 140, 200 to give: the bigger gap takes 120 to meet the
    # smaller, then they share the last 80 evenly.
    assert deposit_split.water_fill([260.0, 140.0], 200.0) == pytest.approx([160.0, 40.0])
    # Not enough to reach the second gap: it all goes to the furthest below.
    assert deposit_split.water_fill([260.0, 140.0], 100.0) == pytest.approx([100.0, 0.0])
    # More money than room: everyone to their cap, never past it.
    assert deposit_split.water_fill([260.0, 140.0], 1000.0) == pytest.approx([260.0, 140.0])
    # Full (zero or negative gap) themes get nothing.
    assert deposit_split.water_fill([-5.0, 0.0, 50.0], 30.0) == pytest.approx([0.0, 0.0, 30.0])
    assert deposit_split.water_fill([], 10.0) == []


def theme(name, cap, *tickers, color=0):
    with SessionLocal() as db:
        t = Theme(name=name, cap_pct=cap, color=color)
        db.add(t)
        db.flush()
        for k in tickers:
            db.add(TickerTheme(ticker=k, theme_id=t.id))
        db.commit()


def book(stub_market, **values):
    """Buy 1 share of each ticker at its value, quoted at that value."""
    stub_market["quotes"] = {k: {"price": v, "prev_close": v} for k, v in values.items()}
    add(*[tx(k, TxType.BUY, date(2026, 1, 5), 1, v) for k, v in values.items()])


def split(amount):
    r = client.get(f"/api/portfolio/deposit-split?amount={amount}")
    assert r.status_code == 200, r.text
    return r.json()


def by_name(body):
    return {t["name"]: t for t in body["themes"]}


def test_two_themes_below_cap_level_out(stub_market):
    book(stub_market, AAA=100.0, BBB=100.0, CCC=800.0)
    theme("Alpha", 30.0, "AAA")
    theme("Beta", 20.0, "BBB")
    body = split(200)
    t = by_name(body)
    assert t["Alpha"]["amount"] == pytest.approx(160.0)
    assert t["Beta"]["amount"] == pytest.approx(40.0)
    assert body["leftover"] == 0
    assert body["total_before"] == 1000 and body["total_after"] == 1200
    assert t["Alpha"]["before_pct"] == 10.0
    assert t["Alpha"]["after_pct"] == pytest.approx(260 / 1200 * 100, abs=0.01)
    # Gaps to the cap end equal: 360-260 and 240-140.
    assert (30 / 100 * 1200 - 260) == pytest.approx(20 / 100 * 1200 - 140)
    # The amounts add up to the deposit; the one furthest below leads the list.
    assert sum(x["amount"] for x in body["themes"]) == pytest.approx(200.0)
    assert body["themes"][0]["name"] == "Alpha"
    assert body["has_caps"] is True


def test_a_full_theme_gets_nothing_and_leftover_is_reported(stub_market):
    book(stub_market, AAA=100.0, BBB=100.0, CCC=800.0)
    theme("Alpha", 30.0, "AAA")
    theme("Beta", 20.0, "BBB")
    theme("Gamma", 5.0, "CCC")          # 80% held against a 5% cap: full
    body = split(1000)
    t = by_name(body)
    assert t["Gamma"]["amount"] == 0
    # Room at T+A = 2000: Alpha 600-100, Beta 400-100.
    assert t["Alpha"]["amount"] == pytest.approx(500.0)
    assert t["Beta"]["amount"] == pytest.approx(300.0)
    assert body["leftover"] == pytest.approx(200.0)
    assert t["Alpha"]["after_pct"] == pytest.approx(30.0)
    assert t["Beta"]["after_pct"] == pytest.approx(20.0)


def test_no_caps_means_nothing_is_split(stub_market):
    book(stub_market, AAA=100.0, BBB=100.0)
    theme("Alpha", None, "AAA")
    body = split(500)
    assert body["has_caps"] is False
    assert body["leftover"] == pytest.approx(500.0)
    assert all(x["amount"] == 0 for x in body["themes"])
    # No themes at all is the same message.
    with SessionLocal() as db:
        db.query(TickerTheme).delete()
        db.query(Theme).delete()
        db.commit()
    again = split(500)
    assert again["has_caps"] is False and again["themes"] == []


def test_a_capped_theme_with_no_held_names_still_gets_its_share(stub_market):
    book(stub_market, AAA=1000.0)
    theme("Empty", 10.0, "ZZZ")
    body = split(500)
    t = by_name(body)["Empty"]
    assert t["names"] == []
    assert t["amount"] == pytest.approx(150.0)     # 10% of 1500, to the cap
    assert t["after_pct"] == pytest.approx(10.0)
    assert body["leftover"] == pytest.approx(350.0)


def test_before_weights_and_names_are_the_risk_pages(stub_market):
    book(stub_market, AAA=137.0, BBB=211.0, CCC=419.0, DDD=64.0)
    theme("Alpha", 25.0, "AAA", "CCC")
    theme("Beta", 30.0, "BBB")
    theme("Loose", None, "DDD")
    risk = client.get("/api/portfolio/risk").json()
    body = split(250)
    risk_by = {t["name"]: t for t in risk["themes"]}
    for name, t in by_name(body).items():
        assert t["before_pct"] == risk_by[name]["pct"]
        assert [n["ticker"] for n in t["names"]] == risk_by[name]["tickers"]
    weights = {w["ticker"]: w["weight_pct"] for w in risk["weights"]}
    for t in body["themes"]:
        for n in t["names"]:
            assert n["weight_pct"] == weights[n["ticker"]]
    # Unthemed holdings stay in the denominator; uncapped themes get nothing.
    assert body["total_before"] == pytest.approx(137 + 211 + 419 + 64)
    assert by_name(body)["Loose"]["amount"] == 0


def test_cents_add_up_to_the_deposit(stub_market):
    book(stub_market, AAA=0.01, BBB=0.01, CCC=0.01)
    theme("A", 60.0, "AAA")
    theme("B", 60.0, "BBB")
    theme("C", 60.0, "CCC")
    body = split(100)
    assert body["leftover"] == 0
    assert round(sum(t["amount"] for t in body["themes"]), 2) == 100.0


def test_deposit_amount_is_validated(stub_market):
    for bad in ("0", "-5", "1e12", "nan", "inf", "abc"):
        assert client.get(f"/api/portfolio/deposit-split?amount={bad}").status_code == 422, bad
    assert client.get("/api/portfolio/deposit-split").status_code == 422
    assert client.get("/api/portfolio/deposit-split?amount=0.01").status_code == 200
