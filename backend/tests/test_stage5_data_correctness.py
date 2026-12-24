"""Stage 5 (data correctness): a London ticker's currency is stored, never
guessed into a division (A4); decimal commas in a hand-made CSV (A9); a
failed Discord push is retried (B4); the WHAT CHANGED holdings-value line
starts from the previous report's own value (B6); the price store writes in
chunks (B8). Every ticker here is made up."""
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import OperationalError

from app.database import Base, SessionLocal
from app.main import app
from app.models import (
    Alert,
    AlertRule,
    PriceBar,
    Setting,
    Snapshot,
    TickerMeta,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.services import advisor, fx, importer, maintenance, market_data, notify, price_store
from app.services import alerts as alert_engine
from app.services.clock import local_date_of_utc, local_time_of_utc
from app.services.quotes import close_state, display_currency, quote_state
from tests.test_advisor import age_all_timestamps, seed_portfolio, seed_prev_report

client = TestClient(app)


# ---------- B8: the price store writes in chunks ----------


def _bars(tickers: list[str], days: int, base: float = 100.0) -> pd.DataFrame:
    idx = pd.bdate_range("2000-01-03", periods=days)
    return pd.DataFrame(
        {t: base + np.arange(days, dtype=float) + i for i, t in enumerate(tickers)},
        index=idx,
    )


def _price_inserts(db):
    """Record the row count of every INSERT INTO price_history the session's
    engine runs (5 bound values per row), whatever SQLite build is below."""
    rows: list[int] = []

    def spy(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO PRICE_HISTORY"):
            rows.append(len(parameters) // 5)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", spy)
    return rows, lambda: event.remove(engine, "before_cursor_execute", spy)


def test_upsert_of_ten_thousand_rows_lands_in_chunks_of_500():
    closes = _bars(["AAA", "BBB", "CCC", "DDD", "EEE"], 2000)  # 10,000 rows
    with SessionLocal() as db:
        rows, stop = _price_inserts(db)
        try:
            price_store._upsert(db, closes)
            db.commit()
        finally:
            stop()
        assert db.scalar(select(func.count()).select_from(PriceBar)) == 10_000
    assert sum(rows) == 10_000
    # A SQLite build with a high variable limit would take one statement:
    # the chunking itself is what is pinned.
    assert max(rows) <= price_store.UPSERT_CHUNK_ROWS == 500


def test_second_upsert_updates_closes_and_keeps_a_stored_range():
    closes = _bars(["AAA"], 1200)
    lows, highs = closes - 1.0, closes + 1.0
    with SessionLocal() as db:
        price_store._upsert(db, closes, lows, highs)
        db.commit()
        # The refetch comes back without ranges: closes move, ranges stay.
        price_store._upsert(db, closes * 2)
        db.commit()
        bars = db.scalars(select(PriceBar).order_by(PriceBar.date)).all()
    assert len(bars) == 1200
    first, last = bars[0], bars[-1]
    assert first.close == pytest.approx(200.0)
    assert (first.low, first.high) == (pytest.approx(99.0), pytest.approx(101.0))
    assert last.close == pytest.approx(2 * (100.0 + 1199))
    assert last.low == pytest.approx(100.0 + 1199 - 1)


# ---------- A9: decimal commas in a hand-made CSV ----------

COMMA_CASES = [
    ("0,125", 0.125),        # whole part 0: always a decimal
    ("1,2345", 1.2345),      # not three digits after the comma: a decimal
    ("12,5", 12.5),
    ("12,34567", 12.34567),
    ("-0,5", -0.5),
    (",5", 0.5),             # an empty whole part reads as 0
    ("0,000", 0.0),
    ("1,234", 1234.0),       # one comma, three digits, non-zero whole: thousands
    ("12,345", 12345.0),
    ("1,234,567", 1234567.0),  # two or more commas: thousands
    ("1,2,3", 123.0),
    # With a dot, or both separators: as before.
    ("1,234.56", 1234.56),
    ("1.234,56", 1234.56),
    ("0.125", 0.125),
    ("USD 1,234.5", 1234.5),
    ("EUR 12,5", 12.5),
]


@pytest.mark.parametrize("text, expected", COMMA_CASES)
def test_parse_money_comma_rule(text, expected):
    assert importer._parse_money(text) == pytest.approx(expected)


@pytest.mark.parametrize("text, expected", [(t, v) for t, v in COMMA_CASES if v])
def test_parse_money_comma_rule_negatives(text, expected):
    if text.startswith(("USD ", "EUR ")):
        negative = text[:4] + "-" + text[4:]
    else:
        negative = text if text.startswith("-") else "-" + text
    want = expected if text.startswith("-") else -expected
    assert importer._parse_money(negative) == pytest.approx(want)


GENERIC_HEAD = "date,ticker,type,quantity,price,fees\n"
REVOLUT_HEAD = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"


def _generic(qty: str) -> str:
    return GENERIC_HEAD + f'2026-01-05,AAA,BUY,"{qty}",10,0\n'


def _revolut(qty: str) -> str:
    return REVOLUT_HEAD + (
        f'2026-01-05T10:00:00Z,AAA,BUY - MARKET,"{qty}",USD 10,USD 12340,USD,1.0\n'
    )


def _comma_flags(result) -> list[str]:
    return [w for w in result.warnings if "thousands separator" in w]


@pytest.mark.parametrize("build", [_generic, _revolut])
def test_a_comma_quantity_of_a_thousand_or_more_is_flagged(build):
    result = importer.parse_statement(build("1,234"))
    (row,) = result.rows
    assert row.quantity == 1234.0  # still imported, as read
    (flag,) = _comma_flags(result)
    assert flag.startswith("Line 2: quantity '1,234' was read as 1234 ")
    assert flag.endswith("write it with a dot: 1.234")


@pytest.mark.parametrize("build", [_generic, _revolut])
@pytest.mark.parametrize("qty", ["1234", "1,234.0", "12,5", "0,125", "999"])
def test_no_flag_without_a_comma_only_quantity_of_a_thousand(build, qty):
    result = importer.parse_statement(build(qty))
    assert len(result.rows) == 1
    assert _comma_flags(result) == []


def test_the_flag_reaches_the_import_preview():
    content = _generic("12,345") + '2026-01-06,BBB,BUY,"12,5",10,0\n'
    res = client.post("/api/portfolio/import/preview", json={"content": content})
    assert res.status_code == 200
    body = res.json()
    assert [t["quantity"] for t in body["transactions"]] == [12345.0, 12.5]
    assert [w for w in body["warnings"] if "thousands separator" in w] == [
        "Line 2: quantity '12,345' was read as 12345 (a comma before exactly "
        "three digits is a thousands separator). If you meant a decimal, write "
        "it with a dot: 12.345"
    ]


# ---------- B6: holdings value then -> now starts from the previous report ----------
#
# seed_portfolio prices the book at 8 AAPL x 180 + 4 MSFT x 350 = 2,840.00 USD.


def _value_line(db) -> str:
    digest = advisor.build_digest(db, "review")
    changed = digest.split("WHAT CHANGED since")[1].split("HOLDINGS (by weight")[0]
    (line,) = [x for x in changed.splitlines() if x.startswith("Holdings value then -> now")]
    return line


def _same_day_pair(db, stub_market, prev_digest: str) -> datetime:
    """A previous review written a few minutes ago with ``prev_digest``, and a
    snapshot on its day worth 2,000.00 USD (just after midnight)."""
    seed_portfolio(db, stub_market)
    prev_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    age_all_timestamps(db, prev_at - timedelta(days=1))
    seed_prev_report(db, "review", prev_at, digest=prev_digest)
    db.add(Snapshot(date=local_date_of_utc(prev_at.replace(tzinfo=None)), currency="USD",
                    total_value=2000.0, cost_basis=1500.0))
    db.commit()
    return prev_at


def _digest_head(value: str, base: str = "USD") -> str:
    return (
        f"PORTFOLIO DIGEST — {date.today().isoformat()}, base currency {base}\n\nTOTALS\n"
        f"Holdings value: {value} {base} across 2 positions | invested capital: "
        f"1,500.00 {base}\n"
    )


def test_second_report_of_the_day_starts_from_the_first_reports_value(db_session, stub_market):
    prev_at = _same_day_pair(db_session, stub_market, _digest_head("2,500.00"))
    stamp = prev_at.astimezone().strftime("%Y-%m-%d %H:%M")  # the app's local time
    assert _value_line(db_session) == (
        "Holdings value then -> now: 2,500.00 -> 2,840.00 USD (13.60%), "
        f"then = the previous report's own value at {stamp}"
    )


@pytest.mark.parametrize("prev_digest", [
    "d",                                   # no TOTALS at all
    _digest_head("n/a"),                   # a value line with no number
    _digest_head("0.00"),                  # not positive
    _digest_head("2,500.00", base="EUR"),  # another base currency
    # A holding had no live price: that value left it out.
    _digest_head("2,500.00") + "No live price for: BBB — excluded from value figures above\n",
])
def test_value_line_falls_back_to_the_snapshot(db_session, stub_market, prev_digest):
    prev_at = _same_day_pair(db_session, stub_market, prev_digest)
    day = local_date_of_utc(prev_at.replace(tzinfo=None)).isoformat()
    assert _value_line(db_session) == (
        "Holdings value then -> now: 2,000.00 -> 2,840.00 USD (42.00%), "
        f"then-snapshot {day}"
    )


# ---------- A4: a London ticker's currency is stored, never guessed ----------
#
# Three London listings: an ETF quoted in pounds, one quoted in dollars, and
# a stock quoted in pence. Each is seen with Yahoo's info, with only the
# stored value (a fresh process, info missing), and with neither.

LONDON = {"POUNDS.L": "GBP", "DOLLARS.L": "USD", "PENCE.L": "GBp"}
# The same move in each listing's own quote unit: 108.02 now, 100 before.
LONDON_QUOTE = {
    "POUNDS.L": {"price": 108.02, "prev_close": 100.0, "close": 108.02, "session": "closed"},
    "DOLLARS.L": {"price": 108.02, "prev_close": 100.0, "close": 108.02, "session": "closed"},
    "PENCE.L": {"price": 10802.0, "prev_close": 10000.0, "close": 10802.0, "session": "closed"},
}
SHOWN_AS = {"POUNDS.L": "GBP", "DOLLARS.L": "USD", "PENCE.L": "GBP"}
SOURCES = ["info", "stored", "neither"]


def store_currency(**by_ticker: str) -> None:
    """Rows in ticker_meta as an earlier process left them, and a fresh
    in-memory copy (this process has not seen Yahoo's info)."""
    with SessionLocal() as db:
        for ticker, ccy in by_ticker.items():
            db.merge(TickerMeta(ticker=ticker, currency=ccy))
        db.commit()
    fx.forget_stored()


def stored_rows() -> dict[str, str]:
    with SessionLocal() as db:
        return dict(db.execute(select(TickerMeta.ticker, TickerMeta.currency)).all())


def _prepare(ticker: str, source: str) -> dict:
    """The info dict the caller has for ``ticker`` under ``source``."""
    if source == "info":
        return {"currency": LONDON[ticker]}
    if source == "stored":
        store_currency(**{ticker: LONDON[ticker]})
    return {}


@pytest.mark.parametrize("ticker", list(LONDON))
@pytest.mark.parametrize("source", SOURCES)
def test_quote_state_for_each_london_listing(ticker, source):
    info = _prepare(ticker, source)
    ccy, price, day_pct = quote_state(ticker, LONDON_QUOTE[ticker], info)
    close, session = close_state(ticker, LONDON_QUOTE[ticker], info)
    if source == "neither":
        # Unpriced: no number converted on a guess, either way.
        assert (ccy, price, day_pct, close) == ("GBP", None, None, None)
    else:
        assert ccy == SHOWN_AS[ticker]
        assert price == pytest.approx(108.02)
        assert close == pytest.approx(108.02)
        assert day_pct == pytest.approx(8.02)
    assert session == "closed"


def test_ticker_currency_lookup_order():
    store_currency(**{"POUNDS.L": "GBP"})
    # Yahoo's info wins over the stored value...
    assert fx.ticker_currency("POUNDS.L", {"currency": "USD"}) == "USD"
    # ...and the process uses what it reported at once (stored on the next save).
    assert fx.ticker_currency("POUNDS.L", {}) == "USD"
    assert stored_rows() == {"POUNDS.L": "GBP"}
    # Neither, on London: the unit is unknown; normalize gives no number.
    assert fx.ticker_currency("OTHER.L", {}) == fx.GBP_UNIT_UNKNOWN
    assert fx.normalize(fx.GBP_UNIT_UNKNOWN, 123.0) == ("GBP", None)
    assert display_currency("OTHER.L", {}) == "GBP"


def test_non_london_ticker_with_neither_keeps_the_suffix_guess():
    assert fx.ticker_currency("BBB.DE", {}) == "EUR"
    assert fx.ticker_currency("AAA", {}) == "USD"
    ccy, price, day_pct = quote_state("AAA", {"price": 110.0, "prev_close": 100.0}, {})
    assert (ccy, price) == ("USD", 110.0)
    assert day_pct == pytest.approx(10.0)
    # A stored value still comes before the suffix guess.
    store_currency(**{"BBB.DE": "USD"})
    assert fx.ticker_currency("BBB.DE", {}) == "USD"


def test_a_currency_is_written_only_when_new_or_changed(monkeypatch):
    writes: list[int] = []
    real_save = fx.save_reported
    for _ in range(3):  # three requests in one process
        quote_state("POUNDS.L", LONDON_QUOTE["POUNDS.L"], {"currency": "GBP"})
    assert stored_rows() == {}  # nothing written from a caller's thread
    writes.append(real_save())
    writes.append(real_save())  # nothing new: no write
    quote_state("POUNDS.L", LONDON_QUOTE["POUNDS.L"], {"currency": "GBP"})
    writes.append(real_save())  # the same value again: still none
    assert writes == [1, 0, 0]
    assert stored_rows() == {"POUNDS.L": "GBP"}
    # Yahoo later reports another currency: the stored value follows.
    fx.ticker_currency("POUNDS.L", {"currency": "USD"})
    assert real_save() == 1
    assert stored_rows() == {"POUNDS.L": "USD"}
    # FX pairs get no row.
    fx.ticker_currency("GBPUSD=X", {"currency": "USD"})
    assert real_save() == 0


def _seed_london_buys() -> None:
    """A buy of each London listing entered in its main unit (92, or 0.92
    pounds for the pence stock) and a last stored close of 108.02 in its
    quote unit (108.02 pence for the pence stock): +17.41% each."""
    with SessionLocal() as db:
        for ticker in LONDON:
            price = 0.92 if ticker == "PENCE.L" else 92.0
            db.add(Transaction(ticker=ticker, type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=10, price=price))
            db.add(PriceBar(ticker=ticker, date=date(2026, 2, 2), close=108.02))
        db.commit()


@pytest.mark.parametrize("source", SOURCES)
def test_transactions_since_figures(source, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("the Transactions list must stay offline")

    monkeypatch.setattr(market_data, "get_info", no_network)
    monkeypatch.setattr(market_data, "get_quotes", no_network)
    _seed_london_buys()
    if source == "info":  # an online path saw Yahoo's info earlier this process
        for ticker, ccy in LONDON.items():
            fx.ticker_currency(ticker, {"currency": ccy})
    elif source == "stored":
        store_currency(**LONDON)

    rows = {r["ticker"]: r for r in client.get("/api/portfolio/transactions").json()}
    for ticker in LONDON:
        if source == "neither":
            # Never -98.83% (the pounds ETF divided by 100), never a guess.
            assert rows[ticker]["since_pct"] is None
            assert rows[ticker]["currency"] == "GBP"
        else:
            assert rows[ticker]["since_pct"] == pytest.approx(17.41)  # 92 -> 108.02
            assert rows[ticker]["currency"] == SHOWN_AS[ticker]


@pytest.mark.parametrize("source", SOURCES)
def test_export_labels_each_london_listing(source):
    _seed_london_buys()
    if source == "info":
        for ticker, ccy in LONDON.items():
            fx.ticker_currency(ticker, {"currency": ccy})
    elif source == "stored":
        store_currency(**LONDON)
    lines = client.get("/api/portfolio/export.csv").text.splitlines()[1:]
    labels = {line.split(",")[1]: line.split(",")[7] for line in lines}
    expected = {t: "GBP" for t in LONDON} if source == "neither" else SHOWN_AS
    assert labels == expected


def test_unknown_unit_holding_is_unpriced_not_divided(stub_market):
    """Holdings and history treat a London name with neither source as
    unpriced; with the stored value they price it exactly as the old suffix
    guess did when the guess was right (pence)."""
    from app.services import portfolio as engine

    txs = [Transaction(id=1, ticker="PENCE.L", type=TxType.BUY, date=date(2026, 1, 5),
                       quantity=10, price=0.92, fees=0.0)]
    stub_market["quotes"]["PENCE.L"] = LONDON_QUOTE["PENCE.L"]
    stub_market["quotes"]["GBPUSD=X"] = {"price": 1.25, "prev_close": 1.25}
    idx = pd.bdate_range("2026-01-05", periods=5)
    stub_market["closes"] = pd.DataFrame({"PENCE.L": [9200.0, 9500.0, 9800.0, 10500.0, 10802.0],
                                          "SPY": [500.0] * 5}, index=idx)

    (h,) = engine.build_holdings(txs, base_currency="GBP")
    assert h.last_price is None and h.market_value is None
    assert engine.build_summary(txs, base_currency="GBP").unpriced_tickers == ["PENCE.L"]
    # Left out of the value like a ticker with no closes, not valued on a guess.
    assert [p.value for p in engine.build_history(txs, base_currency="GBP")] == [0.0] * 5

    store_currency(**{"PENCE.L": "GBp"})
    (h,) = engine.build_holdings(txs, base_currency="GBP")
    assert h.last_price == pytest.approx(108.02)
    assert h.market_value == pytest.approx(1080.2)
    history = engine.build_history(txs, base_currency="GBP")
    assert [round(p.value, 2) for p in history] == [920.0, 950.0, 980.0, 1050.0, 1080.2]


def test_an_anchor_level_is_not_converted_on_a_guess():
    from app.services import alerts

    assert alerts.level_threshold("PENCE.L", 10802.0) is None
    store_currency(**{"PENCE.L": "GBp", "POUNDS.L": "GBP"})
    assert alerts.level_threshold("PENCE.L", 10802.0) == pytest.approx(108.02)
    assert alerts.level_threshold("POUNDS.L", 108.02) == pytest.approx(108.02)


def test_one_refresh_fills_the_table_for_every_tracked_symbol(monkeypatch):
    from app.services import maintenance

    info = {**{t: {"currency": c} for t, c in LONDON.items()},
            "AAA": {"currency": "USD"}, "BBB.DE": {"currency": "EUR"},
            "SPY": {"currency": "USD"}, "OLD.L": {"currency": "GBp"}}
    asked: list[str] = []

    def fake_info(ticker):
        asked.append(ticker)
        return info.get(ticker, {})

    monkeypatch.setattr(market_data, "get_info", fake_info)
    monkeypatch.setattr(market_data, "get_quotes", lambda symbols, fresh=False: {})
    monkeypatch.setattr(price_store, "get_closes", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(price_store, "verify_against_quotes", lambda *a, **k: [])
    monkeypatch.setattr(price_store, "verify_recent", lambda *a, **k: {})
    with SessionLocal() as db:
        for ticker in [*LONDON, "AAA"]:
            db.add(Transaction(ticker=ticker, type=TxType.BUY, date=date(2026, 1, 5),
                               quantity=1, price=10))
        # An exited name: bought and sold, no longer tracked.
        db.add(Transaction(ticker="OLD.L", type=TxType.BUY, date=date(2026, 1, 5),
                           quantity=1, price=10))
        db.add(Transaction(ticker="OLD.L", type=TxType.SELL, date=date(2026, 1, 6),
                           quantity=1, price=11))
        db.add(WatchlistItem(ticker="BBB.DE"))
        db.commit()
        tracked, pairs, _ = maintenance.tracked_symbols(db)
    asked.clear()

    maintenance.refresh_market_data()

    rows = stored_rows()
    assert set(tracked) <= set(rows)
    assert rows == {**LONDON, "AAA": "USD", "BBB.DE": "EUR", "SPY": "USD", "OLD.L": "GBp"}
    assert not any(t.endswith("=X") for t in rows) and pairs
    # A fresh process: the next refresh finds every row stored and asks
    # Yahoo's info for nothing beyond what tracked_symbols reads anyway.
    fx.forget_stored()
    asked.clear()
    assert maintenance.store_currencies(tracked + ["OLD.L"]) == 0
    assert asked == []


def test_refresh_asks_only_for_missing_currencies_and_retries_a_failure(monkeypatch):
    from app.services import maintenance

    store_currency(**{"POUNDS.L": "GBP"})
    asked: list[str] = []
    answers = {"DOLLARS.L": [{}, {"currency": "USD"}]}  # a failed answer, then one

    def fake_info(ticker):
        asked.append(ticker)
        return answers[ticker].pop(0)

    monkeypatch.setattr(market_data, "get_info", fake_info)
    assert maintenance.store_currencies(["POUNDS.L", "DOLLARS.L"]) == 0
    assert asked == ["DOLLARS.L"]
    assert maintenance.store_currencies(["POUNDS.L", "DOLLARS.L"]) == 1
    assert asked == ["DOLLARS.L", "DOLLARS.L"]
    assert stored_rows() == {"POUNDS.L": "GBP", "DOLLARS.L": "USD"}


# ---------- B4: a failed Discord push is retried ----------

WEBHOOK = "https://discord.com/api/webhooks/123/secret-token"


def _discord_on(url: str = WEBHOOK, enabled: bool = True) -> None:
    with SessionLocal() as db:
        db.merge(Setting(key="discord_webhook_url", value=url))
        db.merge(Setting(key="discord_alerts_enabled", value="1" if enabled else "0"))
        db.commit()


@pytest.fixture
def discord(monkeypatch):
    """Discord on, every POST recorded. state["fail"]: how many of the next
    POSTs fail (-1: all of them), with the webhook URL in the error text as
    httpx puts it there."""
    state = {"sent": [], "fail": 0}

    def fake_send(url, content):
        state["sent"].append(content)
        if state["fail"]:
            if state["fail"] > 0:
                state["fail"] -= 1
            httpx.Response(503, request=httpx.Request("POST", url)).raise_for_status()

    monkeypatch.setattr(notify, "send", fake_send)
    _discord_on()
    return state


def add_alert(**fields) -> int:
    fields.setdefault("ticker", "AAA")
    with SessionLocal() as db:
        alert = Alert(rule=AlertRule.PRICE_ABOVE, threshold=100.0, **fields)
        db.add(alert)
        db.commit()
        return alert.id


def alert_row(alert_id: int) -> Alert:
    with SessionLocal() as db:
        return db.get(Alert, alert_id)


def wait_landed(timeout: float = 5.0) -> None:
    """Every POST worker finished (and stamped what it pushed)."""
    deadline = time.monotonic() + timeout
    while notify._in_flight and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not notify._in_flight


@pytest.fixture
def crossing(stub_market):
    stub_market["quotes"]["AAA"] = {"price": 101.0, "prev_close": 99.0}
    return stub_market


def test_a_push_that_succeeds_is_stamped(crossing, discord):
    a = add_alert()
    maintenance.check_alerts()
    row = alert_row(a)
    assert row.triggered_at is not None and row.pushed_at is not None
    assert row.push_attempts == 1
    assert len(discord["sent"]) == 1 and "(delayed)" not in discord["sent"][0]
    maintenance.check_alerts()
    assert len(discord["sent"]) == 1


def test_a_fire_in_this_check_is_not_retried_in_it(crossing, discord):
    discord["fail"] = -1
    a = add_alert()
    maintenance.check_alerts()  # fires; the POST fails inside the grace wait
    assert len(discord["sent"]) == 1
    assert (alert_row(a).push_attempts, alert_row(a).pushed_at) == (1, None)


def test_a_failed_push_is_retried_by_the_next_check_marked_delayed(crossing, discord):
    discord["fail"] = 1
    a = add_alert(notes="earnings play")
    maintenance.check_alerts()
    row = alert_row(a)
    assert (row.push_attempts, row.pushed_at) == (1, None)

    maintenance.check_alerts()  # the next 15-minute check
    assert len(discord["sent"]) == 2
    first, retry = discord["sent"]
    assert retry.startswith("\U0001f514 Portfolio alert (delayed)\n")
    fired = local_time_of_utc(row.triggered_at)
    assert retry.endswith(f"(earnings play) · fired {fired:%H:%M}")
    assert first.splitlines()[1] in retry  # the same alert line, marked
    row = alert_row(a)
    assert row.push_attempts == 2 and row.pushed_at is not None
    maintenance.check_alerts()
    assert len(discord["sent"]) == 2


def test_retries_stop_after_five_attempts(crossing, discord):
    discord["fail"] = -1
    a = add_alert()
    for _ in range(8):
        maintenance.check_alerts()
    assert len(discord["sent"]) == notify.MAX_PUSH_ATTEMPTS == 5
    assert (alert_row(a).push_attempts, alert_row(a).pushed_at) == (5, None)


def test_retries_stop_after_24_hours(discord):
    now = datetime.now(timezone.utc)
    old = add_alert(triggered_at=now - timedelta(hours=25), triggered_price=101.0,
                    push_attempts=1)
    recent = add_alert(ticker="BBB", triggered_at=now - timedelta(hours=23),
                       triggered_price=101.0, push_attempts=1)
    maintenance.check_alerts()
    (message,) = discord["sent"]
    assert "**BBB**" in message and "**AAA**" not in message
    assert alert_row(old).push_attempts == 1
    assert alert_row(recent).push_attempts == 2


def test_the_polled_endpoints_never_retry(discord):
    a = add_alert(triggered_at=datetime.now(timezone.utc) - timedelta(hours=1),
                  triggered_price=101.0, push_attempts=1)
    for _ in range(3):
        assert client.get("/api/alerts").status_code == 200
        assert client.get("/api/alerts/summary").status_code == 200
    assert discord["sent"] == []
    assert alert_row(a).push_attempts == 1


@pytest.mark.parametrize("url, enabled", [(WEBHOOK, False), ("", True)])
def test_discord_off_makes_no_attempt_and_sends_nothing_later(crossing, monkeypatch, url, enabled):
    sent: list[str] = []
    monkeypatch.setattr(notify, "send", lambda u, c: sent.append(c))
    _discord_on(url=url, enabled=enabled)
    a = add_alert()
    maintenance.check_alerts()  # fires while Discord is off or has no webhook
    assert alert_row(a).triggered_at is not None and alert_row(a).push_attempts == 0
    _discord_on()  # switched on afterwards: the old trigger stays unsent
    maintenance.check_alerts()
    maintenance.check_alerts()
    assert sent == []


def test_rearming_clears_the_push_state(crossing, discord):
    a = add_alert(triggered_at=datetime.now(timezone.utc), triggered_price=101.0,
                  pushed_at=datetime.now(timezone.utc), push_attempts=2)
    assert client.post(f"/api/alerts/{a}/rearm").status_code == 200
    row = alert_row(a)
    assert (row.triggered_at, row.pushed_at, row.push_attempts) == (None, None, 0)
    # Bells and advisor anchors re-arm through the service helper.
    bell = Alert(ticker="AAA", rule=AlertRule.PRICE_BELOW, threshold=90.0,
                 triggered_at=datetime.now(timezone.utc), pushed_at=datetime.now(timezone.utc),
                 push_attempts=3)
    alert_engine._reset_trigger(bell)
    assert (bell.triggered_at, bell.pushed_at, bell.push_attempts) == (None, None, 0)
    # The next firing is pushed like a new one.
    maintenance.check_alerts()
    row = alert_row(a)
    assert row.push_attempts == 1 and row.pushed_at is not None


def test_a_first_attempt_still_in_flight_is_never_retried(crossing, discord, monkeypatch):
    """An endpoint fires the alert and its POST hangs; a check meanwhile
    must not send it again. Once that POST has failed, the next check does."""
    release = threading.Event()

    def slow_failing_send(url, content):
        discord["sent"].append(content)
        release.wait(10)
        raise httpx.ConnectError("no route to Discord")

    monkeypatch.setattr(notify, "send", slow_failing_send)
    monkeypatch.setattr(notify, "PUSH_GRACE_SECONDS", 0.05)
    a = add_alert()
    assert client.get("/api/alerts/summary").status_code == 200  # fires it
    assert alert_row(a).push_attempts == 1
    maintenance.check_alerts()  # the POST is still out
    assert len(discord["sent"]) == 1
    release.set()
    wait_landed()
    maintenance.check_alerts()
    wait_landed()
    assert len(discord["sent"]) == 2 and "(delayed)" in discord["sent"][1]
    assert alert_row(a).push_attempts == 2


def test_a_push_that_lands_after_the_grace_wait_is_still_stamped(crossing, discord, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(notify, "send", lambda url, content: release.wait(10))
    monkeypatch.setattr(notify, "PUSH_GRACE_SECONDS", 0.05)
    a = add_alert()
    maintenance.check_alerts()  # returns while the POST is still out
    assert alert_row(a).pushed_at is None
    release.set()
    wait_landed()
    assert alert_row(a).pushed_at is not None


def test_a_stamp_the_worker_could_not_write_is_written_by_the_next_check(
    crossing, discord, monkeypatch
):
    def busy_db():
        raise OperationalError("UPDATE alerts", {}, Exception("database is locked"))

    monkeypatch.setattr(notify, "SessionLocal", busy_db)  # the worker's session only
    a = add_alert()
    assert client.get("/api/alerts/summary").status_code == 200  # fires and pushes it
    assert alert_row(a).pushed_at is None and a in notify._unstamped
    monkeypatch.setattr(notify, "SessionLocal", SessionLocal)
    maintenance.check_alerts()
    assert alert_row(a).pushed_at is not None and not notify._unstamped
    assert len(discord["sent"]) == 1  # never sent twice


def test_retry_logs_never_carry_the_webhook_url(crossing, discord, caplog):
    caplog.set_level(logging.DEBUG)
    discord["fail"] = -1
    add_alert()
    maintenance.check_alerts()
    maintenance.check_alerts()
    assert len(discord["sent"]) == 2
    assert "secret-token" not in caplog.text
    assert "secret-token" not in (notify.last_error or "")
    assert "503" in notify.last_error


# ---------- migrations 0037 and 0038 on the real alembic chain ----------

BACKEND = Path(__file__).resolve().parent.parent


