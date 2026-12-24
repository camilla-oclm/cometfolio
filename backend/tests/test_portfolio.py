from datetime import date

import pandas as pd
import pytest

from app.models import Transaction, TxType
from app.services.portfolio import daily_quantities, open_positions, replay


def tx(ticker, type_, d, qty=0.0, price=0.0, fees=0.0, id=None):
    return Transaction(
        id=id, ticker=ticker, type=type_, date=d, quantity=qty, price=price, fees=fees
    )


def test_single_buy_sets_avg_cost_including_fees():
    state = replay([tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0, fees=5.0)])
    pos = state.positions["AAPL"]
    assert pos.quantity == 10
    assert pos.cost_basis == pytest.approx(1005.0)
    assert pos.avg_cost == pytest.approx(100.5)


def test_average_cost_across_multiple_buys():
    state = replay([
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0),
        tx("AAPL", TxType.BUY, date(2024, 2, 2), 10, 200.0),
    ])
    pos = state.positions["AAPL"]
    assert pos.quantity == 20
    assert pos.avg_cost == pytest.approx(150.0)


def test_sell_realizes_pnl_against_avg_cost():
    state = replay([
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0, id=1),
        tx("AAPL", TxType.SELL, date(2024, 3, 2), 4, 150.0, fees=2.0, id=2),
    ])
    # proceeds 600 - fees 2 - cost 400 = 198
    assert state.realized_pnl == pytest.approx(198.0)
    pos = state.positions["AAPL"]
    assert pos.quantity == pytest.approx(6)
    assert pos.cost_basis == pytest.approx(600.0)
    assert pos.avg_cost == pytest.approx(100.0)  # avg cost unchanged by sells


def test_sell_everything_clears_position():
    state = replay([
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0, id=1),
        tx("AAPL", TxType.SELL, date(2024, 3, 2), 10, 90.0, id=2),
    ])
    assert state.realized_pnl == pytest.approx(-100.0)
    assert open_positions(state) == {}


def test_oversell_is_capped_at_held_quantity():
    state = replay([
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 5, 100.0, id=1),
        tx("AAPL", TxType.SELL, date(2024, 3, 2), 50, 120.0, id=2),
    ])
    assert state.positions["AAPL"].quantity == 0
    assert state.realized_pnl == pytest.approx(5 * 20.0)


def test_transactions_replayed_in_date_order_not_insertion_order():
    state = replay([
        tx("AAPL", TxType.SELL, date(2024, 6, 1), 5, 200.0, id=1),
        tx("AAPL", TxType.BUY, date(2024, 1, 1), 10, 100.0, id=2),
    ])
    assert state.realized_pnl == pytest.approx(500.0)
    assert state.positions["AAPL"].quantity == pytest.approx(5)


def test_dividends_accumulate():
    state = replay([
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0),
        tx("AAPL", TxType.DIVIDEND, date(2024, 4, 1), price=24.0),
        tx("AAPL", TxType.DIVIDEND, date(2024, 7, 1), price=26.0),
    ])
    assert state.dividends == pytest.approx(50.0)
    assert state.positions["AAPL"].cost_basis == pytest.approx(1000.0)  # unaffected


def test_multi_ticker_positions_are_independent():
    state = replay([
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0),
        tx("MSFT", TxType.BUY, date(2024, 1, 3), 2, 400.0),
    ])
    assert state.positions["AAPL"].quantity == 10
    assert state.positions["MSFT"].quantity == 2


def test_daily_quantities_steps_on_transaction_dates():
    txs = [
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0, id=1),
        tx("AAPL", TxType.SELL, date(2024, 1, 4), 4, 110.0, id=2),
    ]
    idx = pd.date_range("2024-01-01", "2024-01-05", freq="D")
    qty = daily_quantities(txs, idx)["AAPL"]
    assert qty.loc["2024-01-01"] == 0
    assert qty.loc["2024-01-02"] == 10
    assert qty.loc["2024-01-03"] == 10
    assert qty.loc["2024-01-04"] == 6
    assert qty.loc["2024-01-05"] == 6


def test_transaction_outcomes_per_row():
    """The Transactions table's per-row P&L: a sell is judged against the
    average cost it removed AT THAT MOMENT of the replay (later buys must
    not rewrite an earlier sale); buys get the price move to the provided
    last close; dividends get nothing."""
    from app.services.portfolio import transaction_outcomes

    rows = [
        tx("AAPL", TxType.BUY, date(2024, 1, 2), 10, 100.0, fees=5.0, id=1),
        tx("AAPL", TxType.BUY, date(2024, 2, 2), 10, 200.0, id=2),
        # avg cost now 150.25 -> selling 5 removes 751.25 of basis
        tx("AAPL", TxType.SELL, date(2024, 3, 2), 5, 180.0, fees=1.0, id=3),
        tx("AAPL", TxType.DIVIDEND, date(2024, 4, 2), price=12.0, id=4),
        # a later cheap buy must not change row 3's verdict
        tx("AAPL", TxType.BUY, date(2024, 5, 2), 10, 50.0, id=5),
    ]
    out = transaction_outcomes(rows, {"AAPL": 120.0})

    assert out[3]["realized_pnl"] == pytest.approx(180.0 * 5 - 1.0 - 751.25, abs=0.01)
    assert out[3]["realized_pnl_pct"] == pytest.approx(
        (180.0 * 5 - 1.0 - 751.25) / 751.25 * 100, abs=0.01
    )
    assert out[1]["since_pct"] == pytest.approx(20.0)   # 100 -> 120
    assert out[2]["since_pct"] == pytest.approx(-40.0)  # 200 -> 120
    assert out[5]["since_pct"] == pytest.approx(140.0)  # 50 -> 120
    assert 4 not in out  # dividends carry nothing


def test_transaction_outcomes_edge_cases():
    from app.services.portfolio import transaction_outcomes

    rows = [
        # sell of a never-bought ticker: tolerated, no outcome row
        tx("GHOST", TxType.SELL, date(2024, 1, 2), 5, 10.0, id=1),
        # buy with no close provided: no outcome row
        tx("NOPX", TxType.BUY, date(2024, 1, 3), 5, 10.0, id=2),
    ]
    out = transaction_outcomes(rows, {})
    # the over-sell is flagged (A3) but gets no P&L row
    assert out == {1: {"oversold_by": 5.0}}


def test_list_transactions_carries_currency_and_pnl(db_session):
    """The /transactions list enriches each row offline: suffix-derived
    display currency, realized P&L on sells, since-% on buys vs the last
    STORED close, nothing on dividends."""
    from app.models import PriceBar
    from app.routers.portfolio import list_transactions

    db_session.add_all(
        [
            Transaction(ticker="SRG.MI", type=TxType.BUY, date=date(2026, 1, 5),
                        quantity=2, price=10.0, fees=0.0),
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 1, 6),
                        quantity=4, price=100.0, fees=0.0),
            Transaction(ticker="AAPL", type=TxType.SELL, date=date(2026, 2, 6),
                        quantity=2, price=110.0, fees=1.0),
            Transaction(ticker="AAPL", type=TxType.DIVIDEND, date=date(2026, 3, 6),
                        quantity=0, price=5.0, fees=0.0),
            PriceBar(ticker="SRG.MI", date=date(2026, 3, 1), close=12.0),
            PriceBar(ticker="AAPL", date=date(2026, 3, 1), close=90.0),
        ]
    )
    db_session.commit()

    dividend, sell, buy_aapl, buy_srg = list_transactions(db_session)  # date desc
    assert buy_srg.currency == "EUR"
    assert buy_srg.since_pct == pytest.approx(20.0)  # 10 -> 12
    assert buy_aapl.currency == "USD"
    assert buy_aapl.since_pct == pytest.approx(-10.0)  # 100 -> 90
    assert sell.realized_pnl == pytest.approx(2 * 110 - 1 - 200)  # 19.0
    assert sell.realized_pnl_pct == pytest.approx(19 / 200 * 100)
    assert sell.since_pct is None
    assert dividend.realized_pnl is None and dividend.since_pct is None


def test_rsu_builds_position_without_touching_cash_semantics():
    """An RSU vest is a buy paid in kind: position + cost basis at the vest
    price, sells realize against it — but cash.py's invested (BUY-only)
    never sees it, which is the whole point of the type."""
    from app.services.portfolio import transaction_outcomes

    rows = [
        tx("AMZN", TxType.RSU, date(2026, 2, 9), 3.75, 200.0, id=1),
        tx("AMZN", TxType.SELL, date(2026, 6, 1), 1.0, 240.0, id=2),
    ]
    state = replay(rows)
    pos = state.positions["AMZN"]
    assert pos.quantity == pytest.approx(2.75)
    assert pos.avg_cost == pytest.approx(200.0)
    assert state.realized_by_ticker["AMZN"] == pytest.approx(40.0)

    out = transaction_outcomes(rows, {"AMZN": 220.0})
    assert out[1]["since_pct"] == pytest.approx(10.0)  # vest 200 -> 220
    assert out[2]["realized_pnl"] == pytest.approx(40.0)


def test_rsu_does_not_reduce_cash(db_session):
    from app.services import cash

    db_session.add_all([
        Transaction(ticker="AMZN", type=TxType.RSU, date=date(2026, 2, 9),
                    quantity=3.75, price=200.0, fees=0.0),
    ])
    db_session.commit()
    report = cash.build_cash_positions(db_session, base_currency="USD")
    usd = next((p for p in report.positions if p.currency == "USD"), None)
    # No flows seeded: an RSU alone must not create a negative USD balance.
    assert usd is None or usd.invested == 0.0
