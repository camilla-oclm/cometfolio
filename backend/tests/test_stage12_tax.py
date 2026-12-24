"""Stage 12, E2: the yearly tax summary (GET /api/portfolio/tax).

Average cost and first-in-first-out in a tax currency, at each
transaction's own date's rate from the stored FX closes; dividends,
interest and rewards, fees, totals and a CSV. Every read here is offline.
The numbers in the comments are worked by hand."""
import csv
import io
from datetime import date, timedelta

import pytest
import yfinance as yf
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import CashFlow, PriceBar, Setting, SplitEvent, TickerMeta, Transaction, TxType
from app.services import corporate_actions, market_data, price_store
from app.services import tax as tax_service
from app.services import tax_lots

client = TestClient(app)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Nothing on the Tax page may reach Yahoo: rates come from the store."""
    def boom(*a, **k):
        raise AssertionError("the network was reached")

    monkeypatch.setattr(yf, "download", boom)
    monkeypatch.setattr(yf, "Ticker", boom)
    monkeypatch.setattr(market_data, "fetch_daily_bars", boom)
    monkeypatch.setattr(market_data, "fetch_actions", boom)
    monkeypatch.setattr(market_data, "get_quotes", boom)
    monkeypatch.setattr(market_data, "get_info", boom)
    monkeypatch.setattr(market_data, "get_close_series", boom)
    monkeypatch.setattr(price_store, "get_closes", boom)


# ---------- helpers ----------


def add(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
        return [getattr(r, "id", None) for r in rows]


def tx(ticker, kind, when, qty=0.0, price=0.0, fees=0.0, notes=""):
    return add(Transaction(ticker=ticker, type=kind, date=when, quantity=qty, price=price,
                           fees=fees, notes=notes))[0]


def buy(ticker, when, qty, price, fees=0.0):
    return tx(ticker, TxType.BUY, when, qty, price, fees)


def rsu(ticker, when, qty, price, fees=0.0):
    return tx(ticker, TxType.RSU, when, qty, price, fees)


def sell(ticker, when, qty, price, fees=0.0):
    return tx(ticker, TxType.SELL, when, qty, price, fees)


def dividend(ticker, when, amount):
    return tx(ticker, TxType.DIVIDEND, when, 0.0, amount)


def rate(pair, *points):
    """Stored FX closes: (day, close) pairs."""
    add(*[PriceBar(ticker=pair, date=d, close=c) for d, c in points])


def daily_rate(pair, start, end, fn):
    rows = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            rows.append(PriceBar(ticker=pair, date=d, close=fn(d)))
        d += timedelta(days=1)
    add(*rows)


def setting(key, value):
    add(Setting(key=key, value=value))


def report(**params):
    r = client.get("/api/portfolio/tax", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def by_id(rep):
    return {s["transaction_id"]: s for s in rep["sales"]}


D = date  # short


# ---------- 1. the prod check: native figures equal the Transactions list ----------


def test_average_cost_native_gain_equals_the_transactions_list_for_every_sale():
    # Partial sells, fees, an RSU grant, a position closed and reopened, an
    # over-sell (held 5, sold 7) and a sale with nothing held at all, in two
    # currencies. The tax currency is EUR; the base USD.
    daily_rate("USDEUR=X", D(2024, 1, 1), D(2026, 6, 30),
               lambda d: 0.85 + (d.toordinal() % 37) / 1000)
    sells = []
    buy("AAA", D(2024, 2, 1), 10, 50.0, 1.0)
    rsu("AAA", D(2024, 5, 1), 5, 60.0)
    sells.append(sell("AAA", D(2024, 9, 2), 4, 70.0, 1.5))
    buy("AAA", D(2025, 1, 15), 3.5, 55.0, 0.5)
    sells.append(sell("AAA", D(2025, 3, 3), 14.5, 65.0, 2.0))      # closes it
    buy("AAA", D(2025, 6, 2), 8, 40.0, 1.0)                       # reopened
    sells.append(sell("AAA", D(2025, 8, 1), 3, 45.0, 1.0))
    sells.append(sell("AAA", D(2026, 2, 2), 7, 48.0, 1.0))         # held 5: over by 2
    buy("AAA", D(2026, 4, 1), 2, 42.0)
    sells.append(sell("AAA", D(2026, 5, 4), 1, 44.25, 0.3))
    buy("BBB.DE", D(2024, 3, 4), 12, 30.0, 2.0)
    buy("BBB.DE", D(2025, 2, 3), 6, 33.3333, 1.0)
    sells.append(sell("BBB.DE", D(2025, 4, 7), 7, 35.1, 1.25))
    sells.append(sell("BBB.DE", D(2026, 3, 9), 11, 36.7, 1.25))
    nothing = sell("CCC", D(2026, 1, 12), 5, 10.0)                # nothing held at all
    setting("tax_currency", "EUR")

    listed = {t["id"]: t for t in client.get("/api/portfolio/transactions").json()}
    seen = {}
    for year in (2024, 2025, 2026):
        seen.update(by_id(report(year=year, method="average")))
    for sale_id in sells:
        row, shown = seen[sale_id], listed[sale_id]
        assert row["gain"] == shown["realized_pnl"], (sale_id, row, shown)
        # The native figures sit beside the converted ones.
        assert row["currency"] == shown["currency"]
        for key in ("quantity", "quantity_matched", "proceeds", "cost", "gain", "currency",
                    "proceeds_tax", "cost_tax", "gain_tax"):
            assert row[key] is not None, key
    over = seen[sells[3]]
    assert over["unmatched_quantity"] == pytest.approx(listed[sells[3]]["oversold_by"])
    assert "oversold" in over["flags"]
    # Nothing held: the list shows no P&L, the tax row no gain and no cost.
    assert listed[nothing].get("realized_pnl") is None
    assert seen[nothing]["gain"] is None and seen[nothing]["cost"] is None
    assert seen[nothing]["parts"][0]["kind"] == "unmatched"


def test_native_totals_per_currency_add_up_the_native_gains():
    rate("USDEUR=X", (D(2026, 1, 5), 0.9), (D(2026, 3, 2), 0.92))
    buy("AAA", D(2026, 1, 5), 10, 100.0, 1.0)
    buy("BBB.DE", D(2026, 1, 5), 10, 20.0)
    sell("AAA", D(2026, 3, 2), 4, 110.0, 1.0)
    sell("AAA", D(2026, 3, 2), 2, 120.0)
    sell("BBB.DE", D(2026, 3, 2), 5, 22.0)
    rep = report(year=2026, currency="EUR")
    native = {r["currency"]: r for r in rep["native_totals"]}
    for ccy in ("USD", "EUR"):
        rows = [s for s in rep["sales"] if s["currency"] == ccy]
        assert native[ccy]["sales"] == len(rows)
        assert native[ccy]["gain"] == pytest.approx(sum(s["gain"] for s in rows))
        assert native[ccy]["proceeds"] == pytest.approx(sum(s["proceeds"] for s in rows))


def test_both_methods_agree_on_a_position_bought_and_sold_out():
    # Over a whole round trip both methods realize the same native total:
    # what came in minus what went out.
    buy("AAA", D(2026, 1, 5), 10, 100.0, 1.0)
    buy("AAA", D(2026, 2, 2), 5, 130.0, 1.0)
    sell("AAA", D(2026, 3, 2), 6, 120.0, 1.0)
    sell("AAA", D(2026, 4, 1), 9, 125.0, 1.0)
    avg = report(year=2026, method="average", currency="USD")
    fifo = report(year=2026, method="fifo", currency="USD")
    total = 6 * 120 - 1 + 9 * 125 - 1 - (1001 + 651)
    assert sum(s["gain"] for s in avg["sales"]) == pytest.approx(total)
    assert sum(s["gain"] for s in fifo["sales"]) == pytest.approx(total)
    assert avg["totals"]["sales"]["gain"] == pytest.approx(total)
    assert fifo["totals"]["sales"]["gain"] == pytest.approx(total)


# ---------- 2. average cost in the tax currency ----------


def test_average_cost_pool_in_the_tax_currency_at_each_dates_rate():
    rate("USDEUR=X", (D(2026, 1, 5), 0.80), (D(2026, 2, 2), 0.90),
         (D(2026, 3, 2), 0.85), (D(2026, 4, 1), 0.95))
    buy("AAA", D(2026, 1, 5), 10, 100.0, 2.0)    # 1002 USD = 801.60 EUR
    buy("AAA", D(2026, 2, 2), 10, 120.0)         # 1200 USD = 1080.00 EUR
    first = sell("AAA", D(2026, 3, 2), 5, 130.0, 1.0)
    rep = report(year=2026, method="average", currency="EUR")
    s = by_id(rep)[first]
    # Pool: 20 shares, 2202 USD, 1881.60 EUR. A quarter goes.
    assert (s["proceeds"], s["cost"], s["gain"]) == (649.0, 550.5, 98.5)
    assert s["rate"] == 0.85
    assert (s["proceeds_tax"], s["cost_tax"], s["gain_tax"]) == (551.65, 470.4, 81.25)
    assert s["parts"][0]["kind"] == "pool"
    assert s["counted"] is True and s["flags"] == []


def test_average_cost_over_sell_books_no_proceeds_for_shares_not_held():
    rate("USDEUR=X", (D(2026, 1, 5), 0.80), (D(2026, 2, 2), 0.90),
         (D(2026, 3, 2), 0.85), (D(2026, 4, 1), 0.95))
    buy("AAA", D(2026, 1, 5), 10, 100.0, 2.0)
    buy("AAA", D(2026, 2, 2), 10, 120.0)
    sell("AAA", D(2026, 3, 2), 5, 130.0, 1.0)
    over = sell("AAA", D(2026, 4, 1), 20, 140.0, 2.0)   # 15 held
    rep = report(year=2026, method="average", currency="EUR")
    s = by_id(rep)[over]
    assert "oversold" in s["flags"]
    assert s["quantity"] == 20 and s["quantity_matched"] == 15
    # The 15 held: 2098 USD = 1993.10 EUR against 1651.50 USD = 1411.20 EUR.
    assert (s["proceeds"], s["cost"]) == (2098.0, 1651.5)
    assert (s["proceeds_tax"], s["cost_tax"], s["gain_tax"]) == (1993.1, 1411.2, 581.9)
    # The 5 not held: proceeds shown, cost unknown, never zero.
    unmatched = s["parts"][-1]
    assert unmatched["kind"] == "unmatched" and unmatched["quantity"] == 5
    assert unmatched["proceeds"] == 700.0 and unmatched["cost"] is None
    assert unmatched["gain"] is None and unmatched["gain_tax"] is None
    t = rep["totals"]["sales"]
    assert t["proceeds"] == pytest.approx(551.65 + 1993.10)
    assert t["cost"] == pytest.approx(470.40 + 1411.20)
    assert t["gain"] == pytest.approx(81.25 + 581.90)
    assert t["unmatched_count"] == 1 and t["unmatched_proceeds"] == 665.0


# ---------- 3. first in, first out ----------


def fifo_book():
    rate("USDEUR=X", (D(2025, 1, 6), 0.80), (D(2025, 3, 3), 0.90), (D(2025, 6, 2), 0.85),
         (D(2026, 2, 2), 0.96), (D(2026, 5, 4), 1.0))
    a = buy("AAA", D(2025, 1, 6), 10, 100.0, 2.0)     # lot A: 1002 USD, 801.60 EUR
    b = rsu("AAA", D(2025, 3, 3), 4, 110.0)           # lot B: vest price, 440, 396.00
    c = buy("AAA", D(2025, 6, 2), 6, 120.0, 1.2)      # lot C: 721.20, 613.02
    s1 = sell("AAA", D(2026, 2, 2), 12, 130.0, 3.0)   # A + half of B
    s2 = sell("AAA", D(2026, 5, 4), 10, 90.0, 1.0)    # rest of B + C, 2 not held
    return a, b, c, s1, s2


def test_fifo_takes_the_oldest_lots_first_one_part_per_lot():
    a, b, c, s1, _ = fifo_book()
    rep = report(year=2026, method="fifo", currency="EUR")
    s = by_id(rep)[s1]
    assert s["lots"] == 2 and len(s["parts"]) == 2
    pa, pb = s["parts"]
    # The sell fee comes off the proceeds, shared by quantity: 1557 = 1297.50 + 259.50.
    assert (pa["lot_id"], pa["source"], pa["quantity"]) == (a, "BUY", 10)
    assert (pa["proceeds"], pa["cost"], pa["gain"]) == (1297.5, 1002.0, 295.5)
    assert (pa["proceeds_tax"], pa["cost_tax"], pa["gain_tax"]) == (1245.6, 801.6, 444.0)
    assert pa["rate_buy"] == 0.8 and pa["acquired"] == "2025-01-06"
    # The RSU lot at its vest price (no cash paid, the vest price is the cost).
    assert (pb["lot_id"], pb["source"], pb["quantity"]) == (b, "RSU", 2)
    assert (pb["proceeds"], pb["cost"], pb["gain"]) == (259.5, 220.0, 39.5)
    assert (pb["proceeds_tax"], pb["cost_tax"], pb["gain_tax"]) == (249.12, 198.0, 51.12)
    assert (s["proceeds"], s["cost"], s["gain"]) == (1557.0, 1222.0, 335.0)
    assert (s["proceeds_tax"], s["cost_tax"], s["gain_tax"]) == (1494.72, 999.6, 495.12)


def test_fifo_shares_without_a_lot_have_an_unknown_cost_never_zero():
    _, b, c, _, s2 = fifo_book()
    rep = report(year=2026, method="fifo", currency="EUR")
    s = by_id(rep)[s2]
    kinds = [(p["kind"], p["lot_id"], p["quantity"]) for p in s["parts"]]
    assert kinds == [("lot", b, 2), ("lot", c, 6), ("unmatched", None, 2)]
    # 8 held: 719 USD after the fee, by quantity 179.75 + 539.25.
    assert [p["proceeds"] for p in s["parts"][:2]] == [179.75, 539.25]
    assert [p["cost"] for p in s["parts"][:2]] == [220.0, 721.2]
    unmatched = s["parts"][2]
    assert unmatched["proceeds"] == 180.0
    assert unmatched["cost"] is None and unmatched["cost_tax"] is None
    assert "oversold" in s["flags"] and s["unmatched_quantity"] == 2
    assert s["cost"] == 941.2  # the lots only
    t = rep["totals"]["sales"]
    assert t["unmatched_count"] == 1 and t["unmatched_proceeds"] == 180.0


def test_fifo_lot_parts_add_up_to_the_sales_own_rounded_proceeds():
    rate("USDEUR=X", (D(2026, 1, 5), 0.9), (D(2026, 2, 2), 0.9137))
    for d in (D(2026, 1, 5), D(2026, 1, 6), D(2026, 1, 7)):
        buy("AAA", d, 1, 10.0)
    s = sell("AAA", D(2026, 2, 2), 3, 10.01, 0.01)      # 30.02: thirds of 10.006…
    row = by_id(report(year=2026, method="fifo", currency="EUR"))[s]
    assert sum(p["proceeds"] for p in row["parts"]) == pytest.approx(30.02)
    assert row["proceeds"] == 30.02
    assert row["proceeds_tax"] == round(30.02 * 0.9137, 2)
    assert sum(p["proceeds_tax"] for p in row["parts"]) == pytest.approx(row["proceeds_tax"])
    for p in row["parts"]:
        assert p["gain_tax"] == round(p["proceeds_tax"] - p["cost_tax"], 2)


# ---------- 4. splits ----------


def split_typed_as_shares():
    """A 2-for-1 on 2025-06-02 typed by hand: the old buy left on the old
    count, the 10 extra shares as a BUY at a cent on the split day."""
    add(SplitEvent(ticker="AAA", date=D(2025, 6, 2), ratio=2.0))
    a = buy("AAA", D(2025, 1, 6), 10, 100.0)       # old count
    token = buy("AAA", D(2025, 6, 2), 10, 0.01)    # the extra shares
    c = buy("AAA", D(2025, 7, 1), 4, 55.0)         # new count
    s1 = sell("AAA", D(2025, 9, 1), 15, 60.0)
    s2 = sell("AAA", D(2026, 2, 2), 9, 62.0)       # across the split's lot and the later buy
    return a, token, c, s1, s2


def test_corporate_actions_returns_the_token_trade_of_a_split_typed_as_shares():
    _, token, *_ = split_typed_as_shares()
    with SessionLocal() as db:
        typed = corporate_actions.splits_typed_as_shares(db, today=D(2026, 11, 17))
        offers, old_basis = corporate_actions.classify_splits(db, today=D(2026, 11, 17))
    assert [(s.ticker, s.date, s.ratio, s.trade.id) for s in typed] == [
        ("AAA", D(2025, 6, 2), 2.0, token)
    ]
    assert offers == [] and old_basis == {"AAA": [(D(2025, 6, 2), 2.0)]}


def test_fifo_reads_a_split_typed_as_shares_as_the_split():
    a, token, c, s1, s2 = split_typed_as_shares()
    rep = report(year=2025, method="fifo", currency="USD")
    first = by_id(rep)[s1]
    # The old lot is now 20 shares at 50, bought 2025-01-06: no near-free lot.
    assert [(p["lot_id"], p["quantity"], p["cost"], p["acquired"]) for p in first["parts"]] == [
        (a, 15, 750.0, "2025-01-06")
    ]
    assert first["gain"] == 150.0 and first["days_held"] == (D(2025, 9, 1) - D(2025, 1, 6)).days
    assert "split" in first["flags"]
    second = by_id(report(year=2026, method="fifo", currency="USD"))[s2]
    assert [(p["lot_id"], p["quantity"], p["cost"]) for p in second["parts"]] == [
        (a, 5, 250.0), (c, 4, 220.0)
    ]
    assert second["gain"] == 9 * 62.0 - 470.0
    assert token not in {p["lot_id"] for p in first["parts"] + second["parts"]}
    assert rep["splits"][0]["transaction_id"] == token
    assert rep["splits"][0]["factor"] == 2.0


def test_average_cost_reads_the_split_too_same_cost_same_dates():
    a, token, c, s1, s2 = split_typed_as_shares()
    first = by_id(report(year=2025, method="average", currency="USD"))[s1]
    # Pool before the sale: 20 at 1000 (the cent left out) + 4 at 220 = 24 at 1220.
    assert first["cost"] == round(15 * 1220 / 24, 2)
    # Average purchase date: 20 shares on 2025-01-06 and 4 on 2025-07-01.
    avg = (20 * D(2025, 1, 6).toordinal() + 4 * D(2025, 7, 1).toordinal()) / 24
    assert first["acquired"] == date.fromordinal(int(avg + 0.5)).isoformat()
    assert first["held_since"] == "2025-01-06"
    second = by_id(report(year=2026, method="average", currency="USD"))[s2]
    assert first["cost"] + second["cost"] == pytest.approx(1220.0, abs=0.01)


def test_a_reverse_split_typed_as_a_token_sale_is_no_sale():
    add(SplitEvent(ticker="AAA", date=D(2025, 6, 2), ratio=0.5))
    a = buy("AAA", D(2025, 1, 6), 20, 10.0)
    token = sell("AAA", D(2025, 6, 2), 10, 0.01)      # the shares that went
    later = sell("AAA", D(2025, 9, 1), 10, 25.0)
    for method in ("fifo", "average"):
        rep = report(year=2025, method=method, currency="USD")
        assert list(by_id(rep)) == [later]
        s = by_id(rep)[later]
        assert (s["quantity_matched"], s["cost"], s["gain"]) == (10, 200.0, 50.0)
        assert s["parts"][0]["held_since"] == "2025-01-06"
        assert token not in by_id(rep)
    assert report(method="fifo", currency="USD")["years"] == [2025]


def test_a_closed_position_balancing_on_the_old_count_is_left_as_it_is():
    # Bought 10, sold the same 10 after the split, typed on the old count:
    # the trades agree with each other, so nothing is rescaled.
    add(SplitEvent(ticker="AAA", date=D(2025, 6, 2), ratio=2.0))
    buy("AAA", D(2025, 1, 6), 10, 100.0)
    s = sell("AAA", D(2025, 9, 1), 10, 110.0)
    row = by_id(report(year=2025, method="fifo", currency="USD"))[s]
    assert row["quantity_matched"] == 10 and row["unmatched_quantity"] == 0
    assert row["gain"] == 100.0 and "split" not in row["flags"]


def test_a_split_applied_with_the_form_needs_nothing_more():
    a = buy("AAA", D(2025, 1, 6), 10, 100.0)
    with SessionLocal() as db:
        corporate_actions.apply_split(db, "AAA", 2.0, D(2025, 6, 2))
    s = sell("AAA", D(2025, 9, 1), 20, 60.0)
    row = by_id(report(year=2025, method="fifo", currency="USD"))[s]
    assert [(p["lot_id"], p["quantity"], p["cost"]) for p in row["parts"]] == [(a, 20, 1000.0)]
    assert row["gain"] == 200.0


# ---------- 5. days held ----------


def test_days_held_per_lot_and_from_the_average_purchase_date():
    buy("AAA", D(2025, 1, 1), 10, 10.0)
    buy("AAA", D(2025, 7, 1), 30, 10.0)
    s = sell("AAA", D(2026, 1, 1), 20, 12.0)
    fifo = by_id(report(year=2026, method="fifo", currency="USD"))[s]
    assert [p["days_held"] for p in fifo["parts"]] == [365, 184]
    avg = by_id(report(year=2026, method="average", currency="USD"))[s]
    # 10 shares from 1 Jan and 30 from 1 Jul: weighted, 2025-05-17.
    mean = (10 * D(2025, 1, 1).toordinal() + 30 * D(2025, 7, 1).toordinal()) / 40
    assert avg["acquired"] == date.fromordinal(int(mean + 0.5)).isoformat() == "2025-05-17"
    assert avg["days_held"] == (D(2026, 1, 1) - D(2025, 5, 17)).days
    assert avg["held_since"] == "2025-01-01"


def test_average_purchase_date_survives_a_partial_sale_and_restarts_when_empty():
    buy("AAA", D(2025, 1, 1), 10, 10.0)
    buy("AAA", D(2025, 3, 1), 10, 10.0)
    first = sell("AAA", D(2025, 6, 2), 5, 11.0)
    second = sell("AAA", D(2025, 8, 1), 15, 11.0)   # empties it
    buy("AAA", D(2025, 9, 1), 4, 10.0)
    third = sell("AAA", D(2025, 12, 1), 4, 11.0)
    rows = by_id(report(year=2025, method="average", currency="USD"))
    # Midway between 1 Jan and 1 Mar (29.5 days on, half a day rounds up).
    assert rows[first]["acquired"] == rows[second]["acquired"] == "2025-01-31"
    assert rows[third]["acquired"] == rows[third]["held_since"] == "2025-09-01"


# ---------- 6. dividends ----------


def test_dividends_per_ticker_as_recorded_at_each_payment_dates_rate():
    rate("USDEUR=X", (D(2026, 3, 2), 0.9), (D(2026, 6, 1), 0.8))
    rate("GBPEUR=X", (D(2026, 4, 1), 1.2))
    add(TickerMeta(ticker="CCC.L", currency="GBp"))
    dividend("AAA", D(2026, 3, 2), 10.0)
    dividend("AAA", D(2026, 6, 1), 10.0)
    dividend("CCC.L", D(2026, 4, 1), 12.34)      # entered in pounds, not pence
    dividend("BBB.DE", D(2026, 5, 4), 7.5)       # already in EUR: no rate needed
    dividend("AAA", D(2025, 12, 1), 99.0)        # another year
    rep = report(year=2026, currency="EUR")
    rows = {d["ticker"]: d for d in rep["dividends"]}
    assert (rows["AAA"]["count"], rows["AAA"]["amount"], rows["AAA"]["amount_tax"]) == (2, 20.0, 17.0)
    assert [p["amount_tax"] for p in rows["AAA"]["payments"]] == [9.0, 8.0]
    assert (rows["CCC.L"]["currency"], rows["CCC.L"]["amount"]) == ("GBP", 12.34)
    assert rows["CCC.L"]["amount_tax"] == round(12.34 * 1.2, 2)
    assert (rows["BBB.DE"]["currency"], rows["BBB.DE"]["amount_tax"]) == ("EUR", 7.5)
    assert rep["totals"]["dividends"] == {"count": 4, "amount": round(17.0 + 14.81 + 7.5, 2),
                                         "left_out": 0}


# ---------- 7. interest and rewards ----------


def test_interest_and_rewards_are_listed_deposits_and_exchanges_are_not():
    rate("GBPEUR=X", (D(2026, 2, 2), 1.15))
    add(
        CashFlow(date=D(2026, 1, 5), amount=1000.0, currency="EUR", kind="deposit"),
        CashFlow(date=D(2026, 1, 6), amount=-200.0, currency="EUR", kind="withdrawal"),
        CashFlow(date=D(2026, 2, 2), amount=4.2, currency="GBP", kind="interest"),
        CashFlow(date=D(2026, 3, 2), amount=2.5, currency="EUR", kind="interest"),
        CashFlow(date=D(2026, 4, 1), amount=10.0, currency="EUR", kind="reward", notes="promo, a"),
        CashFlow(date=D(2026, 5, 4), amount=-100.0, currency="EUR", kind="exchange", pair_id=1),
        CashFlow(date=D(2026, 5, 4), amount=85.0, currency="GBP", kind="exchange", pair_id=1),
        CashFlow(date=D(2025, 5, 4), amount=3.0, currency="EUR", kind="interest"),
    )
    rep = report(year=2026, currency="EUR")
    assert [(r["kind"], r["currency"], r["amount"], r["amount_tax"]) for r in rep["interest"]] == [
        ("interest", "GBP", 4.2, 4.83), ("interest", "EUR", 2.5, 2.5), ("reward", "EUR", 10.0, 10.0)
    ]
    assert rep["totals"]["interest"] == {"count": 2, "amount": 7.33, "left_out": 0}
    assert rep["totals"]["rewards"] == {"count": 1, "amount": 10.0, "left_out": 0}


# ---------- 8. fees ----------


def test_fees_are_listed_for_information_and_not_deducted_twice():
    rate("USDEUR=X", (D(2026, 1, 5), 0.9))
    buy("AAA", D(2026, 1, 5), 10, 100.0, 5.0)
    rsu("AAA", D(2026, 1, 5), 2, 100.0, 1.0)
    sell("AAA", D(2026, 1, 5), 12, 110.0, 3.0)
    buy("AAA", D(2026, 1, 5), 1, 100.0)            # no fee: not listed
    rep = report(year=2026, currency="EUR")
    assert [(f["type"], f["fees"], f["fees_tax"]) for f in rep["fees"]] == [
        ("BUY", 5.0, 4.5), ("RSU", 1.0, 0.9), ("SELL", 3.0, 2.7)
    ]
    assert rep["totals"]["fees"] == {"count": 3, "amount": 8.1, "left_out": 0}
    s = rep["sales"][0]
    # Proceeds after the sell fee, cost with the buy fees: the gain already
    # has every fee in it, once.
    assert (s["proceeds"], s["cost"], s["gain"]) == (1317.0, 1206.0, 111.0)
    t = rep["totals"]["sales"]
    assert t["gain"] == pytest.approx(t["proceeds"] - t["cost"])
    assert t["gain"] == pytest.approx(111.0 * 0.9)


# ---------- 9. rates ----------


def test_a_missing_rate_is_flagged_and_left_out_never_counted_at_one():
    rate("USDEUR=X", (D(2026, 1, 5), 0.9))
    buy("AAA", D(2026, 1, 5), 10, 100.0)
    s = sell("AAA", D(2026, 3, 2), 10, 120.0)      # no rate within a week of it
    dividend("AAA", D(2026, 4, 1), 5.0)
    rep = report(year=2026, currency="EUR")
    row = by_id(rep)[s]
    assert "no_rate" in row["flags"] and row["counted"] is False
    assert row["proceeds_tax"] is None and row["gain_tax"] is None
    assert row["gain"] == 200.0                     # the native figure is still there
    t = rep["totals"]
    assert (t["sales"]["proceeds"], t["sales"]["gain"], t["sales"]["left_out"]) == (0.0, 0.0, 1)
    assert t["dividends"] == {"count": 1, "amount": 0.0, "left_out": 1}
    assert rep["dividends"][0]["payments"][0]["flags"] == ["no_rate"]


def test_a_missing_purchase_rate_leaves_the_cost_unknown():
    rate("USDEUR=X", (D(2026, 3, 2), 0.9))
    buy("AAA", D(2026, 1, 5), 10, 100.0)           # no rate near it
    s = sell("AAA", D(2026, 3, 2), 4, 120.0)
    for method in ("average", "fifo"):
        row = by_id(report(year=2026, method=method, currency="EUR"))[s]
        assert "no_buy_rate" in row["flags"] and row["counted"] is False
        assert row["proceeds_tax"] is None and row["cost_tax"] is None
        assert row["parts"][0]["proceeds_tax"] == 432.0
        assert row["parts"][0]["cost_tax"] is None


def test_rate_lookup_last_close_within_a_week_else_none():
    rate("USDEUR=X", (D(2026, 1, 2), 0.90), (D(2026, 1, 30), 0.95))
    with SessionLocal() as db:
        rates = tax_service.TaxRates(db, "EUR", "USD")
        assert rates.rate("USD", D(2026, 1, 4)) == 0.90    # a Sunday: Friday's close
        assert rates.rate("USD", D(2026, 1, 9)) == 0.90    # 7 days on
        assert rates.rate("USD", D(2026, 1, 15)) is None   # too far from either
        assert rates.rate("USD", D(2026, 1, 26)) == 0.95   # the next close, 4 days later
        assert rates.rate("EUR", D(2020, 1, 1)) == 1.0     # the tax currency itself
        assert rates.rate("GBP", D(2026, 1, 2)) is None    # nothing stored


def test_rates_inverted_and_crossed_through_the_base_currency():
    rate("EURUSD=X", (D(2026, 1, 5), 1.25))
    rate("GBPUSD=X", (D(2026, 1, 5), 1.5))
    with SessionLocal() as db:
        to_eur = tax_service.TaxRates(db, "EUR", "USD")
        assert to_eur.rate("USD", D(2026, 1, 5)) == pytest.approx(0.8)      # 1 / 1.25
        to_gbp = tax_service.TaxRates(db, "GBP", "USD")
        assert to_gbp.rate("EUR", D(2026, 1, 5)) == pytest.approx(1.25 / 1.5)
        assert to_gbp.rate("GBp", D(2026, 1, 5)) == 1.0                    # pence label: pounds


def test_a_ticker_in_the_tax_currency_needs_no_rate_and_pence_trades_are_pounds():
    add(TickerMeta(ticker="CCC.L", currency="GBp"))
    buy("BBB.DE", D(2026, 1, 5), 10, 20.0)
    s1 = sell("BBB.DE", D(2026, 2, 2), 10, 25.0)
    buy("CCC.L", D(2026, 1, 5), 100, 2.5)          # pounds, as entered
    s2 = sell("CCC.L", D(2026, 2, 2), 100, 3.0)
    rep = report(year=2026, currency="EUR")
    assert by_id(rep)[s1]["counted"] is True and by_id(rep)[s1]["gain_tax"] == 50.0
    row = by_id(rep)[s2]
    assert (row["currency"], row["proceeds"], row["gain"]) == ("GBP", 300.0, 50.0)
    assert "no_rate" in row["flags"]               # no GBP pair stored: left out
    gbp = report(year=2026, currency="GBP")
    assert by_id(gbp)[s2]["gain_tax"] == 50.0      # in pounds, not pence


def test_a_london_ticker_of_unknown_unit_gets_no_rate():
    buy("DDD.L", D(2026, 1, 5), 10, 2.0)
    s = sell("DDD.L", D(2026, 2, 2), 10, 3.0)
    row = by_id(report(year=2026, currency="GBP"))[s]
    assert "currency_unknown" in row["flags"] and row["counted"] is False


# ---------- 10. settings, parameters and years ----------


def test_settings_default_to_the_base_currency_and_average_cost():
    s = client.get("/api/settings").json()
    assert (s["tax_currency"], s["tax_currency_follows_base"], s["tax_method"]) == (
        "USD", True, "average"
    )
    client.put("/api/settings", json={"base_currency": "EUR"})
    assert client.get("/api/settings").json()["tax_currency"] == "EUR"   # follows the base
    rep = report()
    assert (rep["method"], rep["currency"], rep["defaults"]) == (
        "average", "EUR", {"method": "average", "currency": "EUR"}
    )


def test_settings_are_validated_stored_and_overridden_by_the_parameters():
    assert client.put("/api/settings", json={"tax_currency": "XYZ"}).status_code == 422
    assert client.put("/api/settings", json={"tax_method": "lifo"}).status_code == 422
    out = client.put("/api/settings", json={"tax_currency": "gbp", "tax_method": "FIFO"}).json()
    assert (out["tax_currency"], out["tax_currency_follows_base"], out["tax_method"]) == (
        "GBP", False, "fifo"
    )
    assert (report()["method"], report()["currency"]) == ("fifo", "GBP")
    rep = report(method="average", currency="CHF")
    assert (rep["method"], rep["currency"]) == ("average", "CHF")
    assert rep["defaults"] == {"method": "fifo", "currency": "GBP"}
    # Empty values go back to the defaults.
    out = client.put("/api/settings", json={"tax_currency": "", "tax_method": ""}).json()
    assert (out["tax_currency"], out["tax_currency_follows_base"], out["tax_method"]) == (
        "USD", True, "average"
    )


def test_bad_parameters_are_refused():
    for params in ({"year": 1969}, {"year": date.today().year + 1}, {"method": "lifo"},
                   {"currency": "XYZ"}, {"format": "xml"}):
        assert client.get("/api/portfolio/tax", params=params).status_code == 422, params


def test_a_year_with_nothing_in_it_gives_empty_tables():
    buy("AAA", D(2025, 1, 6), 10, 100.0)
    rep = report(year=2020, method="fifo", currency="EUR")
    assert rep["year"] == 2020
    for key in ("sales", "dividends", "interest", "fees", "splits"):
        assert rep[key] == []
    assert rep["totals"]["sales"]["gain"] == 0.0 and rep["totals"]["dividends"]["count"] == 0


def test_years_offered_have_a_sale_a_dividend_interest_or_a_reward():
    buy("AAA", D(2022, 3, 1), 10, 100.0)                       # a buy only: no
    add(CashFlow(date=D(2023, 1, 5), amount=500.0, currency="USD", kind="deposit"))  # no
    sell("AAA", D(2024, 3, 1), 1, 110.0)
    dividend("AAA", D(2025, 3, 1), 2.0)
    add(CashFlow(date=D(2021, 1, 5), amount=1.0, currency="USD", kind="interest"),
        CashFlow(date=D(2026, 1, 5), amount=1.0, currency="USD", kind="reward"))
    rep = report()
    assert rep["years"] == [2026, 2025, 2024, 2021]
    assert rep["year"] == 2026                                 # the latest one


# ---------- 11. the CSV ----------


def parse_sections(text):
    sections, current = {}, None
    for row in csv.reader(io.StringIO(text)):
        if not row:
            current = None
            continue
        if current is None:
            assert row[0] == "section", row
            current = row[1]
            sections[current] = {"columns": None, "rows": []}
        elif sections[current]["columns"] is None:
            sections[current]["columns"] = row
        else:
            sections[current]["rows"].append(dict(zip(sections[current]["columns"], row)))
    return sections


def test_the_csv_has_every_table_and_parses_back():
    _, b, c, s1, s2 = fifo_book()
    dividend("AAA", D(2026, 2, 2), 3.21)
    add(CashFlow(date=D(2026, 2, 2), amount=1.5, currency="USD", kind="interest",
                 notes='Savings, "boost" rate'))
    r = client.get("/api/portfolio/tax",
                   params={"year": 2026, "method": "fifo", "currency": "EUR", "format": "csv"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="tax-2026-fifo-EUR.csv"' in r.headers["content-disposition"]
    sections = parse_sections(r.text)
    assert list(sections) == [
        "about", "totals", "sales", "dividends", "dividends_by_ticker",
        "interest_and_rewards", "fees", "splits_typed_as_shares", "native_totals",
    ]
    assert sections["sales"]["columns"] == tax_service.SALE_COLUMNS
    assert sections["fees"]["columns"] == tax_service.FEE_COLUMNS
    about = {row["key"]: row["value"] for row in sections["about"]["rows"]}
    assert (about["year"], about["method"], about["tax_currency"]) == ("2026", "fifo", "EUR")
    sales = sections["sales"]["rows"]
    # One line per lot; the unmatched shares on a line of their own.
    assert [(x["sale_id"], x["part"]) for x in sales] == [
        (str(s1), "lot"), (str(s1), "lot"), (str(s2), "lot"), (str(s2), "lot"),
        (str(s2), "unmatched"),
    ]
    for x in sales:
        date.fromisoformat(x["sale_date"])
        float(x["proceeds"])
        assert "," not in x["proceeds"]
    assert sales[-1]["cost"] == "" and sales[-1]["counted"] == "no"
    counted = [x for x in sales if x["counted"] == "yes"]
    totals = {row["item"]: row for row in sections["totals"]["rows"]}
    assert float(totals["sales_gain"]["amount"]) == pytest.approx(
        sum(float(x["gain_tax"]) for x in counted))
    income = sections["interest_and_rewards"]["rows"]
    assert income[0]["notes"] == 'Savings, "boost" rate'
    rep = report(year=2026, method="fifo", currency="EUR")
    assert float(totals["sales_gain"]["amount"]) == rep["totals"]["sales"]["gain"]
    assert sections["dividends"]["rows"][0]["amount"] == "3.21"


def test_the_csv_of_an_empty_year_still_has_its_headers():
    r = client.get("/api/portfolio/tax", params={"year": 2020, "format": "csv"})
    sections = parse_sections(r.text)
    assert sections["sales"]["columns"] == tax_service.SALE_COLUMNS
    assert sections["sales"]["rows"] == []
    assert 'filename="tax-2020-average-USD.csv"' in r.headers["content-disposition"]


# ---------- decision 4: every existing figure stays on average cost ----------


def test_the_tax_method_changes_nothing_else():
    buy("AAA", D(2025, 1, 6), 10, 100.0, 1.0)
    buy("AAA", D(2025, 3, 3), 10, 140.0, 1.0)
    sell("AAA", D(2025, 6, 2), 12, 150.0, 1.0)
    before = client.get("/api/portfolio/transactions").json()
    client.put("/api/settings", json={"tax_method": "fifo", "tax_currency": "EUR"})
    report()
    assert client.get("/api/portfolio/transactions").json() == before


# ---------- the replays on their own ----------


def test_replay_refuses_an_unknown_method():
    with pytest.raises(ValueError):
        tax_lots.replay("lifo", [], lambda t, d: 1.0)
