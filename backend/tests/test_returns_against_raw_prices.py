"""The performance line against a second, separate calculation.

Random books of three names: dividends recorded on their ex-dates, splits typed
as extra shares (or not at all, when the name was already sold), deposits,
swaps and partial sales. The expected line comes from the raw prices and the
shares of each day; the app only gets what it really has: the log, Yahoo's
adjusted closes, and the listed dividends and splits."""
import random
from datetime import date, timedelta

import pandas as pd
import pytest

from app.database import SessionLocal
from app.models import DividendEvent, PriceBar, SplitEvent, Transaction, TxType
from app.services import portfolio as engine

NAMES = ("AAA", "BBB", "CCC")


def _weekdays(n: int) -> list[date]:
    out, day = [], date.today() - timedelta(days=1)
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day -= timedelta(days=1)
    return out[::-1]


class _Book:
    def __init__(self, seed: int):
        self.rnd = rnd = random.Random(seed)
        self.days = _weekdays(70)
        self.raw: dict[str, list[float]] = {}
        self.dividends: dict[str, dict[int, float]] = {}
        self.split: dict[str, tuple[int, int] | None] = {}
        for t in NAMES:
            price, paid = rnd.uniform(20, 300), {}
            split = (rnd.randint(15, 50), rnd.choice([2, 3, 4])) if rnd.random() < 0.6 else None
            closes = []
            for i in range(len(self.days)):
                if split and i == split[0]:
                    price /= split[1]
                if i and rnd.random() < 0.05:
                    paid[i] = price * rnd.choice([0.0015, 0.004, 0.012])
                    price -= paid[i]
                price *= 1 + rnd.gauss(0.0004, 0.015)
                closes.append(price)
            self.raw[t], self.dividends[t], self.split[t] = closes, paid, split
        self.txs: list[Transaction] = []
        self.held = dict.fromkeys(NAMES, 0.0)
        self.expected = [100.0]
        self._live()

    def _add(self, ticker, kind, i, quantity, price):
        self.txs.append(Transaction(
            id=len(self.txs) + 1, ticker=ticker, type=kind, date=self.days[i],
            quantity=quantity, price=price, fees=0.0, notes="",
        ))

    def _trade(self, ticker, i, amount=None, share=None) -> float:
        """Buy for `amount`, or sell `share` of the position, near the close.
        Returns the money that went in (negative: out)."""
        price = self.raw[ticker][i] * self.rnd.uniform(0.99, 1.01)
        quantity = amount / price if amount else self.held[ticker] * share
        self._add(ticker, TxType.BUY if amount else TxType.SELL, i, quantity, price)
        self.held[ticker] += quantity if amount else -quantity
        return quantity * price * (1 if amount else -1)

    def _live(self):
        rnd, before = self.rnd, 0.0
        for i in range(len(self.days)):
            net = received = 0.0
            for t in NAMES:
                if i in self.dividends[t] and self.held[t] > 0:
                    cash = self.held[t] * self.dividends[t][i]
                    self._add(t, TxType.DIVIDEND, i, 0.0, cash)
                    received += cash
                if self.split[t] and i == self.split[t][0] and self.held[t] > 0:
                    extra = self.held[t] * (self.split[t][1] - 1)
                    self._add(t, TxType.BUY, i, extra, 0.01)
                    self.held[t] += extra
            near_split = any(s and abs(i - s[0]) <= 4 for s in self.split.values())
            roll = rnd.random()
            if i == 0:
                for t in NAMES:
                    net += self._trade(t, i, amount=rnd.uniform(200, 2000))
            elif near_split:
                pass
            elif roll < 0.10:
                net += self._trade(rnd.choice(NAMES), i, amount=rnd.uniform(100, 20000))
            elif roll < 0.18:
                old, new = rnd.sample(NAMES, 2)
                if self.held[old] > 1e-6:
                    out = self._trade(old, i, share=rnd.choice([0.5, 1.0]))
                    net += out + self._trade(new, i, amount=-out)
            elif roll < 0.23:
                name = rnd.choice(NAMES)
                if self.held[name] > 1e-6 and sum(q > 1e-6 for q in self.held.values()) > 1:
                    net += self._trade(name, i, share=0.3)
            value = sum(self.held[t] * self.raw[t][i] for t in NAMES)
            if i:
                new_money = max(net, 0.0)
                day = (value + received - net + new_money) / (before + new_money)
                self.expected.append(self.expected[-1] * day)
            before = value

    def as_yahoo_has_it(self, ticker):
        """(adjusted closes, [(ex-date, amount on today's share count)])."""
        split, factor, events = self.split[ticker], 1.0, []
        on_todays_count = [
            p / (split[1] if split and i < split[0] else 1) for i, p in enumerate(self.raw[ticker])
        ]
        closes = [0.0] * len(self.days)
        for i in range(len(self.days) - 1, -1, -1):
            closes[i] = on_todays_count[i] * factor
            if i in self.dividends[ticker]:
                amount = self.dividends[ticker][i] / (split[1] if split and i < split[0] else 1)
                events.append((self.days[i], amount))
                factor *= 1 - amount / on_todays_count[i - 1]
        return closes, events


@pytest.mark.parametrize("seed", range(16))
def test_the_performance_line_is_the_true_return(stub_market, seed):
    book = _Book(seed)
    frame = {"SPY": [400.0] * len(book.days)}
    with SessionLocal() as db:
        for t in NAMES:
            frame[t], events = book.as_yahoo_has_it(t)
            db.add_all(PriceBar(ticker=t, date=d, close=c) for d, c in zip(book.days, frame[t]))
            db.add_all(DividendEvent(ticker=t, ex_date=d, amount=a, currency="") for d, a in events)
            if book.split[t]:
                day, ratio = book.split[t]
                db.add(SplitEvent(ticker=t, date=book.days[day], ratio=ratio))
        db.commit()
    stub_market["closes"] = pd.DataFrame(frame, index=pd.to_datetime(book.days))

    line = [p.portfolio for p in engine.build_performance(book.txs)]
    # The app rounds to cents; a token price of 0.01 a share is not nothing.
    assert line == pytest.approx(book.expected, rel=5e-4)
    report = engine.build_contribution(book.txs)
    assert report["sum_pp"] == pytest.approx(report["twr_pct"], abs=0.02)
