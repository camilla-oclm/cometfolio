"""Background maintenance: periodic market-data refresh, a daily portfolio
snapshot, and rolling database backups. Runs as an asyncio task started from
the FastAPI lifespan — no external scheduler needed for a local app.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import DATA_DIR, SessionLocal, create_private_file, make_private_dir
from app.models import Alert, Setting, Snapshot, Transaction, WatchlistItem
from app.services import fx, market_data, price_store
from app.services.quotes import display_currency

log = logging.getLogger(__name__)

REFRESH_INTERVAL_SECONDS = 15 * 60
BACKUP_KEEP = 14
# A symbol Yahoo names no currency for (a sold name it no longer lists) is
# asked on UNANSWERED_FREE_TRIES refreshes in a row, then at most once every
# UNANSWERED_RETRY_SECONDS until it answers; one answer clears its count.
# The count lives in one settings row (UNANSWERED_KEY, JSON
# {symbol: {"fails": n, "last": ISO UTC}}) so a restart does not start over.
UNANSWERED_FREE_TRIES = 3
UNANSWERED_RETRY_SECONDS = 24 * 3600
UNANSWERED_KEY = "yahoo_unanswered"

# Observability for /api/status
last_refresh: float | None = None
last_snapshot: str | None = None
last_backup: str | None = None
last_prune: str | None = None
# The nightly price-store prune's last result this process
# ({date, tickers, rows, removed}); None until it has run.
last_price_prune: dict | None = None


async def run_forever() -> None:
    await asyncio.sleep(5)  # let the server finish booting
    while True:
        # Each step does blocking yfinance/SQLite I/O; run it in a worker thread
        # so the event loop keeps serving API requests instead of freezing for
        # the whole Yahoo round-trip every 15 minutes (worst at cold start).
        for step in (
            refresh_market_data,
            check_alerts,
            daily_tasks,
            backup_daily,
            sync_actions,
            summarize_transcripts,
        ):
            try:
                await asyncio.to_thread(step)
            except Exception:
                log.exception("%s failed", step.__name__)
        await asyncio.sleep(REFRESH_INTERVAL_SECONDS)


def sync_actions() -> None:
    """Read the dividends and splits Yahoo lists for each holding into the
    store (stage 9): once a day per ticker, on stored stamps of its own, so
    it is a no-op on every other tick and after a restart. The suggestions,
    the Income panel and the split offers are worked out from the store on
    read; nothing here records a dividend or applies a split."""
    from app.services import actions

    actions.sync_due()


def dividend_check_status() -> dict:
    """``{"last": ISO | None, "failed": [tickers]}`` for /api/status: when a
    dividend and split history was last read, and whose last read failed."""
    from app.services import actions

    with SessionLocal() as db:
        return actions.status(db)


def _tracked_tickers(db) -> tuple[list[str], str | None]:
    """(tickers worth keeping fresh, the day their stored closes start, ISO).

    The start is five days before the first transaction, or 20 December of
    the year before when that is earlier: the Holdings table's year-to-date
    price move starts from the last close of the year before, and a book
    that began this year would otherwise never have it. None with no
    transactions."""
    from app.services import portfolio as engine
    from app.services import price_moves

    txs = list(db.scalars(select(Transaction)).all())
    state = engine.replay(txs)
    tickers = set(engine.open_positions(state))
    # Sold out this week: the day change still counts them up to the sale.
    tickers |= set(engine.recently_traded(txs))
    tickers |= {w.ticker for w in db.scalars(select(WatchlistItem)).all()}
    tickers |= {a.ticker for a in db.scalars(select(Alert)).all()}
    first = min((t.date for t in txs), default=None)
    if first is None:
        return sorted(tickers), None
    start = min(first - timedelta(days=5), price_moves.store_floor(date.today()))
    return sorted(tickers), start.isoformat()


def tracked_symbols(db) -> tuple[list[str], list[str], str | None]:
    """Everything worth quoting: (tickers + benchmark, FX pairs into the
    base currency, earliest transaction date ISO). Shared by the 15-min
    warmer and the dashboard's force-refresh endpoint so the two can never
    disagree about what "everything" means."""
    from app.routers.settings import get_setting

    tickers, start = _tracked_tickers(db)
    if not tickers:
        return [], [], start
    base = get_setting(db, "base_currency")
    benchmark = get_setting(db, "benchmark").strip().upper() or "SPY"
    symbols = tickers + [benchmark]
    currencies = {display_currency(t) for t in symbols}
    # The Tax page reads stored rates only, and crosses every currency through
    # the base: its own currency's pair is all it needs beyond these.
    tax = (get_setting(db, "tax_currency") or "").strip().upper()
    if tax:
        currencies.add(tax)
    pairs = [f"{c}{base}=X" for c in currencies if c != base]
    return symbols, pairs, start


def refresh_market_data() -> None:
    """Top up the price store and re-warm the quote cache for everything
    tracked — FX pairs included, and FORCED: QUOTE_TTL outlives the 15-min
    cadence, so without fresh=True the still-warm entries would be skipped
    here and then expire mid-cycle, right back into the cold-dashboard gap
    this design removes."""
    global last_refresh

    with SessionLocal() as db:
        symbols, pairs, start = tracked_symbols(db)
        traded = list(db.scalars(select(Transaction.ticker).distinct()).all())
    if not symbols:
        return
    start = start or (date.today() - timedelta(days=365)).isoformat()

    price_store.get_closes(symbols, start)
    if pairs:
        price_store.get_closes(pairs, start)

    quotes = market_data.get_quotes(symbols + pairs, fresh=True)
    # The quotes carry Yahoo's current daily bars: cross-check the store
    # against them so a history left on a stale adjustment basis is
    # rewritten within one cycle instead of waiting for a delta fetch.
    price_store.verify_against_quotes(quotes, start)
    # Those bars reach five sessions back. Once a day (its own clock) the
    # store is checked over the last weeks too: Yahoo serves some sessions
    # later than that, and the hole would stay.
    price_store.verify_recent(start)
    # A few histories per refresh, once per database: the small dividends the
    # store never took in before 2026-12-22.
    price_store.heal_dividend_basis(start)
    # Exited names too: the offline Transactions list prices their buys.
    store_currencies(symbols + traded)
    last_refresh = time.time()
    log.info("refreshed %d tickers (+%d fx pairs)", len(symbols), len(pairs))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _load_unanswered() -> dict[str, dict]:
    with SessionLocal() as db:
        row = db.get(Setting, UNANSWERED_KEY)
        raw = row.value if row else ""
    try:
        return {
            str(t): {"fails": int(v["fails"]), "last": str(v["last"])}
            for t, v in (json.loads(raw) if raw else {}).items()
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        log.warning("unreadable %s setting, starting the count over", UNANSWERED_KEY)
        return {}


def _save_unanswered(tally: dict[str, dict]) -> None:
    with SessionLocal() as db:
        row = db.get(Setting, UNANSWERED_KEY)
        if tally:
            value = json.dumps(tally, sort_keys=True)
            if row is None:
                db.add(Setting(key=UNANSWERED_KEY, value=value))
            else:
                row.value = value
        elif row is not None:
            db.delete(row)
        db.commit()


def _due(entry: dict | None, now: datetime) -> bool:
    """Ask Yahoo about a symbol now? Yes until UNANSWERED_FREE_TRIES failures
    in a row, then once UNANSWERED_RETRY_SECONDS have passed since the last."""
    if entry is None or entry["fails"] < UNANSWERED_FREE_TRIES:
        return True
    try:
        last = datetime.fromisoformat(entry["last"])
    except ValueError:
        return True
    return (now - last).total_seconds() >= UNANSWERED_RETRY_SECONDS


def store_currencies(symbols: list[str]) -> int:
    """Give every symbol a stored quote currency (fx's ticker_meta). Yahoo's
    info (cached) is asked only for symbols with none yet: tracked_symbols
    has just read it for the tracked ones, so in practice only an exited
    name the table lacks costs a call. A name that gets no answer is asked
    again on the next refreshes, then once a day (_due); the holdings,
    watchlist and alert names are unaffected, since tracked_symbols reads
    their info and get_quotes prices them on every refresh. Then whatever
    Yahoo reported since the last save, new or changed, is written in one
    short transaction of its own: this thread holds no other one.
    Best-effort; returns the rows written."""
    try:
        wanted = sorted({s.upper() for s in symbols if s and not s.upper().endswith("=X")})
        tally = _load_unanswered()
        before = json.dumps(tally, sort_keys=True)
        now = _utcnow()
        for s in wanted:
            if fx.stored_currency(s) is None and _due(tally.get(s), now):
                fx.ticker_currency(s)  # remembered when the info names one
                if fx.stored_currency(s) is None:
                    fails = tally.get(s, {"fails": 0})["fails"] + 1
                    tally[s] = {"fails": fails, "last": now.isoformat()}
                    if fails == UNANSWERED_FREE_TRIES:
                        log.info("%s: no currency from Yahoo %d times in a row, "
                                 "asking once a day from now on", s, fails)
            if fx.stored_currency(s) is not None:
                tally.pop(s, None)  # answered, here or anywhere else
        # A name no longer in the book (its trades deleted) leaves the count.
        tally = {t: v for t, v in tally.items() if t in wanted}
        if json.dumps(tally, sort_keys=True) != before:
            _save_unanswered(tally)
        return fx.save_reported()
    except Exception:
        log.exception("storing ticker currencies failed")
        return 0


def check_alerts() -> None:
    """Evaluate price/move alerts right after quotes were refreshed, so
    triggers are recorded even when no browser tab is open; then re-send the
    Discord pushes that failed, and send the day-before earnings reminder
    when one is due (stored calendar only, no network). The retry runs from here only (the polled
    alert endpoints evaluate too), and never for what fired in this same
    check: its first attempt has only just been made."""
    from app.services import alerts, earnings, notify

    with SessionLocal() as db:
        fired = alerts.evaluate(db)
        notify.retry_unpushed(db, skip={a.id for a in fired})
        try:  # the day-before earnings reminder never breaks the check
            earnings.send_reminders(db)
        except Exception as exc:
            db.rollback()
            log.warning("earnings reminder failed (%s)", type(exc).__name__)


_BACKUP_NAME = re.compile(r"portfolio-(\d{4}-\d{2}-\d{2})\.db$")


def _latest_backup() -> tuple[str, Path] | None:
    """(date, path) of the newest backups/portfolio-YYYY-MM-DD.db file."""
    folder = DATA_DIR / "backups"
    if not folder.is_dir():
        return None
    found = [(m.group(1), p) for p in folder.iterdir() if (m := _BACKUP_NAME.match(p.name))]
    return max(found) if found else None


def latest_backup_date() -> str | None:
    """Date (ISO) of the newest backups/portfolio-YYYY-MM-DD.db file, or None.
    Read from disk so it survives a restart (the in-memory stamp did not)."""
    newest = _latest_backup()
    return newest[0] if newest else None


def latest_backup_bytes() -> int | None:
    """Size of that newest nightly backup file, or None."""
    newest = _latest_backup()
    if newest is None:
        return None
    try:
        return newest[1].stat().st_size
    except OSError:
        return None


def latest_snapshot_date() -> str | None:
    """Date (ISO) of the newest Snapshot row, or None."""
    with SessionLocal() as db:
        newest = db.scalar(select(func.max(Snapshot.date)))
    return newest.isoformat() if newest else None


def daily_tasks() -> None:
    """Once per calendar day: snapshot portfolio value,
    refresh the earnings-calendar cache (one Alpha Vantage call, its own
    once-per-day stamp; a no-op without a configured key), and run the
    retention passes — news tables and the price store's dead tickers."""
    global last_snapshot, last_prune, last_price_prune
    from app.routers.settings import get_setting
    from app.services import earnings, news, transcripts
    from app.services import portfolio as engine

    today = date.today()
    with SessionLocal() as db:
        earnings.ensure_fresh(db)
        # Post-print transcripts ride the leftover AV budget (own daily
        # stamp; the calendar's reserved call is untouchable by design).
        transcripts.fetch_due(db)
        if last_prune != today.isoformat():
            news.prune(db)  # retention for briefs/articles/snapshots (once a day)
            # Histories nobody reads any more (see price_store's retention
            # notes for what "nobody" spans); logs what went at WARNING.
            last_price_prune = price_store.prune_untracked(db)
            last_prune = today.isoformat()
            # Anchor-level alerts follow the open record; extraction keeps
            # them current for report-driven changes, this pass catches the
            # time-driven ones (a follow window running out). Best-effort.
            try:
                from app.services import advice

                advice.sync_level_alerts(db)
            except Exception:
                log.exception("anchor-level alert sync failed")
        existing = db.get(Snapshot, today)
        if existing is None:
            base = get_setting(db, "base_currency")
            txs = list(db.scalars(select(Transaction)).all())
            if txs:
                summary = engine.build_summary(txs, base_currency=base)
                # Only record clean data — a Yahoo outage must not write zeros.
                if summary.unpriced_count == 0 and summary.total_value > 0:
                    stmt = sqlite_insert(Snapshot).values(
                        date=today,
                        currency=base,
                        total_value=summary.total_value,
                        cost_basis=summary.total_cost_basis,
                    ).on_conflict_do_nothing(index_elements=["date"])
                    db.execute(stmt)
                    db.commit()
                    last_snapshot = today.isoformat()
        # The Goal page's monthly forecast log (2026-09-14): one row per
        # calendar month, so the ETA has a track record. Best-effort.
        try:
            from app.services import goal as goal_service

            goal_service.log_eta(db, get_setting(db, "base_currency"))
        except Exception:
            log.exception("goal ETA log failed")


def backup_daily() -> None:
    """The day's database backup, once. A step of its own, so no failure in
    the daily jobs before it can cost a day's backup."""
    global last_backup

    today = date.today()
    backup_file = DATA_DIR / "backups" / f"portfolio-{today.isoformat()}.db"
    if not backup_file.exists():
        backup_db(backup_file)
        last_backup = today.isoformat()


def summarize_transcripts() -> None:
    """Small one-time LLM briefs for stored earnings-call transcripts (the
    Calendar tab's tap-open cards). Every 15-minute tick rather than daily:
    when the single-flight LLM gate was busy, the next tick retries. A
    cheap no-op when nothing is due."""
    from app.services import transcripts

    with SessionLocal() as db:
        transcripts.summarize_due(db)


def snapshot_db(source_path, dst_path) -> None:
    """A consistent copy of the database at ``source_path`` written to
    ``dst_path`` (which must not exist) through the sqlite backup API, safe
    for a WAL database; raises unless the copy passes PRAGMA integrity_check.
    The copy is created with mode 600 before SQLite opens it, so it is never
    readable by another user, whatever the umask (its journal takes the same
    mode). Shared by the nightly backup and the Settings page's download."""
    if not create_private_file(dst_path):
        raise FileExistsError(dst_path)
    src = sqlite3.connect(source_path)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
            row = dst.execute("PRAGMA integrity_check").fetchone()
            if not row or row[0] != "ok":
                raise sqlite3.DatabaseError(f"integrity_check failed: {row}")
        finally:
            dst.close()
    finally:
        src.close()


def backup_db(target) -> None:
    """Consistent SQLite backup via the backup API, pruned to BACKUP_KEEP.

    Writes to a temp file and renames onto ``target`` only after the copy
    succeeds and passes an integrity check. Otherwise a failed/interrupted
    backup (disk full, power cut mid-copy) would leave a partial
    ``portfolio-<date>.db`` that daily_tasks' ``exists()`` gate treats as done,
    suppressing every retry for the rest of the day and shipping the corrupt
    file to S3."""
    source_path = DATA_DIR / "portfolio.db"
    if not source_path.exists():
        return
    # backups/ is 700 and every file in it 600 (B7): the copy holds the
    # stored API key and webhook like the live file does.
    make_private_dir(target.parent)
    tmp = target.with_suffix(".db.tmp")  # not matched by the portfolio-*.db glob
    tmp.unlink(missing_ok=True)
    try:
        snapshot_db(source_path, tmp)
        tmp.replace(target)  # atomic publish
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    backups = sorted(target.parent.glob("portfolio-*.db"))
    for old in backups[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)
    log.info("database backed up to %s", target.name)
