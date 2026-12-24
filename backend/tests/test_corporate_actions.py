"""Stock splits (services/corporate_actions + POST /api/portfolio/splits):
every stored per-share figure on the ticker that predates the split moves
together in one transaction — trades, resting orders, price-level alerts,
the watchlist target, the scorecard's anchors — and the price history is
purged for a refetch on the adjusted basis. Cash amounts (dividends),
unitless rules (percent-move alerts), anything dated or made on/after the
effective day and other tickers are untouched.
"""
import time
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.models import (
    AdviceCall,
    Alert,
    AlertRule,
    OpenOrder,
    PriceBar,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.portfolio import apply_split as apply_split_route
from app.schemas import SplitRequest
from app.services import corporate_actions, market_data, price_store
from app.services import portfolio as engine

SPLIT_DAY = date(2026, 9, 15)


def seed(db) -> None:
    """DIS before and on the split day plus an unrelated MSFT row; every
    table the action touches gets one row to move and one to leave."""
    made = datetime(2026, 8, 1, 9, 0)
    db.add_all([
        Transaction(ticker="DIS", type=TxType.BUY, date=date(2026, 6, 1),
                    quantity=10, price=100, fees=1, notes="first lot"),
        Transaction(ticker="DIS", type=TxType.SELL, date=date(2026, 7, 1),
                    quantity=2, price=120, fees=1),
        Transaction(ticker="DIS", type=TxType.RSU, date=date(2026, 8, 1),
                    quantity=4, price=110, fees=0),
        Transaction(ticker="DIS", type=TxType.DIVIDEND, date=date(2026, 8, 15),
                    price=12.5),
        Transaction(ticker="DIS", type=TxType.BUY, date=SPLIT_DAY,  # post-split
                    quantity=3, price=55, fees=1),
        Transaction(ticker="MSFT", type=TxType.BUY, date=date(2026, 6, 1),
                    quantity=5, price=300, fees=1),
        OpenOrder(ticker="DIS", side="BUY", order_type="limit", quantity=2,
                  limit_price=90.0, currency="USD", placed_at=date(2026, 8, 20)),
        OpenOrder(ticker="DIS", side="SELL", order_type="market", quantity=1,
                  limit_price=None, currency="USD", placed_at=date(2026, 8, 20)),
        OpenOrder(ticker="DIS", side="BUY", order_type="limit", quantity=2,
                  limit_price=80.0, currency="USD", placed_at=date(2026, 7, 20),
                  status="cancelled", resolved_at=made),
        Alert(ticker="DIS", rule=AlertRule.PRICE_BELOW, threshold=90.0, created_at=made),
        Alert(ticker="DIS", rule=AlertRule.PRICE_ABOVE, threshold=130.0,
              created_at=made, triggered_at=made, triggered_price=131.0),
        Alert(ticker="DIS", rule=AlertRule.DAY_LOSS, threshold=5.0, created_at=made),
        Alert(ticker="MSFT", rule=AlertRule.PRICE_BELOW, threshold=280.0, created_at=made),
        WatchlistItem(ticker="DIS", target_price=95.0, added_at=made),
        WatchlistItem(ticker="MSFT", target_price=290.0, added_at=made),
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="DIS",
                   action="buy", size_hint="", rationale="", last_affirmed_at=made,
                   times_affirmed=1, currency="USD", price_at_call=104.0, level=98.0),
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="DIS",
                   action="trim", size_hint="", rationale="", last_affirmed_at=made,
                   times_affirmed=1, currency="USD", price_at_call=None, level=None),
        AdviceCall(report_id=2, kind="moves", created_at=datetime(2026, 9, 16, 9, 0),
                   ticker="DIS", action="buy", size_hint="", rationale="",
                   last_affirmed_at=made, times_affirmed=1, currency="USD",
                   price_at_call=52.0, level=None),
        PriceBar(ticker="DIS", date=date(2026, 9, 1), close=108.0),
        PriceBar(ticker="DIS", date=date(2026, 9, 2), close=110.0),
        PriceBar(ticker="MSFT", date=date(2026, 9, 2), close=310.0),
    ])
    db.commit()


def test_split_label():
    assert corporate_actions.split_label(2) == "2-for-1"
    assert corporate_actions.split_label(0.5) == "1-for-2"
    assert corporate_actions.split_label(3) == "3-for-1"
    assert corporate_actions.split_label(0.25) == "1-for-4"
    assert corporate_actions.split_label(1.5) == "1.5-for-1"


def test_apply_split_moves_every_table_together(db_session, monkeypatch):
    monkeypatch.setattr(price_store, "_earliest_requested", {"DIS": date(2020, 1, 1)})
    monkeypatch.setattr(market_data, "_cache", {
        "closes:DIS,MSFT:2026-01-01": (time.time(), "warm frame with DIS"),
        "closes:MSFT:2026-01-01": (time.time(), "warm frame without DIS"),
    })
    seed(db_session)
    before = engine.replay(db_session.query(Transaction).all())

    result = corporate_actions.apply_split(db_session, "dis", 2, SPLIT_DAY)

    assert result == {
        "ticker": "DIS",
        "ratio": 2,
        "effective_date": SPLIT_DAY,
        "transactions_adjusted": 3,
        "orders_adjusted": 2,
        "alerts_adjusted": 2,
        "watchlist_adjusted": 1,
        "calls_adjusted": 1,
        "price_bars_purged": 2,
    }

    txs = {(t.ticker, t.type, t.date): t for t in db_session.query(Transaction).all()}
    buy = txs[("DIS", TxType.BUY, date(2026, 6, 1))]
    assert (buy.quantity, buy.price, buy.fees) == (20, 50, 1)
    assert buy.notes == "first lot · split 2-for-1 applied 2026-09-15"
    sell = txs[("DIS", TxType.SELL, date(2026, 7, 1))]
    assert (sell.quantity, sell.price) == (4, 60)
    assert sell.notes == "split 2-for-1 applied 2026-09-15"  # no leading separator
    rsu = txs[("DIS", TxType.RSU, date(2026, 8, 1))]
    assert (rsu.quantity, rsu.price) == (8, 55)
    # Dividends (cash), the post-split row and other tickers stay put.
    assert txs[("DIS", TxType.DIVIDEND, date(2026, 8, 15))].price == 12.5
    post = txs[("DIS", TxType.BUY, SPLIT_DAY)]
    assert (post.quantity, post.price, post.notes) == (3, 55, "")
    assert txs[("MSFT", TxType.BUY, date(2026, 6, 1))].quantity == 5
    # The book's cost basis is unchanged — only the unit moved.
    after = engine.replay(db_session.query(Transaction).all())
    assert after.positions["DIS"].cost_basis == pytest.approx(before.positions["DIS"].cost_basis)
    assert after.positions["DIS"].quantity == pytest.approx(before.positions["DIS"].quantity * 2 - 3)

    orders = {(o.side, o.status): o for o in db_session.query(OpenOrder).all()}
    assert (orders[("BUY", "open")].quantity, orders[("BUY", "open")].limit_price) == (4, 45)
    assert (orders[("SELL", "open")].quantity, orders[("SELL", "open")].limit_price) == (2, None)
    assert (orders[("BUY", "cancelled")].quantity, orders[("BUY", "cancelled")].limit_price) == (2, 80)

    alerts = {(a.ticker, a.rule): a for a in db_session.query(Alert).all()}
    assert alerts[("DIS", AlertRule.PRICE_BELOW)].threshold == 45
    assert alerts[("DIS", AlertRule.PRICE_ABOVE)].threshold == 65
    assert alerts[("DIS", AlertRule.PRICE_ABOVE)].triggered_price == 65.5
    assert alerts[("DIS", AlertRule.DAY_LOSS)].threshold == 5  # unitless
    assert alerts[("MSFT", AlertRule.PRICE_BELOW)].threshold == 280

    targets = {w.ticker: w.target_price for w in db_session.query(WatchlistItem).all()}
    assert targets == {"DIS": 47.5, "MSFT": 290}

    calls = {(c.report_id, c.action): c for c in db_session.query(AdviceCall).all()}
    assert (calls[(1, "buy")].price_at_call, calls[(1, "buy")].level) == (52, 49)
    assert (calls[(1, "trim")].price_at_call, calls[(1, "trim")].level) == (None, None)
    assert calls[(2, "buy")].price_at_call == 52  # made after the split

    # The price store forgets the ticker entirely — rows and depth memo —
    # so the next read refetches the adjusted history from scratch.
    assert db_session.query(PriceBar).filter_by(ticker="DIS").count() == 0
    assert db_session.query(PriceBar).filter_by(ticker="MSFT").count() == 1
    assert "DIS" not in price_store._earliest_requested
    # ...and market_data's cached close frames with DIS in them go too, or
    # history/performance/advice would keep reading the old basis from
    # memory for HISTORY_TTL with nothing refilling the store.
    assert list(market_data._cache) == ["closes:MSFT:2026-01-01"]


def test_reverse_split_and_committed_once(db_session, monkeypatch):
    """A 1-for-2: quantities halve, prices double, and the whole change is
    visible from a fresh session (committed) — not just the identity map."""
    monkeypatch.setattr(price_store, "_earliest_requested", {})
    seed(db_session)
    result = corporate_actions.apply_split(db_session, "DIS", 0.5, SPLIT_DAY)
    assert result["transactions_adjusted"] == 3
    db_session.expire_all()
    buy = db_session.query(Transaction).filter_by(ticker="DIS", date=date(2026, 6, 1)).one()
    assert (buy.quantity, buy.price) == (5, 200)
    assert buy.notes.endswith("split 1-for-2 applied 2026-09-15")
    assert db_session.query(WatchlistItem).filter_by(ticker="DIS").one().target_price == 190


def test_apply_split_rejects_bad_input_and_unknown_ticker(db_session):
    seed(db_session)
    for ratio in (0, -2, 1):
        with pytest.raises(ValueError):
            corporate_actions.apply_split(db_session, "DIS", ratio, SPLIT_DAY)
    with pytest.raises(LookupError):
        corporate_actions.apply_split(db_session, "NVDA", 2, SPLIT_DAY)
    # Nothing moved on the rejected calls.
    assert db_session.query(Transaction).filter_by(ticker="DIS", date=date(2026, 6, 1)).one().quantity == 10
    assert db_session.query(PriceBar).filter_by(ticker="DIS").count() == 2


def test_split_request_validation():
    ok = SplitRequest(ticker=" dis ", ratio=2, effective_date=SPLIT_DAY)
    assert ok.ticker == "DIS"
    for bad in ({"ratio": 1}, {"ratio": 0}, {"ratio": -1}, {"ticker": ""}):
        with pytest.raises(ValidationError):
            SplitRequest(**{"ticker": "DIS", "ratio": 2, "effective_date": SPLIT_DAY, **bad})


def test_split_route_maps_errors_and_returns_the_counts(db_session, monkeypatch):
    monkeypatch.setattr(price_store, "_earliest_requested", {})
    seed(db_session)
    with pytest.raises(HTTPException) as exc:
        apply_split_route(SplitRequest(ticker="NVDA", ratio=2, effective_date=SPLIT_DAY), db_session)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        apply_split_route(
            SplitRequest(ticker="DIS", ratio=2, effective_date=date.today() + timedelta(days=1)),
            db_session,
        )
    assert exc.value.status_code == 422

    result = apply_split_route(SplitRequest(ticker="DIS", ratio=2, effective_date=SPLIT_DAY), db_session)
    assert result["transactions_adjusted"] == 3
    assert result["price_bars_purged"] == 2
    assert result["ticker"] == "DIS"
