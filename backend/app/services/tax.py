"""The yearly tax summary (stage 12, E2): every sale of the year with its
gain, the dividends per ticker, the interest and rewards, the trade fees and
the totals, in a tax currency, on average cost or first-in-first-out.

A working aid to check against the broker's statement, not a tax return:
- Amounts convert at the rate of each transaction's own date (a purchase at
  its date, a sale at its date, a dividend at its payment date), from the
  STORED daily FX closes only (no network on a page read). A rate is the
  close of that day or the last one before it, at most MAX_RATE_GAP_DAYS
  away (else the first one after, as far). With no stored pair between the
  two currencies the rate is crossed through the base currency. A row with
  no rate is flagged and left out of the converted totals, never counted at
  1:1. An amount already in the tax currency needs no rate.
- Recorded dividends are shown as recorded: usually the net amount for a
  statement import, the gross for a confirmed suggestion. The tax withheld
  is not known to the app.
- Fees are inside the costs and proceeds already (a buy fee in the cost of
  its shares, a sell fee off the sale's proceeds); the fee table is for
  information and is never deducted again.
- Any repurchase or wash-sale rule on losses is not
  modelled.

Rounding. Every money figure is rounded to the cent, and a total is the sum
of the rounded figures it lists, so a spreadsheet's SUM of a CSV column gives
the total. In the tax currency a gain is exactly proceeds - cost as shown.
In the ticker's own currency a gain is the one the Transactions list shows
(rounded once from the unrounded proceeds and cost), so it can differ from
proceeds - cost as shown by a cent. A sale's proceeds are its own rounded
total (quantity x price - fees, then converted); split over several lots,
the last lot takes the cent the rounding leaves over.
"""
from __future__ import annotations

import bisect
import csv
import io
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CashFlow, PriceBar, Transaction, TxType
from app.services import corporate_actions, csv_text, fx
from app.services import tax_lots
from app.services.tax_lots import AVERAGE, FIFO, METHODS

DEFAULT_METHOD = AVERAGE
INCOME_KINDS = ("interest", "reward")
# How far a stored FX close may be from the day it stands for: a weekend, a
# holiday, a few missing sessions. Further than that the rate is unknown.
MAX_RATE_GAP_DAYS = 7

METHOD_LABELS = {AVERAGE: "average cost", FIFO: "first in, first out"}


class TaxRates:
    """Rates into the tax currency from the stored FX closes (PriceBar rows
    of the Yahoo pairs, e.g. USDEUR=X), offline. A pair is read direct or
    inverted; with neither stored it is crossed through ``via`` (the base
    currency: the app stores every currency's pair into it)."""

    def __init__(self, db: Session, target: str, via: str):
        self.db = db
        self.target = fx.normalize(target, None)[0]
        self.via = fx.normalize(via, None)[0]
        self._pairs: dict[tuple[str, str], tuple[list[date], list[float]] | None] = {}

    def _series(self, frm: str, to: str) -> tuple[list[date], list[float]] | None:
        key = (frm, to)
        if key not in self._pairs:
            series = None
            for symbol, invert in ((f"{frm}{to}=X", False), (f"{to}{frm}=X", True)):
                rows = self.db.execute(
                    select(PriceBar.date, PriceBar.close)
                    .where(PriceBar.ticker == symbol, PriceBar.close > 0)
                    .order_by(PriceBar.date)
                ).all()
                if rows:
                    series = ([d for d, _ in rows], [1.0 / c if invert else c for _, c in rows])
                    break
            self._pairs[key] = series
        return self._pairs[key]

    def _on(self, frm: str, to: str, day: date) -> float | None:
        if frm == to:
            return 1.0
        series = self._series(frm, to)
        if series is None:
            return None
        days, rates = series
        i = bisect.bisect_right(days, day) - 1
        if i >= 0 and (day - days[i]).days <= MAX_RATE_GAP_DAYS:
            return rates[i]
        if i + 1 < len(days) and (days[i + 1] - day).days <= MAX_RATE_GAP_DAYS:
            return rates[i + 1]
        return None

    def rate(self, currency: str, day: date) -> float | None:
        """1 ``currency`` in the tax currency on ``day``; None when unknown."""
        ccy = fx.normalize(currency, None)[0]
        if ccy == self.target:
            return 1.0
        direct = self._on(ccy, self.target, day)
        if direct is not None:
            return direct
        if self.via not in (ccy, self.target):
            a = self._on(ccy, self.via, day)
            b = self._on(self.target, self.via, day)
            if a is not None and b:
                return a / b
        return None


def _money(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _qty(value: float) -> float:
    return round(value, 6)


def _rate(value: float | None) -> float | None:
    return None if value is None else round(value, 8)


def _sum(values) -> float:
    return round(sum(values), 2)


class _Currencies:
    """Each ticker's currency (its main unit: pounds for a pence-quoted
    London listing, whose trades and dividends are entered in pounds), from
    the stored currency or the exchange suffix: offline. A London ticker
    whose unit nobody reported is "unknown" (pounds or dollars?): its rows
    get no rate."""

    def __init__(self):
        self._cache: dict[str, tuple[str, bool]] = {}

    def of(self, ticker: str) -> tuple[str, bool]:
        if ticker not in self._cache:
            label = fx.ticker_currency(ticker, {})
            self._cache[ticker] = (fx.normalize(label, None)[0], label == fx.GBP_UNIT_UNKNOWN)
        return self._cache[ticker]


def activity_years(
    txs: list[Transaction], flows: list[CashFlow], token_ids: set[int] = frozenset()
) -> list[int]:
    """Years with a sale, a dividend, interest or a reward, newest first."""
    years = {
        t.date.year for t in txs
        if (t.type == TxType.SELL and t.id not in token_ids) or t.type == TxType.DIVIDEND
    }
    years |= {f.date.year for f in flows if f.kind in INCOME_KINDS}
    return sorted(years, reverse=True)


def resolve_defaults(db: Session) -> tuple[str, str]:
    """(method, currency) from the settings: the stored ones, else average
    cost and the base currency."""
    from app.routers.settings import get_setting

    method = get_setting(db, "tax_method").strip().lower() or DEFAULT_METHOD
    if method not in METHODS:
        method = DEFAULT_METHOD
    currency = get_setting(db, "tax_currency").strip().upper()
    if not currency:
        currency = get_setting(db, "base_currency").strip().upper() or "USD"
    return method, currency


def build_report(
    db: Session,
    year: int | None = None,
    method: str | None = None,
    currency: str | None = None,
    today: date | None = None,
) -> dict:
    """The summary for one calendar year. ``year``, ``method`` and
    ``currency`` override the defaults (the latest year with activity, the
    settings). Read-only, offline."""
    from app.routers.settings import get_setting

    today = today or date.today()
    saved_method, saved_currency = resolve_defaults(db)
    method = method or saved_method
    target = fx.normalize(currency or saved_currency, None)[0]
    base = (get_setting(db, "base_currency").strip().upper() or "USD")

    txs = sorted(db.scalars(select(Transaction)).all(), key=lambda t: (t.date, t.id or 0))
    flows = list(db.scalars(select(CashFlow).order_by(CashFlow.date, CashFlow.id)).all())
    typed = corporate_actions.splits_typed_as_shares(db, txs, today)
    token_ids = {s.trade.id for s in typed if s.trade.id is not None}
    years = activity_years(txs, flows, token_ids)
    if year is None:
        year = years[0] if years else today.year

    rates = TaxRates(db, target, base)
    currencies = _Currencies()

    def rate_of(ticker: str, day: date) -> float | None:
        ccy, unknown = currencies.of(ticker)
        return None if unknown else rates.rate(ccy, day)

    splits = [tax_lots.SplitRead(s.ticker, s.date, s.ratio, s.trade) for s in typed]
    run = tax_lots.replay(method, txs, rate_of, splits)

    sales = [
        _sale_row(s, currencies, rate_of(s.tx.ticker, s.tx.date))
        for s in run.sales if s.tx.date.year == year
    ]
    dividends = _dividends(txs, year, currencies, rate_of)
    income = _cash_income(flows, year, rates)
    fees = _fees(txs, year, currencies, rate_of)
    sale_tickers = {s["ticker"] for s in sales}
    split_rows = [
        {
            "ticker": s.ticker,
            "date": s.day,
            "ratio": s.ratio,
            "label": corporate_actions.split_label(s.ratio),
            "factor": round(s.factor, 8) if s.factor is not None else None,
            "transaction_id": s.trade.id,
            "trade_type": s.trade.type.value,
            "trade_date": s.trade.date,
            "trade_quantity": _qty(s.trade.quantity),
            "trade_price": s.trade.price,
        }
        for s in run.splits
        if s.day.year == year or (s.day.year < year and s.ticker in sale_tickers)
    ]
    return {
        "year": year,
        "method": method,
        "currency": target,
        "base_currency": base,
        "defaults": {"method": saved_method, "currency": saved_currency},
        "years": years,
        "methods": list(METHODS),
        "currencies": list(fx.SUPPORTED_BASES),
        "sales": sales,
        "dividends": dividends,
        "interest": income,
        "fees": fees,
        "splits": split_rows,
        "totals": _totals(sales, dividends, income, fees),
        "native_totals": _native_totals(sales, dividends, income, fees),
    }


def _gain_tax(row: dict) -> float | None:
    """proceeds - cost in the tax currency, of the rounded figures shown."""
    if row["proceeds_tax"] is None or row["cost_tax"] is None:
        return None
    return round(row["proceeds_tax"] - row["cost_tax"], 2)


def _balance(rows: list[dict], key: str, total: float) -> None:
    """Make the rounded ``key`` of ``rows`` add up to ``total``: the last
    row takes the difference the rounding left."""
    diff = round(total - sum(r[key] for r in rows), 2)
    if diff:
        rows[-1][key] = round(rows[-1][key] + diff, 2)


def _part_row(part: tax_lots.Part, sale_day: date, rate: float | None) -> dict:
    proceeds_tax = part.proceeds * rate if rate is not None else None
    gain = part.proceeds - part.cost if part.cost is not None else None
    row = {
        "kind": part.kind,
        "quantity": _qty(part.quantity),
        "acquired": part.acquired,
        "held_since": part.held_since,
        "days_held": (sale_day - part.acquired).days if part.acquired else None,
        "source": part.source,
        "lot_id": part.lot_id,
        "rate_buy": _rate(part.rate_buy),
        "proceeds": _money(part.proceeds),
        "cost": _money(part.cost),
        "gain": _money(gain),
        "proceeds_tax": _money(proceeds_tax),
        "cost_tax": _money(part.cost_tax) if part.cost is not None else None,
    }
    row["gain_tax"] = _gain_tax(row)
    return row


def _sale_row(sale: tax_lots.Sale, currencies: _Currencies, rate: float | None) -> dict:
    tx = sale.tx
    ccy, unknown = currencies.of(tx.ticker)
    parts = [_part_row(p, tx.date, rate) for p in sale.parts]
    matched = [p for p in parts if p["kind"] != "unmatched"]
    if len(matched) > 1:
        raw = sum(p.proceeds for p in sale.matched)
        _balance(matched, "proceeds", round(raw, 2))
        if rate is not None:
            _balance(matched, "proceeds_tax", round(raw * rate, 2))
            for p in matched:
                p["gain_tax"] = _gain_tax(p)
    unmatched = next((p for p in parts if p["kind"] == "unmatched"), None)
    flags: list[str] = []
    if unknown:
        flags.append("currency_unknown")
    elif rate is None:
        flags.append("no_rate")
    if matched and any(p["cost_tax"] is None for p in matched) and not unknown:
        flags.append("no_buy_rate")
    if sale.oversold > 0:
        flags.append("oversold")
    if any(p.split for p in sale.matched):
        flags.append("split")
    converted = bool(matched) and all(
        p["proceeds_tax"] is not None and p["cost_tax"] is not None for p in matched
    )
    one = matched[0] if len(matched) == 1 else None
    return {
        "transaction_id": tx.id,
        "date": tx.date,
        "ticker": tx.ticker,
        "currency": ccy,
        "quantity": _qty(tx.quantity),
        "quantity_matched": _qty(sum(p.quantity for p in sale.matched)),
        "fees": _money(tx.fees or 0.0),
        "price": tx.price,
        "rate": _rate(rate),
        "proceeds": _sum(p["proceeds"] for p in matched) if matched else None,
        "cost": _sum(p["cost"] for p in matched) if matched else None,
        "gain": _sum(p["gain"] for p in matched) if matched else None,
        "proceeds_tax": _sum(p["proceeds_tax"] for p in matched) if converted else None,
        "cost_tax": _sum(p["cost_tax"] for p in matched) if converted else None,
        "gain_tax": _sum(p["gain_tax"] for p in matched) if converted else None,
        "counted": converted,
        "acquired": one["acquired"] if one else None,
        "held_since": one["held_since"] if one else None,
        "days_held": one["days_held"] if one else None,
        "lots": len(matched),
        "unmatched_quantity": _qty(sale.oversold),
        "unmatched_proceeds": unmatched["proceeds"] if unmatched else None,
        "unmatched_proceeds_tax": unmatched["proceeds_tax"] if unmatched else None,
        "parts": parts,
        "flags": flags,
    }


def _dividends(txs, year, currencies: _Currencies, rate_of) -> list[dict]:
    """Recorded dividends of the year per ticker, each payment converted at
    its own date's rate."""
    by_ticker: dict[str, list[dict]] = defaultdict(list)
    for t in txs:
        if t.type != TxType.DIVIDEND or t.date.year != year:
            continue
        ccy, unknown = currencies.of(t.ticker)
        rate = rate_of(t.ticker, t.date)
        by_ticker[t.ticker].append({
            "transaction_id": t.id,
            "date": t.date,
            "ticker": t.ticker,
            "currency": ccy,
            "amount": _money(t.price),
            "rate": _rate(rate),
            "amount_tax": _money(t.price * rate) if rate is not None else None,
            "flags": ["currency_unknown"] if unknown else ([] if rate is not None else ["no_rate"]),
        })
    out = []
    for ticker in sorted(by_ticker):
        payments = by_ticker[ticker]
        known = [p for p in payments if p["amount_tax"] is not None]
        out.append({
            "ticker": ticker,
            "currency": payments[0]["currency"],
            "count": len(payments),
            "amount": _sum(p["amount"] for p in payments),
            "amount_tax": _sum(p["amount_tax"] for p in known),
            "left_out": len(payments) - len(known),
            "payments": payments,
        })
    return out


def _cash_income(flows, year, rates: TaxRates) -> list[dict]:
    """Interest and rewards of the year (the cash flow kinds that are
    income), each at its own date's rate. Deposits, withdrawals and
    exchanges are not income."""
    out = []
    for f in flows:
        if f.kind not in INCOME_KINDS or f.date.year != year:
            continue
        ccy = fx.normalize(f.currency, None)[0]
        rate = rates.rate(ccy, f.date)
        out.append({
            "id": f.id,
            "date": f.date,
            "kind": f.kind,
            "currency": ccy,
            "amount": _money(f.amount),
            "rate": _rate(rate),
            "amount_tax": _money(f.amount * rate) if rate is not None else None,
            "notes": f.notes or "",
            "flags": [] if rate is not None else ["no_rate"],
        })
    return out


def _fees(txs, year, currencies: _Currencies, rate_of) -> list[dict]:
    """The year's trade fees, for information: they are already in the
    costs (buys) and the proceeds (sells)."""
    out = []
    for t in txs:
        if t.type not in (TxType.BUY, TxType.SELL, TxType.RSU) or t.date.year != year:
            continue
        if not t.fees or t.fees <= 0:
            continue
        ccy, unknown = currencies.of(t.ticker)
        rate = rate_of(t.ticker, t.date)
        out.append({
            "transaction_id": t.id,
            "date": t.date,
            "ticker": t.ticker,
            "type": t.type.value,
            "currency": ccy,
            "fees": _money(t.fees),
            "rate": _rate(rate),
            "fees_tax": _money(t.fees * rate) if rate is not None else None,
            "flags": ["currency_unknown"] if unknown else ([] if rate is not None else ["no_rate"]),
        })
    return out


def _totals(sales, dividends, income, fees) -> dict:
    counted = [s for s in sales if s["counted"]]
    with_parts = [s for s in sales if s["proceeds"] is not None]
    unmatched = [s for s in sales if s["unmatched_proceeds"] is not None]
    payments = [p for d in dividends for p in d["payments"]]

    def block(rows, key):
        known = [r for r in rows if r[key] is not None]
        return {"count": len(rows), "amount": _sum(r[key] for r in known),
                "left_out": len(rows) - len(known)}

    return {
        "sales": {
            "count": len(sales),
            "counted": len(counted),
            "left_out": len(with_parts) - len(counted),
            "proceeds": _sum(s["proceeds_tax"] for s in counted),
            "cost": _sum(s["cost_tax"] for s in counted),
            "gain": _sum(s["gain_tax"] for s in counted),
            "gains": _sum(s["gain_tax"] for s in counted if s["gain_tax"] > 0),
            "losses": _sum(s["gain_tax"] for s in counted if s["gain_tax"] < 0),
            "unmatched_count": len(unmatched),
            "unmatched_proceeds": _sum(
                s["unmatched_proceeds_tax"] for s in unmatched
                if s["unmatched_proceeds_tax"] is not None
            ),
            "unmatched_left_out": sum(1 for s in unmatched if s["unmatched_proceeds_tax"] is None),
        },
        "dividends": block(payments, "amount_tax"),
        "interest": block([r for r in income if r["kind"] == "interest"], "amount_tax"),
        "rewards": block([r for r in income if r["kind"] == "reward"], "amount_tax"),
        "fees": block(fees, "fees_tax"),
    }


def _native_totals(sales, dividends, income, fees) -> list[dict]:
    """Per currency, in that currency: what to compare with the broker's
    statement and with the Transactions list (the sales' gains)."""
    rows: dict[str, dict] = {}

    def row(ccy: str) -> dict:
        return rows.setdefault(ccy, {
            "currency": ccy, "sales": 0, "proceeds": 0.0, "cost": 0.0, "gain": 0.0,
            "dividends": 0.0, "interest": 0.0, "rewards": 0.0, "fees": 0.0,
        })

    for s in sales:
        if s["proceeds"] is None:
            continue
        r = row(s["currency"])
        r["sales"] += 1
        r["proceeds"] += s["proceeds"]
        r["cost"] += s["cost"]
        r["gain"] += s["gain"]
    for d in dividends:
        row(d["currency"])["dividends"] += d["amount"]
    for i in income:
        row(i["currency"])["interest" if i["kind"] == "interest" else "rewards"] += i["amount"]
    for f in fees:
        row(f["currency"])["fees"] += f["fees"]
    out = []
    for ccy in sorted(rows):
        r = rows[ccy]
        out.append({k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()})
    return out


# ---------- the CSV ----------

SALE_COLUMNS = [
    "sale_id", "sale_date", "ticker", "currency", "part", "quantity", "acquired",
    "held_since", "days_held", "proceeds", "cost", "gain", "rate_sale", "rate_buy",
    "tax_currency", "proceeds_tax", "cost_tax", "gain_tax", "counted", "flags",
]
DIVIDEND_COLUMNS = [
    "transaction_id", "date", "ticker", "currency", "amount", "rate", "tax_currency",
    "amount_tax", "flags",
]
DIVIDEND_TICKER_COLUMNS = [
    "ticker", "currency", "payments", "amount", "tax_currency", "amount_tax", "left_out",
]
INCOME_COLUMNS = [
    "id", "date", "kind", "currency", "amount", "rate", "tax_currency", "amount_tax",
    "notes", "flags",
]
FEE_COLUMNS = [
    "transaction_id", "date", "ticker", "type", "currency", "fees", "rate", "tax_currency",
    "fees_tax", "flags",
]
SPLIT_COLUMNS = [
    "ticker", "split_date", "split", "factor", "transaction_id", "trade_type",
    "trade_date", "trade_quantity", "trade_price",
]
TOTAL_COLUMNS = ["item", "tax_currency", "amount", "count", "left_out", "what_is_in_it"]
NATIVE_COLUMNS = [
    "currency", "sales", "proceeds", "cost", "gain", "dividends", "interest", "rewards", "fees",
]


def _cell(value) -> str:
    """ISO dates, dot decimals, no thousands separators; empty for unknown."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        text = f"{value:.8f}".rstrip("0").rstrip(".")
        return "0" if text in ("-0", "") else text
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value)
    return csv_text.write_text(str(value))


def _money_cell(value) -> str:
    return "" if value is None else f"{value:.2f}"


def report_csv(report: dict) -> str:
    """Every table of the report, one block each: a line naming the section
    ("section", name), its column names, its rows, then an empty line.
    Column names do not change with the year, the method or the currency."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    ccy = report["currency"]

    def section(name: str, columns: list[str], rows: list[list[str]]) -> None:
        w.writerow(["section", name])
        w.writerow(columns)
        w.writerows(rows)
        w.writerow([])

    section("about", ["key", "value"], [
        ["year", str(report["year"])],
        ["method", report["method"]],
        ["method_label", METHOD_LABELS[report["method"]]],
        ["tax_currency", ccy],
        ["note", "A working aid to check against your broker's statement, not a tax return."],
        ["rates", "Stored daily FX closes: the day's close or the last one before it."],
        ["fees", "Already inside the costs (buys) and proceeds (sells); listed for "
                 "information, never deduct them again."],
        ["dividends", "As recorded: the tax withheld is not known to the app."],
        ["not_modelled", "Repurchase (wash-sale) rules on losses."],
    ])

    t = report["totals"]
    s = t["sales"]
    totals = [
        ["sales_proceeds", ccy, _money_cell(s["proceeds"]), str(s["counted"]), str(s["left_out"]),
         "after sell fees"],
        ["sales_cost", ccy, _money_cell(s["cost"]), str(s["counted"]), str(s["left_out"]),
         "with buy fees"],
        ["sales_gain", ccy, _money_cell(s["gain"]), str(s["counted"]), str(s["left_out"]),
         "proceeds minus cost: fees already in"],
        ["sales_gains", ccy, _money_cell(s["gains"]), "", "", "sales with a gain"],
        ["sales_losses", ccy, _money_cell(s["losses"]), "", "", "sales with a loss"],
        ["unmatched_proceeds", ccy, _money_cell(s["unmatched_proceeds"]),
         str(s["unmatched_count"]), str(s["unmatched_left_out"]),
         "shares sold beyond the book: cost unknown, not in the sales totals"],
    ]
    for key, label in (("dividends", "as recorded"), ("interest", ""), ("rewards", ""),
                       ("fees", "information only: already in the sales figures")):
        b = t[key]
        totals.append([key, ccy, _money_cell(b["amount"]), str(b["count"]), str(b["left_out"]),
                       label])
    section("totals", TOTAL_COLUMNS, totals)

    sale_rows = []
    for sale in report["sales"]:
        for part in sale["parts"]:
            sale_rows.append([
                _cell(sale["transaction_id"]), _cell(sale["date"]), sale["ticker"],
                sale["currency"], part["kind"], _cell(part["quantity"]), _cell(part["acquired"]),
                _cell(part["held_since"]), _cell(part["days_held"]),
                _money_cell(part["proceeds"]), _money_cell(part["cost"]),
                _money_cell(part["gain"]), _cell(sale["rate"]), _cell(part["rate_buy"]), ccy,
                _money_cell(part["proceeds_tax"]), _money_cell(part["cost_tax"]),
                _money_cell(part["gain_tax"]),
                _cell(sale["counted"] and part["kind"] != "unmatched"), _cell(sale["flags"]),
            ])
    section("sales", SALE_COLUMNS, sale_rows)

    section("dividends", DIVIDEND_COLUMNS, [
        [_cell(p["transaction_id"]), _cell(p["date"]), p["ticker"], p["currency"],
         _money_cell(p["amount"]), _cell(p["rate"]), ccy, _money_cell(p["amount_tax"]),
         _cell(p["flags"])]
        for d in report["dividends"] for p in d["payments"]
    ])
    section("dividends_by_ticker", DIVIDEND_TICKER_COLUMNS, [
        [d["ticker"], d["currency"], str(d["count"]), _money_cell(d["amount"]), ccy,
         _money_cell(d["amount_tax"]), str(d["left_out"])]
        for d in report["dividends"]
    ])
    section("interest_and_rewards", INCOME_COLUMNS, [
        [_cell(r["id"]), _cell(r["date"]), r["kind"], r["currency"], _money_cell(r["amount"]),
         _cell(r["rate"]), ccy, _money_cell(r["amount_tax"]), r["notes"], _cell(r["flags"])]
        for r in report["interest"]
    ])
    section("fees", FEE_COLUMNS, [
        [_cell(f["transaction_id"]), _cell(f["date"]), f["ticker"], f["type"], f["currency"],
         _money_cell(f["fees"]), _cell(f["rate"]), ccy, _money_cell(f["fees_tax"]),
         _cell(f["flags"])]
        for f in report["fees"]
    ])
    section("splits_typed_as_shares", SPLIT_COLUMNS, [
        [r["ticker"], _cell(r["date"]), r["label"], _cell(r["factor"]),
         _cell(r["transaction_id"]), r["trade_type"], _cell(r["trade_date"]),
         _cell(r["trade_quantity"]), _cell(float(r["trade_price"]))]
        for r in report["splits"]
    ])
    section("native_totals", NATIVE_COLUMNS, [
        [r["currency"], str(r["sales"]), _money_cell(r["proceeds"]), _money_cell(r["cost"]),
         _money_cell(r["gain"]), _money_cell(r["dividends"]), _money_cell(r["interest"]),
         _money_cell(r["rewards"]), _money_cell(r["fees"])]
        for r in report["native_totals"]
    ])
    return buf.getvalue()


def csv_filename(report: dict) -> str:
    return f"tax-{report['year']}-{report['method']}-{report['currency']}.csv"
