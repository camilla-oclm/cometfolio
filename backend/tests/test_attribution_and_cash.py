"""FX gain/loss attribution and derived cash positions.

Attribution invariant: unrealized_pnl == price_pnl + fx_pnl, with cost
basis converted at purchase-date FX rates and market value at current
rates. Cash balances are a per-currency ledger of flows and trades.
"""
from datetime import date

import pandas as pd
import pytest

from app.models import CashFlow, OpenOrder, Transaction, TxType
from app.services.cash import build_cash_positions
from app.services.portfolio import build_holdings, build_summary, replay


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


# ---------- lot tracking in replay ----------

def test_sell_scales_lot_dates_proportionally():
    a, b = date(2026, 1, 5), date(2026, 2, 5)
    state = replay([
        tx("AAPL", TxType.BUY, a, 2, 100.0, id=1),   # 200
        tx("AAPL", TxType.BUY, b, 2, 200.0, id=2),   # 400
        tx("AAPL", TxType.SELL, b, 2, 250.0, id=3),  # removes half the cost
    ])
    pos = state.positions["AAPL"]
    assert pos.cost_basis == pytest.approx(300.0)
    assert pos.cost_by_date[a] == pytest.approx(100.0)
    assert pos.cost_by_date[b] == pytest.approx(200.0)
    assert sum(pos.cost_by_date.values()) == pytest.approx(pos.cost_basis)


def test_full_close_clears_lots():
    d = date(2026, 1, 5)
    state = replay([
        tx("AAPL", TxType.BUY, d, 2, 100.0, id=1),
        tx("AAPL", TxType.SELL, d, 2, 110.0, id=2),
    ])
    assert state.positions["AAPL"].cost_by_date == {}


# ---------- FX attribution ----------

def test_fx_attribution_decomposes_unrealized_pnl(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["quotes"]["ADS.DE"] = {"price": 1200.0, "prev_close": 1200.0}
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.20, "prev_close": 1.20}
    stub_market["closes"] = pd.DataFrame(
        {"EURUSD=X": [1.00, 1.10]},
        index=pd.to_datetime(["2026-01-05", "2026-02-05"]),
    )

    txs = [
        tx("ADS.DE", TxType.BUY, date(2026, 1, 5), 1, 1000.0, id=1),  # at 1.00
        tx("ADS.DE", TxType.BUY, date(2026, 2, 5), 1, 1100.0, id=2),  # at 1.10
    ]
    h = build_holdings(txs, base_currency="USD")[0]

    # Cost at purchase-date rates: 1000*1.00 + 1100*1.10 = 2210
    assert h.cost_basis_base == pytest.approx(2210.0)
    assert h.market_value == pytest.approx(2880.0)      # 2*1200*1.20
    assert h.price_pnl == pytest.approx(360.0)          # (2400-2100)*1.20
    assert h.fx_pnl == pytest.approx(310.0)             # 2100*1.20 - 2210
    assert h.unrealized_pnl == pytest.approx(670.0)
    assert h.price_pnl + h.fx_pnl == pytest.approx(h.unrealized_pnl)

    s = build_summary(txs, base_currency="USD")
    assert s.total_cost_basis == pytest.approx(2210.0)
    assert s.unrealized_pnl == pytest.approx(670.0)
    assert s.unrealized_price_pnl == pytest.approx(360.0)
    assert s.unrealized_fx_pnl == pytest.approx(310.0)


def test_fx_attribution_falls_back_to_current_rate_without_history(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["quotes"]["ADS.DE"] = {"price": 1200.0, "prev_close": 1200.0}
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.20, "prev_close": 1.20}
    # No FX history available -> cost converts at the current rate, fx_pnl 0.

    txs = [tx("ADS.DE", TxType.BUY, date(2026, 1, 5), 2, 1050.0)]
    h = build_holdings(txs, base_currency="USD")[0]
    assert h.cost_basis_base == pytest.approx(2100.0 * 1.20)
    assert h.fx_pnl == pytest.approx(0.0)
    assert h.price_pnl == pytest.approx(h.unrealized_pnl)


def test_base_currency_holding_has_zero_fx_pnl(stub_market):
    stub_market["quotes"]["AAPL"] = {"price": 120.0, "prev_close": 120.0}
    txs = [tx("AAPL", TxType.BUY, date(2026, 1, 5), 10, 100.0)]
    h = build_holdings(txs, base_currency="USD")[0]
    assert h.fx_pnl == pytest.approx(0.0)
    assert h.price_pnl == pytest.approx(200.0)
    assert h.unrealized_pnl == pytest.approx(200.0)


def test_lot_before_fx_history_clamps_to_first_rate(stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["quotes"]["ADS.DE"] = {"price": 1000.0, "prev_close": 1000.0}
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.20, "prev_close": 1.20}
    stub_market["closes"] = pd.DataFrame(
        {"EURUSD=X": [1.05]}, index=pd.to_datetime(["2026-03-01"])
    )
    # Lot predates the series -> first available rate (1.05), not current.
    txs = [tx("ADS.DE", TxType.BUY, date(2026, 1, 5), 1, 1000.0)]
    h = build_holdings(txs, base_currency="USD")[0]
    assert h.cost_basis_base == pytest.approx(1050.0)
    assert h.fx_pnl == pytest.approx(1200.0 - 1050.0)


# ---------- cash positions ----------

def test_cash_positions_ledger(db_session, stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.10, "prev_close": 1.10}

    db_session.add_all([
        CashFlow(date=date(2026, 1, 2), amount=1000.0, currency="EUR", notes="Top-up"),
        CashFlow(date=date(2026, 2, 2), amount=-200.0, currency="EUR", notes="Withdrawal"),
        CashFlow(date=date(2026, 3, 2), amount=50.0, currency="USD", notes="Interest"),
        Transaction(ticker="ADS.DE", type=TxType.BUY, date=date(2026, 1, 10),
                    quantity=1, price=500.0, fees=5.0),
        Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 11),
                    quantity=2, price=100.0, fees=1.0),
        Transaction(ticker="AAPL", type=TxType.SELL, date=date(2026, 2, 11),
                    quantity=1, price=120.0, fees=1.0),
        Transaction(ticker="AAPL", type=TxType.DIVIDEND, date=date(2026, 3, 11),
                    price=3.0),
    ])
    db_session.commit()

    report = build_cash_positions(db_session, base_currency="USD")
    assert report.has_flows is True
    by_ccy = {p.currency: p for p in report.positions}

    eur = by_ccy["EUR"]
    assert eur.flows_in == pytest.approx(1000.0)
    assert eur.flows_out == pytest.approx(200.0)
    assert eur.invested == pytest.approx(505.0)
    assert eur.balance == pytest.approx(295.0)
    assert eur.balance_base == pytest.approx(324.5)  # * 1.10

    usd = by_ccy["USD"]
    assert usd.flows_in == pytest.approx(50.0)
    assert usd.invested == pytest.approx(201.0)
    assert usd.proceeds == pytest.approx(119.0)
    assert usd.dividends == pytest.approx(3.0)
    assert usd.balance == pytest.approx(-29.0)

    assert report.total_base == pytest.approx(324.5 - 29.0)
    # Sorted by converted balance, biggest first
    assert report.positions[0].currency == "EUR"


def test_cash_positions_without_flows_flagged(db_session, stub_market):
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY,
                               date=date(2026, 1, 2), quantity=1, price=100.0))
    db_session.commit()
    report = build_cash_positions(db_session, base_currency="USD")
    assert report.has_flows is False


def test_cash_total_none_when_fx_missing(db_session, stub_market):
    stub_market["info"]["ADS.DE"] = {"currency": "EUR"}
    db_session.add_all([
        CashFlow(date=date(2026, 1, 2), amount=1000.0, currency="EUR"),
        CashFlow(date=date(2026, 1, 3), amount=100.0, currency="USD"),
    ])
    db_session.commit()
    report = build_cash_positions(db_session, base_currency="USD")
    by_ccy = {p.currency: p for p in report.positions}
    assert by_ccy["EUR"].balance_base is None  # no EURUSD=X quote stubbed
    assert by_ccy["USD"].balance_base == pytest.approx(100.0)
    assert report.total_base is None


def test_cash_reserved_by_open_orders(db_session, stub_market):
    """Priced open BUY orders earmark cash (free = balance - reserved),
    priced SELLs show as incoming; market orders can't be sized and
    cancelled ones are history — neither counts."""
    stub_market["quotes"]["EURUSD=X"] = {"price": 1.10, "prev_close": 1.10}
    db_session.add_all([
        CashFlow(date=date(2026, 1, 2), amount=1000.0, currency="EUR", notes=""),
        CashFlow(date=date(2026, 1, 2), amount=500.0, currency="USD", notes=""),
        OpenOrder(ticker="ENEL.MI", side="BUY", order_type="limit", quantity=2,
                  limit_price=80.0, currency="EUR", placed_at=date(2026, 8, 7)),
        OpenOrder(ticker="AAPL", side="SELL", order_type="limit", quantity=1,
                  limit_price=120.0, currency="USD", placed_at=date(2026, 8, 7)),
        OpenOrder(ticker="AAPL", side="BUY", order_type="market", quantity=5,
                  limit_price=None, currency="USD", placed_at=date(2026, 8, 7)),
        OpenOrder(ticker="AAPL", side="BUY", order_type="limit", quantity=9,
                  limit_price=999.0, currency="USD", placed_at=date(2026, 8, 7),
                  status="cancelled"),
    ])
    db_session.commit()

    report = build_cash_positions(db_session, base_currency="USD")
    by_ccy = {p.currency: p for p in report.positions}

    eur = by_ccy["EUR"]
    assert eur.reserved == pytest.approx(160.0)
    assert eur.free == pytest.approx(840.0)
    assert eur.incoming == pytest.approx(0.0)

    usd = by_ccy["USD"]
    assert usd.reserved == pytest.approx(0.0)   # market + cancelled don't count
    assert usd.incoming == pytest.approx(120.0)
    assert usd.free == pytest.approx(500.0)

    assert report.total_base == pytest.approx(1000 * 1.1 + 500)
    assert report.total_free_base == pytest.approx(840 * 1.1 + 500)


def test_order_in_currency_without_cash_still_shows(db_session, stub_market):
    """A buy earmarked against cash that isn't there deserves a row: zero
    balance, negative free."""
    stub_market["quotes"]["GBPUSD=X"] = {"price": 1.25, "prev_close": 1.25}
    db_session.add_all([
        CashFlow(date=date(2026, 1, 2), amount=100.0, currency="USD", notes=""),
        OpenOrder(ticker="ULVR.L", side="BUY", order_type="limit", quantity=1,
                  limit_price=100.0, currency="GBP", placed_at=date(2026, 8, 7)),
    ])
    db_session.commit()

    report = build_cash_positions(db_session, base_currency="USD")
    gbp = {p.currency: p for p in report.positions}["GBP"]
    assert gbp.balance == pytest.approx(0.0)
    assert gbp.reserved == pytest.approx(100.0)
    assert gbp.free == pytest.approx(-100.0)
