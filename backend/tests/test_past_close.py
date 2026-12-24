"""The past closing price that prefills a trade of that day: what the share
really closed at, on the share count the book uses for that day."""
from datetime import date

import pandas as pd
import pytest
import yfinance as yf
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import SplitDecision, Transaction, TxType
from app.services import corporate_actions, market_data

client = TestClient(app)
DAY = date(2024, 3, 8)        # a Friday
SPLIT_DAY = date(2024, 6, 3)


def frame(rows):
    """Yahoo's daily frame: {day: (close, split ratio or 0)}."""
    index = pd.DatetimeIndex([pd.Timestamp(d) for d in rows]).tz_localize("America/New_York")
    return pd.DataFrame(
        {"Close": [c for c, _ in rows.values()], "Stock Splits": [r for _, r in rows.values()]},
        index=index,
    )


@pytest.fixture
def yahoo(monkeypatch):
    """Yahoo's answers by ticker; ``asked`` records each request."""
    state = {"frames": {}, "info": {}, "asked": []}

    class FakeTicker:
        def __init__(self, ticker):
            self.ticker = ticker

        def history(self, **kwargs):
            state["asked"].append((self.ticker, kwargs))
            answer = state["frames"].get(self.ticker, pd.DataFrame())
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(yf, "Ticker", FakeTicker)
    monkeypatch.setattr(market_data, "_cache", {})
    monkeypatch.setattr(market_data, "get_info", lambda t: state["info"].get(t, {"currency": "USD"}))
    return state


def ask(ticker, day=DAY):
    r = client.get(f"/api/portfolio/close/{ticker}", params={"day": day.isoformat()})
    assert r.status_code == 200, r.text
    return r.json()


def book(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def test_the_close_of_the_day_without_the_dividend_adjustment(yahoo):
    yahoo["frames"]["AAA"] = frame({"2024-03-07": (50.0, 0), "2024-03-08": (51.5, 0), "2024-03-11": (60.0, 0)})
    out = ask("aaa")
    assert out == {
        "ticker": "AAA", "day": "2024-03-08", "price": 51.5, "currency": "USD",
        "before_splits": [], "after_splits": [],
    }
    _, asked = yahoo["asked"][0]
    assert asked["auto_adjust"] is False and asked["actions"] is True


def test_a_weekend_takes_the_session_before_it_and_says_so(yahoo):
    yahoo["frames"]["AAA"] = frame({"2024-03-08": (51.5, 0), "2024-03-11": (60.0, 0)})
    out = ask("AAA", date(2024, 3, 10))
    assert (out["day"], out["price"]) == ("2024-03-08", 51.5)


def test_a_later_split_is_taken_back_out(yahoo):
    # Yahoo divides the old close by the 4-for-1; the broker's note says 200.
    yahoo["frames"]["AAA"] = frame({"2024-03-08": (50.0, 0), "2024-06-03": (55.0, 4.0)})
    out = ask("AAA")
    assert out["price"] == 200.0
    assert (out["before_splits"], out["after_splits"]) == (["4-for-1"], [])


def test_the_split_day_itself_is_on_the_new_count(yahoo):
    yahoo["frames"]["AAA"] = frame({"2024-05-31": (54.0, 0), "2024-06-03": (55.0, 4.0)})
    assert ask("AAA", SPLIT_DAY)["price"] == 55.0


def test_a_split_the_book_already_includes_stays_in(yahoo):
    book(
        Transaction(ticker="AAA", type=TxType.BUY, date=date(2024, 1, 5), quantity=8, price=45.0),
        SplitDecision(ticker="AAA", effective_date=SPLIT_DAY, ratio=4.0, status="applied"),
    )
    yahoo["frames"]["AAA"] = frame({"2024-03-08": (50.0, 0), "2024-06-03": (55.0, 4.0)})
    out = ask("AAA")
    assert out["price"] == 50.0
    assert (out["before_splits"], out["after_splits"]) == ([], ["4-for-1"])


def test_a_dismissed_split_is_not_in_the_book(yahoo):
    book(SplitDecision(ticker="AAA", effective_date=SPLIT_DAY, ratio=4.0, status="dismissed"))
    yahoo["frames"]["AAA"] = frame({"2024-03-08": (50.0, 0), "2024-06-03": (55.0, 4.0)})
    assert ask("AAA")["price"] == 200.0


def test_an_applied_split_yahoo_does_not_list_goes_in(db_session):
    db_session.add(SplitDecision(ticker="AAA", effective_date=SPLIT_DAY, ratio=2.0, status="applied"))
    db_session.commit()
    assert corporate_actions.price_on_book_count(db_session, "AAA", DAY, 90.0, []) == (45.0, [], [2.0])


def test_a_split_recorded_some_days_off_yahoos_date_counts_once(db_session):
    # Yahoo has it on the Monday, the book on the Wednesday; a Tuesday trade
    # is on the new count in Yahoo's close already.
    db_session.add(SplitDecision(ticker="AAA", effective_date=date(2024, 6, 5), ratio=2.0, status="applied"))
    db_session.commit()
    price, undone, _ = corporate_actions.price_on_book_count(
        db_session, "AAA", date(2024, 6, 4), 55.0, [(SPLIT_DAY, 2.0)]
    )
    assert (price, undone) == (55.0, [])


def test_pence_become_pounds(yahoo):
    yahoo["info"]["BBB.L"] = {"currency": "GBp"}
    yahoo["frames"]["BBB.L"] = frame({"2024-03-08": (1234.0, 0)})
    out = ask("BBB.L")
    assert (out["price"], out["currency"]) == (12.34, "GBP")


def test_todays_bar_is_not_a_close(yahoo):
    today = pd.Timestamp.now(tz="America/New_York").date()
    before = today - pd.Timedelta(days=1)
    yahoo["frames"]["AAA"] = frame({before.isoformat(): (10.0, 0), today.isoformat(): (99.0, 0)})
    assert ask("AAA", today)["price"] == 10.0


@pytest.mark.parametrize("answer", [pd.DataFrame(), RuntimeError("down")])
def test_no_answer_is_an_empty_one_not_an_error(yahoo, answer):
    yahoo["frames"]["AAA"] = answer
    out = ask("AAA")
    assert (out["day"], out["price"], out["currency"]) == (None, None, "USD")


def test_a_half_typed_year_asks_nobody(yahoo):
    assert ask("AAA", date(202, 3, 8))["price"] is None
    assert yahoo["asked"] == []
