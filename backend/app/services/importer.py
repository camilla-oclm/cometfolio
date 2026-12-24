"""Broker statement CSV import.

Currently understands two formats, detected by header:

1. Revolut-style trading statements:
   Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate
   - BUY/SELL rows: fees are inferred from the gap between Total Amount and
     quantity x price (statement totals are what actually settled).
   - DIVIDEND rows: Total Amount is the cash received. Only that exact type:
     a "DIVIDEND TAX (CORRECTION)" row is not income.
   - Cash rows (top-ups, withdrawals, promotions, interest) are imported as
     cash flows, not as trades, each with its kind (deposit, withdrawal,
     reward, interest).

2. Generic format (the app's own columns):
   date,ticker,type,quantity,price,fees[,notes[,currency[,pair]]]
   The export writes cash rows too: type DEPOSIT / WITHDRAWAL / INTEREST /
   REWARD / EXCHANGE, the signed amount in `price`, the currency, and for an
   exchange a `pair` label shared by its two rows.

European tickers on Revolut (e.g. ADS, SAN1) are not Yahoo Finance symbols;
the import flow lets the user remap them before committing.

Dates are ISO, or written with slashes: then day first or month first is
decided once for the whole file (_FileDates). Rows dated in the future are
skipped. A row already in the book is skipped too, also when a split applied
since has rescaled it (match_stored). A file written newest first is turned round, so that the rows are
stored in the order they happened (trades of one day replay by row id).
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date as date_t
from datetime import datetime, timezone
from itertools import pairwise

from app.models import TxType
from app.services import csv_text
from app.services.corporate_actions import (
    NOTE_PRECISION,
    SHARE_TYPES,
    AppliedSplit,
    rescale,
    split_label,
)

# Broker symbol -> Yahoo Finance suggestion. Offered in the preview for the
# user to confirm or correct — never applied silently.
SUGGESTED_MAPPINGS = {
    "ADS": "ADS.DE",     # Adidas, XETRA
    "SAN1": "SAN.PA",    # Sanofi, Euronext Paris
    "TRN1": "TRN.MI",    # Terna, Borsa Italiana
}

# Rows dated before this are a typo (year 0026, 1926), never a real trade.
MIN_DATE = date_t(1970, 1, 1)

REVOLUT_HEADER = ["date", "ticker", "type", "quantity", "price per share",
                  "total amount", "currency", "fx rate"]
GENERIC_REQUIRED = {"date", "ticker", "type", "quantity", "price"}

# Statement row prefixes that are external cash movements, not trades.
CASH_FLOW_TYPES = {
    "CASH TOP-UP": ("Deposit", "deposit"),
    "CASH WITHDRAWAL": ("Withdrawal", "withdrawal"),
    "STOCKS PROMOTION REWARD": ("Promotion reward", "reward"),
    "INTEREST": ("Interest", "interest"),
}


@dataclass
class ParsedTx:
    ticker: str
    type: TxType
    date: date_t
    quantity: float
    price: float
    fees: float
    notes: str
    currency: str = ""
    at: datetime | None = None  # the date with the time of day the file gives


@dataclass
class ParsedCashFlow:
    date: date_t
    amount: float  # signed
    currency: str
    notes: str
    kind: str = "deposit"  # deposit, withdrawal, interest, reward or exchange
    pair: str = ""         # an exchange's two rows share a label in the file
    at: datetime | None = None  # as in ParsedTx


@dataclass
class ParseResult:
    rows: list[ParsedTx] = field(default_factory=list)
    cash_flows: list[ParsedCashFlow] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    suggested_mapping: dict[str, str] = field(default_factory=dict)


def _parse_money(value: str) -> float | None:
    """'USD 182.35' / 'EUR -500' / '53.52' / EU '1.234,56' / '12,5' -> float.

    Revolut exports use dot decimals, but this app's users are EUR-centric and
    may feed hand-made CSVs with decimal commas; naively stripping ',' as a
    thousands separator turned '12,5' into 125. Decide the decimal separator
    from the string shape instead of assuming US format.

    Comma and no dot: ONE comma is a decimal comma when the whole part is 0
    (or empty) or the digits after it are not exactly three ('0,125',
    '1,2345', '12,5'); one comma before exactly three digits with a non-zero
    whole part stays a thousands separator ('1,234' -> 1234), and so do two
    or more commas ('1,234,567'). The importers flag a quantity read that
    way (_flag_comma_quantity), since '1,234' may have meant 1.234."""
    if not value or not value.strip():
        return None
    # Strip currency symbols/letters/whitespace; keep digits, sign and . , separators.
    s = re.sub(r"[A-Za-z$€£\s]", "", value.strip())
    if not s:
        return None
    if "." in s and "," in s:
        # Both present: the rightmost separator is the decimal point.
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")  # EU: 1.234,56
        else:
            s = s.replace(",", "")                     # US: 1,234.56
    elif "," in s:
        one = re.fullmatch(r"([-+]?)(\d*),(\d+)", s)
        if one and (not one.group(2).strip("0") or len(one.group(3)) != 3):
            sign, whole, frac = one.groups()
            s = f"{sign}{whole or '0'}.{frac}"  # a decimal comma
        else:
            s = s.replace(",", "")  # thousands separators
    try:
        return float(s)
    except ValueError:
        return None


MAX_TICKER_LENGTH = 20  # what the forms accept (schemas.TransactionBase)

# A comma-only quantity read as this much or more gets a preview warning.
COMMA_QUANTITY_FLAG = 1000


def _plain(value: float) -> str:
    """A number as plain digits, no exponent and no separators."""
    return f"{value:f}".rstrip("0").rstrip(".")


def _flag_comma_quantity(result: ParseResult, line_no: int, raw: str, qty: float) -> None:
    """Warn when a quantity written with commas and no dot was read as 1000 or
    more: '1,234' reads as a thousand and more, which is right for a
    thousands separator and wrong if a decimal comma was meant. The row is
    imported as read either way."""
    if "," not in raw or "." in raw or abs(qty) < COMMA_QUANTITY_FLAG:
        return
    head, _, tail = raw.strip().rpartition(",")
    as_decimal = f"{head.replace(',', '')}.{tail}"
    result.warnings.append(
        f"Line {line_no}: quantity '{raw.strip()}' was read as {_plain(qty)} (a comma "
        "before exactly three digits is a thousands separator). If you meant a "
        f"decimal, write it with a dot: {as_decimal}"
    )


def _date_problem(day: date_t) -> str | None:
    """Why a row of this date can't be stored, or None. A statement's times
    are UTC, so west of Greenwich an evening trade already carries tomorrow's
    date: the later of the two calendars counts."""
    if day < MIN_DATE:
        return "is before 1970-01-01"
    if day > max(date_t.today(), datetime.now(timezone.utc).date()):
        return "is in the future"
    return None


_SLASH_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)")


def _slash_readings(value: str) -> tuple[date_t | None, date_t | None] | None:
    """A slash date read day first and month first, None for a reading that
    is no date; None altogether for a value not written that way."""
    m = _SLASH_DATE.match(value.strip())
    if m is None:
        return None
    first, second, year = (int(g) for g in m.groups())

    def day_of(month: int, day: int) -> date_t | None:
        try:
            return date_t(year, month, day)
        except ValueError:
            return None

    return day_of(second, first), day_of(first, second)


def _line_list(lines: list[int]) -> str:
    shown = ", ".join(str(n) for n in lines[:5])
    return f"line{'s' if len(lines) > 1 else ''} {shown}{'…' if len(lines) > 5 else ''}"


class _FileDates:
    """Reads the dates of ONE file the same way throughout.

    03/04/2026 is 3 April or March 4. Each row read on its own put both
    formats into one book; the rows that can only be read one way (25/03,
    03/25) say which the file uses. When none does the day comes first, with
    a warning. When they disagree, each of them is read the only way it can
    be and the others follow the more common order."""

    def __init__(self, rows: list[tuple[int, str]]):
        day_first: list[int] = []
        month_first: list[int] = []
        open_rows: list[tuple[int, str]] = []
        for line_no, raw in rows:
            readings = _slash_readings(raw)
            if readings is None or readings == (None, None) or readings[0] == readings[1]:
                continue
            if readings[1] is None:
                day_first.append(line_no)
            elif readings[0] is None:
                month_first.append(line_no)
            else:
                open_rows.append((line_no, raw.strip()))
        self.month_first = len(month_first) > len(day_first)
        self.warnings: list[str] = []
        order = "month first" if self.month_first else "day first"
        if day_first and month_first:
            rest = f" The dates that fit both were read {order}." if open_rows else ""
            self.warnings.append(
                f"The dates of this file don't follow one order: {_line_list(day_first)} can "
                f"only be day first, {_line_list(month_first)} only month first. Each was read "
                f"the only way it can be.{rest} Check the dates below."
            )
        elif open_rows and not day_first and not month_first:
            line_no, raw = open_rows[0]
            self.warnings.append(
                f"Dates were read day first: {raw} (line {line_no}) as "
                f"{_slash_readings(raw)[0].isoformat()}. Nothing in the file says which comes "
                "first. If it is the month, write the dates as YYYY-MM-DD and choose the file again."
            )

    def read(self, value: str) -> datetime | None:
        """The row's date as written, with its time of day when it has one."""
        value = value.strip()
        # ISO timestamp (2026-03-16T14:05:09.120Z) or plain date (2026-03-16)
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
        readings = _slash_readings(value)
        if readings is not None:
            day_first, month_first = readings
            day = (month_first or day_first) if self.month_first else (day_first or month_first)
            return datetime.combine(day, datetime.min.time()) if day else None
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d")
        except ValueError:
            return None


def _oldest_first(result: ParseResult) -> None:
    """Turn a file written newest first round. Trades of one day replay in
    the order of their row ids, so a sale stored before the buy it sells from
    would find nothing to sell. Trades and cash rows are judged apart (the
    app's own export lists one after the other), and rows in no clear order
    stay as they are."""
    for items in (result.rows, result.cash_flows):
        stamps = [i.at for i in items]
        if len(stamps) > 1 and stamps[0] > stamps[-1] and all(
            a >= b for a, b in pairwise(stamps)
        ):
            items.reverse()


def parse_statement(content: str) -> ParseResult:
    reader = csv.reader(io.StringIO(content.lstrip("﻿")))
    try:
        header = next(reader)
    except StopIteration:
        result = ParseResult()
        result.warnings.append("File is empty")
        return result

    normalized = [h.strip().lower() for h in header]
    if normalized == REVOLUT_HEADER:
        return _parse_revolut(reader)
    if GENERIC_REQUIRED.issubset(set(normalized)):
        return _parse_generic(normalized, reader)

    result = ParseResult()
    result.warnings.append(
        "Unrecognized CSV header. Expected a Revolut trading statement or columns: "
        "date, ticker, type, quantity, price[, fees, notes]"
    )
    return result


def _filled_lines(reader: csv.reader) -> list[tuple[int, list[str]]]:  # type: ignore[valid-type]
    """(line number, cells) of every row that is not blank; the header is line 1."""
    return [
        (line_no, row) for line_no, row in enumerate(reader, start=2)
        if any(cell.strip() for cell in row)
    ]


def _parse_revolut(reader: csv.reader) -> ParseResult:  # type: ignore[valid-type]
    result = ParseResult()
    lines = _filled_lines(reader)
    dates = _FileDates([(line_no, row[0]) for line_no, row in lines])
    result.warnings.extend(dates.warnings)
    for line_no, row in lines:
        if len(row) < 8:
            result.warnings.append(f"Line {line_no}: too few columns, skipped")
            continue
        raw_date, ticker, tx_type, qty_s, price_s, total_s, currency, _fx = (
            cell.strip() for cell in row[:8]
        )
        tx_type_up = tx_type.upper()

        at = dates.read(raw_date)
        if at is None:
            result.warnings.append(f"Line {line_no}: unparseable date '{raw_date}', skipped")
            continue
        parsed_date = at.date()
        if problem := _date_problem(parsed_date):
            result.warnings.append(
                f"Line {line_no}: date {parsed_date.isoformat()} {problem}, skipped"
            )
            continue

        total = _parse_money(total_s)

        cash_kind = next(
            (kind for prefix, kind in CASH_FLOW_TYPES.items()
             if tx_type_up.startswith(prefix)),
            None,
        )
        if cash_kind is not None:
            cash_note, kind = cash_kind
            if total is None or total == 0:
                result.warnings.append(f"Line {line_no}: cash row without amount, skipped")
            else:
                if kind in ("deposit", "withdrawal"):
                    kind = "withdrawal" if total < 0 else "deposit"  # the sign wins
                result.cash_flows.append(ParsedCashFlow(
                    date=parsed_date,
                    amount=total,
                    currency=(currency or "USD").upper(),
                    notes=cash_note,
                    kind=kind,
                    at=at,
                ))
            continue

        if tx_type_up.startswith("BUY") or tx_type_up.startswith("SELL"):
            is_buy = tx_type_up.startswith("BUY")
            qty = _parse_money(qty_s)
            price = _parse_money(price_s)
            if not ticker or qty is None or qty <= 0 or price is None or price <= 0:
                result.warnings.append(
                    f"Line {line_no}: {tx_type} missing ticker/quantity/price, skipped"
                )
                continue
            # Statement totals are what settled; the gap vs qty*price is fees
            # (FX/transaction costs). Tiny gaps are price rounding, not fees.
            fees = 0.0
            if total is not None:
                gap = total - qty * price if is_buy else qty * price - total
                if gap > 0.011:
                    fees = round(gap, 2)
            result.rows.append(ParsedTx(
                ticker=ticker.upper(),
                type=TxType.BUY if is_buy else TxType.SELL,
                date=parsed_date,
                quantity=qty,
                price=price,
                fees=fees,
                notes="Imported from statement",
                currency=currency.upper(),
                at=at,
            ))
            _flag_comma_quantity(result, line_no, qty_s, qty)
        elif tx_type_up == "DIVIDEND":
            if not ticker or total is None or total <= 0:
                result.warnings.append(f"Line {line_no}: dividend without amount, skipped")
                continue
            result.rows.append(ParsedTx(
                ticker=ticker.upper(),
                type=TxType.DIVIDEND,
                date=parsed_date,
                quantity=0.0,
                price=total,
                fees=0.0,
                notes="Imported from statement",
                currency=currency.upper(),
                at=at,
            ))
        else:
            result.warnings.append(f"Line {line_no}: unknown type '{tx_type}', skipped")

    _oldest_first(result)
    _annotate_tickers(result)
    return result


def _parse_generic(header: list[str], reader: csv.reader) -> ParseResult:  # type: ignore[valid-type]
    result = ParseResult()
    idx = {name: header.index(name) for name in header}

    def get(row: list[str], col: str) -> str:
        i = idx.get(col)
        return row[i].strip() if i is not None and i < len(row) else ""

    lines = _filled_lines(reader)
    dates = _FileDates([(line_no, get(row, "date")) for line_no, row in lines])
    result.warnings.extend(dates.warnings)
    for line_no, row in lines:
        ticker = csv_text.read_text(get(row, "ticker")).upper()
        type_s = get(row, "type").upper()
        at = dates.read(get(row, "date"))
        parsed_date = at.date() if at is not None else None
        qty = _parse_money(get(row, "quantity")) or 0.0
        price = _parse_money(get(row, "price")) or 0.0
        fees = _parse_money(get(row, "fees")) or 0.0

        if type_s in GENERIC_CASH_TYPES:
            _generic_cash_row(result, line_no, type_s, at, price,
                              get(row, "currency"), csv_text.read_text(get(row, "notes")), get(row, "pair"))
            continue
        if type_s not in (t.value for t in TxType):
            result.warnings.append(
                f"Line {line_no}: type must be BUY/SELL/DIVIDEND (or a cash row: "
                "DEPOSIT/WITHDRAWAL/INTEREST/REWARD/EXCHANGE), skipped"
            )
            continue
        if parsed_date is not None and (problem := _date_problem(parsed_date)):
            result.warnings.append(
                f"Line {line_no}: date {parsed_date.isoformat()} {problem}, skipped"
            )
            continue
        if not ticker or parsed_date is None or price <= 0 or (
            type_s != "DIVIDEND" and qty <= 0
        ):
            result.warnings.append(f"Line {line_no}: missing/invalid fields, skipped")
            continue
        if len(ticker) > MAX_TICKER_LENGTH:
            result.warnings.append(
                f"Line {line_no}: '{ticker[:MAX_TICKER_LENGTH]}…' is too long for a ticker, skipped"
            )
            continue
        if fees < 0:
            # Some brokers write a fee as money out. Stored negative it would
            # lower the cost of a buy instead of raising it.
            result.warnings.append(
                f"Line {line_no}: fee {_plain(fees)} was read as a cost of {_plain(-fees)}"
            )
            fees = -fees
        result.rows.append(ParsedTx(
            ticker=ticker,
            type=TxType(type_s),
            date=parsed_date,
            quantity=qty if type_s != "DIVIDEND" else 0.0,
            price=price,
            fees=fees,
            # A file with a notes column (the app's own export) keeps its
            # notes as written, blank included, so a re-import is identical.
            notes=csv_text.read_text(get(row, "notes")) if "notes" in idx else "Imported from CSV",
            at=at,
        ))
        if type_s != "DIVIDEND":
            _flag_comma_quantity(result, line_no, get(row, "quantity"), qty)

    _check_exchange_pairs(result)
    _oldest_first(result)
    _annotate_tickers(result)
    return result


# The export writes the cash rows with these types (amount in `price`, signed).
GENERIC_CASH_TYPES = {
    "DEPOSIT": "deposit", "WITHDRAWAL": "withdrawal", "INTEREST": "interest",
    "REWARD": "reward", "EXCHANGE": "exchange",
}


def _generic_cash_row(
    result: ParseResult, line_no: int, type_s: str, at: datetime | None,
    amount: float, currency: str, notes: str, pair: str,
) -> None:
    kind = GENERIC_CASH_TYPES[type_s]
    ccy = currency.strip().upper()
    problem = None
    if at is None:
        problem = "unparseable date"
    elif date_problem := _date_problem(at.date()):
        problem = f"date {at.date().isoformat()} {date_problem}"
    elif len(ccy) != 3 or not ccy.isalpha():
        problem = "a cash row needs a 3-letter currency"
    elif amount == 0:
        problem = "amount is missing or zero"
    elif kind == "withdrawal" and amount > 0:
        problem = "a withdrawal must be negative"
    elif kind in ("deposit", "reward") and amount < 0:
        problem = f"a {kind} must be positive"
    elif kind == "exchange" and not pair.strip():
        problem = "an exchange row needs a pair label"
    if problem:
        result.warnings.append(f"Line {line_no}: {problem}, skipped")
        return
    result.cash_flows.append(ParsedCashFlow(
        date=at.date(), amount=amount, currency=ccy, notes=notes, kind=kind,
        pair=pair.strip() if kind == "exchange" else "", at=at,
    ))


def _check_exchange_pairs(result: ParseResult) -> None:
    """An exchange is two rows: one pair label, two currencies, one date, one
    minus and one plus. Anything else is dropped whole, with a warning."""
    groups: dict[str, list[ParsedCashFlow]] = {}
    for cf in result.cash_flows:
        if cf.kind == "exchange":
            groups.setdefault(cf.pair, []).append(cf)
    for label, rows in groups.items():
        ok = (
            len(rows) == 2
            and rows[0].date == rows[1].date
            and rows[0].currency != rows[1].currency
            and (rows[0].amount < 0) != (rows[1].amount < 0)
        )
        if not ok:
            result.warnings.append(
                f"Exchange '{label}': needs exactly two rows on one date, in two "
                "currencies, one minus and one plus; skipped"
            )
            result.cash_flows = [cf for cf in result.cash_flows if cf not in rows]


def _annotate_tickers(result: ParseResult) -> None:
    """Suggest Yahoo symbols for known broker tickers; warn about likely
    non-Yahoo symbols (non-USD without an exchange suffix)."""
    seen: set[str] = set()
    for tx in result.rows:
        if tx.ticker in seen:
            continue
        seen.add(tx.ticker)
        if tx.ticker in SUGGESTED_MAPPINGS:
            result.suggested_mapping[tx.ticker] = SUGGESTED_MAPPINGS[tx.ticker]
        elif tx.currency and tx.currency != "USD" and "." not in tx.ticker:
            result.suggested_mapping[tx.ticker] = tx.ticker
            result.warnings.append(
                f"{tx.ticker} is quoted in {tx.currency} — it may need a Yahoo "
                f"exchange suffix (e.g. {tx.ticker}.DE, {tx.ticker}.PA) for live prices"
            )


# ---------- which rows of a statement the book already holds ----------

# A fill typed by hand and rounded (0.071 for 0.07142857): this close to the
# statement's in quantity and in amount.
LOOKALIKE = 0.02


def _later_splits(row, splits: dict[str, list[AppliedSplit]]) -> list[AppliedSplit]:
    """The splits that rescaled a trade like ``row``: applied to its ticker
    and dated after it. A dividend is cash and never moves."""
    if row.type not in SHARE_TYPES:
        return []
    return [s for s in splits.get(row.ticker, []) if s.date > row.date]


def _on_later_counts(row, splits: dict[str, list[AppliedSplit]]) -> list[tuple[float, float, float]]:
    """(quantity, price, slack) of a statement row after the splits applied
    since: all of them first, then without the oldest ones, for a row that
    was added after those had been applied. ``slack`` is how far off a ratio
    known only from a note may put the figures."""
    later = _later_splits(row, splits)
    out = []
    for start in range(len(later)):
        quantity, price = row.quantity, row.price
        for split in later[start:]:
            quantity, price = rescale(quantity, price, split.ratio)
        rounded = sum(not split.recorded for split in later[start:])
        out.append((quantity, price, rounded * NOTE_PRECISION))
    return out


def _same(a: float, b: float, digits: int, slack: float) -> bool:
    return round(a, digits) == round(b, digits) or abs(a - b) <= slack * abs(b)


def match_stored(
    rows: list, stored: list, splits: dict[str, list[AppliedSplit]]
) -> tuple[list, list]:
    """(the statement rows the book does not hold yet, the stored rows no
    statement row stands for). The preview and the import both decide with
    this. ``rows`` are the statement's with their Yahoo tickers, ``stored``
    the transactions, ``splits`` corporate_actions.applied_splits.

    One stored row answers one statement row, so genuine same-day repeats
    stay two. The rows stored as written are paired first. Then a row dated
    before an applied split is looked for on the new share count: the split
    rescaled it in the book, and the statement still shows it as it was."""
    left: dict[tuple, list] = {}
    for tx in stored:
        left.setdefault((tx.ticker, tx.date, tx.type), []).append(tx)

    def take(row, counts: list[tuple[float, float, float]]) -> bool:
        pool = left.get((row.ticker, row.date, row.type), [])
        for quantity, price, slack in counts:
            for i, tx in enumerate(pool):
                if _same(quantity, tx.quantity, 6, slack) and _same(price, tx.price, 4, slack):
                    del pool[i]
                    return True
        return False

    fresh = [row for row in rows if not take(row, [(row.quantity, row.price, 0.0)])]
    fresh = [row for row in fresh if not take(row, _on_later_counts(row, splits))]
    return fresh, [tx for pool in left.values() for tx in pool]


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= LOOKALIKE * max(abs(a), abs(b))


def lookalike_warnings(
    adding: list, unmatched: list, splits: dict[str, list[AppliedSplit]]
) -> list[str]:
    """A line for each row about to be added that is nearly a stored one of
    the same ticker, day and type which the statement does not show: most
    likely that trade, typed by hand and rounded. It is still imported."""
    out = []
    pool = list(unmatched)
    for row in adding:
        counts = [(row.quantity, row.price, 0.0), *_on_later_counts(row, splits)]
        for tx in pool:
            if (tx.ticker, tx.date, tx.type) != (row.ticker, row.date, row.type):
                continue
            if row.type == TxType.DIVIDEND:
                alike = _near(row.price, tx.price)
                told = f"{tx.price:g}"
            else:
                alike = any(
                    _near(q, tx.quantity) and _near(q * p, tx.quantity * tx.price)
                    for q, p, _ in counts
                )
                told = f"{tx.quantity:g} @ {tx.price:g}"
            if alike:
                out.append(
                    f"{row.date.isoformat()} {row.type.value} {row.ticker}: nearly the same as "
                    f"one already recorded that day ({told}). It is added too: if the two are "
                    "one trade, delete the recorded one."
                )
                pool.remove(tx)
                break
    return out


def before_split_warnings(adding: list, splits: dict[str, list[AppliedSplit]]) -> list[str]:
    """A line per ticker for the rows about to be added that are dated before
    a split already applied: applying it rescaled the trades there were, and
    nothing will rescale these."""
    groups: dict[tuple, list] = {}
    for row in adding:
        later = tuple(_later_splits(row, splits))
        if later:
            groups.setdefault((row.ticker, later), []).append(row)
    out = []
    for (ticker, later), rows in groups.items():
        days = sorted({r.date.isoformat() for r in rows})
        shown = ", ".join(days[:5]) + ("…" if len(days) > 5 else "")
        names = " and the ".join(
            f"{split_label(s.ratio)} split of {s.date.isoformat()}" for s in later
        )
        out.append(
            f"{ticker}: the trades of {shown} are from before the {names}, already applied "
            "here. They go in as written, on the old share count: correct their quantity and "
            "price after the import, unless the file already shows the new count."
        )
    return out
