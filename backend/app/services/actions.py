"""Dividends and splits as Yahoo lists them: the daily read and the store.

Once a day per ticker the maintenance loop reads the ticker's dividend and
split history from Yahoo (one request) into two tables, dividend_events and
split_events. Everything a page shows about dividends and splits (the
suggestions, the Income panel, the split offers) is worked out from those
tables: a page read never asks Yahoo for this.

Which tickers: every open position, once a day; a ticker that was sold, until
one read has landed EXITED_COVER_DAYS after its last trade (the dividend it
was still owed is listed by then); nothing else.

What cannot go wrong, by construction:
- a restart does not make it ask again: when each ticker was last asked and
  last answered is stored (action_checks), not kept in memory;
- one failing ticker does not stop the others: each is read and stored on
  its own, and its attempt is stamped whether it worked or not;
- a failed ticker is asked again no sooner than RETRY_SECONDS later (a day
  for a ticker Yahoo has never answered for), and after STORM_FAILURES
  failures in a row the run stops and every ticker still waiting is stamped
  too, so an outage costs a handful of requests, not one per ticker every
  15 minutes;
- a failed or empty answer never removes anything stored. A stored event
  goes only when a later answer that does carry events of its kind no
  longer lists it, and only inside the span that answer covers (Yahoo
  revises dates and removes mistaken splits; a cut-off answer must not take
  the older events with it). What the owner decided about a suggestion or
  an offer lives in other tables and is never touched here.
"""
from __future__ import annotations

import logging
import math
import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import ActionCheck, DividendEvent, SplitEvent, Transaction, TxType
from app.services import market_data
from app.services import portfolio as engine
from app.services.clock import local_date_of_utc

log = logging.getLogger(__name__)

RETRY_SECONDS = 6 * 60 * 60          # a failed ticker waits this long
UNKNOWN_RETRY_SECONDS = 24 * 60 * 60  # ... and this long when Yahoo never answered for it
MAX_PER_RUN = 30                     # tickers read per 15-minute tick
PAUSE_SECONDS = 0.4                  # between two tickers
STORM_FAILURES = 4                   # failures in a row that end a run
EXITED_COVER_DAYS = 10               # a sold ticker is read until this long after its last trade
# Events older than this many days before a ticker's first trade are not
# kept: nothing reads them (the income estimate looks one year back).
KEEP_BEFORE_FIRST_TRADE_DAYS = 400

SHARE_TYPES = (TxType.BUY, TxType.SELL, TxType.RSU)


def _now() -> datetime:
    """Naive UTC, like every stored stamp."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _trade_span(db: Session) -> dict[str, tuple[date, date]]:
    """{ticker: (first, last)} trade date over buys, sells and RSU grants."""
    rows = db.execute(
        select(Transaction.ticker, func.min(Transaction.date), func.max(Transaction.date))
        .where(Transaction.type.in_(SHARE_TYPES))
        .group_by(Transaction.ticker)
    ).all()
    return {t.upper(): (first, last) for t, first, last in rows}


def due_tickers(db: Session, now: datetime | None = None, today: date | None = None) -> list[str]:
    """The tickers whose history should be read now, open positions first."""
    now = now or _now()
    today = today or date.today()
    span = _trade_span(db)
    if not span:
        return []
    txs = list(db.scalars(select(Transaction)).all())
    held = {t.upper() for t in engine.open_positions(engine.replay(txs))}
    checks = {c.ticker: c for c in db.scalars(select(ActionCheck)).all()}

    due_open: list[str] = []
    due_exited: list[str] = []
    for ticker in sorted(span):
        check = checks.get(ticker)
        if check is not None:
            wait = RETRY_SECONDS if check.fetched_at is not None else UNKNOWN_RETRY_SECONDS
            if (now - check.checked_at).total_seconds() < wait:
                continue
        fetched_on = local_date_of_utc(check.fetched_at) if check is not None else None
        if ticker in held:
            if fetched_on != today:
                due_open.append(ticker)
        else:
            # Sold: read until one answer has landed a while after the last
            # trade, then never again.
            covered_from = min(today, span[ticker][1] + timedelta(days=EXITED_COVER_DAYS))
            if fetched_on is None or fetched_on < covered_from:
                due_exited.append(ticker)
    return due_open + due_exited


def _clean_dividends(raw, floor: date, today: date) -> dict[date, tuple[float, str]]:
    out: dict[date, tuple[float, str]] = {}
    for item in raw or []:
        try:
            day, amount, currency = item[0], float(item[1]), str(item[2] or "").strip()
        except (TypeError, ValueError, IndexError):
            continue
        if not isinstance(day, date) or not (floor <= day <= today):
            continue
        if not math.isfinite(amount) or amount <= 0:
            continue
        out[day] = (amount, currency[:8])
    return out


def _clean_splits(raw, floor: date, today: date) -> dict[date, float]:
    out: dict[date, float] = {}
    for item in raw or []:
        try:
            day, ratio = item[0], float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not isinstance(day, date) or not (floor <= day <= today):
            continue
        if not math.isfinite(ratio) or ratio <= 0 or ratio == 1:
            continue
        out[day] = ratio
    return out


def store(
    db: Session,
    ticker: str,
    fetched: dict | None,
    first_trade: date,
    now: datetime | None = None,
    today: date | None = None,
) -> bool:
    """Stamp the attempt and, when Yahoo answered, bring the ticker's stored
    events in line with the answer. Does not commit. Returns whether the
    answer was usable.

    Per kind (dividends, splits): new events are added and changed amounts
    and ratios are updated; a stored event the answer no longer lists is
    removed, but only when the answer lists events of that kind and only
    from its earliest one on."""
    now = now or _now()
    today = today or date.today()
    ticker = ticker.upper()
    check = db.get(ActionCheck, ticker)
    if check is None:
        check = ActionCheck(ticker=ticker, checked_at=now)
        db.add(check)
    check.checked_at = now
    if not isinstance(fetched, dict):
        check.error = "no answer from Yahoo"
        db.flush()
        return False

    floor = first_trade - timedelta(days=KEEP_BEFORE_FIRST_TRADE_DAYS)
    dividends = _clean_dividends(fetched.get("dividends"), floor, today)
    splits = _clean_splits(fetched.get("splits"), floor, today)

    # An answer with no event of a kind removes nothing of that kind: it is
    # what a degraded answer looks like, and a payer does not stop having a
    # history. An answer that does list events removes a stored one only
    # inside the span it covers (from its own earliest event on), so a cut-off
    # answer cannot take the older ones with it.
    stored_divs = {
        e.ex_date: e
        for e in db.scalars(select(DividendEvent).where(DividendEvent.ticker == ticker))
    }
    for day, (amount, currency) in dividends.items():
        row = stored_divs.get(day)
        if row is None:
            db.add(DividendEvent(ticker=ticker, ex_date=day, amount=amount,
                                 currency=currency, updated_at=now))
        elif not math.isclose(row.amount, amount, rel_tol=1e-9) or row.currency != currency:
            row.amount, row.currency, row.updated_at = amount, currency, now
    if dividends:
        covered_from = min(dividends)
        for day, row in stored_divs.items():
            if day >= covered_from and day not in dividends:
                db.delete(row)

    stored_splits = {
        e.date: e for e in db.scalars(select(SplitEvent).where(SplitEvent.ticker == ticker))
    }
    for day, ratio in splits.items():
        row = stored_splits.get(day)
        if row is None:
            db.add(SplitEvent(ticker=ticker, date=day, ratio=ratio, updated_at=now))
        elif not math.isclose(row.ratio, ratio, rel_tol=1e-9):
            row.ratio, row.updated_at = ratio, now
    if splits:
        covered_from = min(splits)
        for day, row in stored_splits.items():
            if day >= covered_from and day not in splits:
                db.delete(row)

    check.fetched_at = now
    check.error = ""
    db.flush()
    return True


def sync_due(pause: float = PAUSE_SECONDS) -> dict:
    """Read every due ticker (at most MAX_PER_RUN) and store the answers,
    one short transaction per ticker. Returns ``{"read": n, "failed": [...],
    "skipped": [...]}``. Never raises for a ticker: a failure is stamped and
    logged, and the next ticker is read."""
    result: dict = {"read": 0, "failed": [], "skipped": []}
    with SessionLocal() as db:
        wanted = due_tickers(db)
        span = _trade_span(db)
    if not wanted:
        return result
    batch, later = wanted[:MAX_PER_RUN], wanted[MAX_PER_RUN:]
    in_a_row = 0
    for i, ticker in enumerate(batch):
        if in_a_row >= STORM_FAILURES:
            # Yahoo is failing: stop asking, and stamp the rest so the next
            # tick does not start over with them.
            result["skipped"] = batch[i:] + later
            _stamp_skipped(result["skipped"])
            log.warning(
                "dividends/splits: %d failures in a row, %d ticker(s) left for later",
                in_a_row, len(result["skipped"]),
            )
            break
        if i and pause > 0:
            time.sleep(pause)
        try:
            fetched = market_data.fetch_actions(ticker)
        except Exception as exc:  # fetch_actions never raises; a stub might
            log.warning("dividends/splits: read of %s raised %s", ticker, type(exc).__name__)
            fetched = None
        ok = False
        try:
            with SessionLocal() as db:
                ok = store(db, ticker, fetched, span[ticker][0])
                db.commit()
        except Exception:
            log.exception("dividends/splits: storing %s failed", ticker)
        if ok:
            result["read"] += 1
            in_a_row = 0
        else:
            result["failed"].append(ticker)
            in_a_row += 1
    if result["read"] or result["failed"]:
        log.info(
            "dividends/splits: read %d ticker(s), %d failed%s",
            result["read"], len(result["failed"]),
            f" ({', '.join(result['failed'])})" if result["failed"] else "",
        )
    return result


def _stamp_skipped(tickers: list[str]) -> None:
    """Mark tickers as asked just now without asking (see STORM_FAILURES)."""
    now = _now()
    try:
        with SessionLocal() as db:
            for ticker in tickers:
                check = db.get(ActionCheck, ticker)
                if check is None:
                    db.add(ActionCheck(ticker=ticker, checked_at=now,
                                       error="not asked: Yahoo was failing"))
                else:
                    check.checked_at = now
                    check.error = "not asked: Yahoo was failing"
            db.commit()
    except Exception:
        log.exception("dividends/splits: stamping the skipped tickers failed")


def status(db: Session) -> dict:
    """For /api/status: when a history was last read, and the tickers whose
    last attempt failed. Read from the table, so it survives a restart."""
    newest = db.scalar(select(func.max(ActionCheck.fetched_at)))
    failed = sorted(
        c.ticker for c in db.scalars(select(ActionCheck).where(ActionCheck.error != ""))
    )
    return {
        "last": newest.replace(tzinfo=timezone.utc).isoformat() if newest else None,
        "failed": failed,
    }


# ---------- offline readers ----------


def dividends_by_ticker(db: Session) -> dict[str, list[DividendEvent]]:
    out: dict[str, list[DividendEvent]] = {}
    for e in db.scalars(select(DividendEvent).order_by(DividendEvent.ticker, DividendEvent.ex_date)):
        out.setdefault(e.ticker, []).append(e)
    return out


def splits_by_ticker(db: Session) -> dict[str, list[SplitEvent]]:
    out: dict[str, list[SplitEvent]] = {}
    for e in db.scalars(select(SplitEvent).order_by(SplitEvent.ticker, SplitEvent.date)):
        out.setdefault(e.ticker, []).append(e)
    return out
