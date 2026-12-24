"""Alpha Vantage earnings-calendar cache.

One gated API call returns the full upcoming US earnings calendar (CSV,
3-month horizon, every symbol at once). Only the rows for tickers the app
tracks (holdings + watchlist) are kept, as one JSON Setting — refreshed at
most once per calendar day from the background maintenance loop, through
the alphavantage gate's RESERVED call (the One Button and page reads can
never touch the AV budget).

The dates feed the advisor digests (deterministic "earnings YYYY-MM-DD"
per name line — the event-date mandate stops depending on the LLM gleaning
dates from news prose) and ride the holdings/watchlist APIs for display.
Reads NEVER touch the network: a missing or stale cache just means absent
dates. European listings (.MI, .DE, .PA…) don't appear in the US calendar
— their rows stay absent, never guessed.
"""
from __future__ import annotations

import csv
import io
import json
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Transaction, WatchlistItem
from app.services import alphavantage
from app.services.clock import local_date_of_utc
from app.services import portfolio as engine

log = logging.getLogger(__name__)

CACHE_KEY = "earnings_calendar"
HORIZON = "3month"
# Trailing days of already-happened report dates carried through refreshes
# (the forward-only calendar would otherwise erase them the day after a
# print). Originally a week for the transcript fetcher's retry window; now
# ~13 months so the Calendar tab's history accumulates organically — no
# backfill API calls, past dates simply stop being dropped (decided
# 2026-08-17).
KEEP_PAST_DAYS = 400
# After a calendar call that brought nothing (Alpha Vantage down, a notice,
# not the CSV) the next one waits this long: the 15-minute loop would
# otherwise spend the whole day's budget on it.
FAILED_KEY = "earnings_calendar_failed_at"
RETRY_AFTER_SECONDS = 3 * 3600


def api_key(db: Session) -> str:
    return alphavantage.api_key(db)


def cache(db: Session) -> dict:
    from app.routers.settings import get_setting

    raw = get_setting(db, CACHE_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def next_earnings(db: Session, tickers: list[str]) -> dict[str, str]:
    """{TICKER: 'YYYY-MM-DD'} of the next known report date (today or
    later), from the cache only — reads never touch the network."""
    events = cache(db).get("events") or {}
    if not isinstance(events, dict):
        return {}
    today = date.today().isoformat()
    out: dict[str, str] = {}
    for t in tickers:
        dates = sorted(
            d for d in events.get(t.upper(), []) if isinstance(d, str) and d >= today
        )
        if dates:
            out[t.upper()] = dates[0]
    return out


def _failed_recently(db: Session) -> bool:
    from app.routers.settings import get_setting

    try:
        failed = datetime.fromisoformat(get_setting(db, FAILED_KEY))
    except ValueError:
        return False
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - failed).total_seconds() < RETRY_AFTER_SECONDS


def ensure_fresh(db: Session) -> None:
    """Refresh the cache once per calendar day when a key is configured.
    Any failure keeps the stale cache — a missed refresh means a stale
    date, never an error surface — and is tried again after
    RETRY_AFTER_SECONDS."""
    from app.routers.settings import _set_setting

    key = api_key(db)
    if not key:
        return
    if local_date_of_utc(str(cache(db).get("fetched_at") or "")) == date.today():
        return  # already refreshed this (local) day — the stamp itself is UTC
    if _failed_recently(db):
        return
    try:
        refreshed = _refresh(db)
    except Exception as exc:  # parse flake — keep what we have
        log.warning("earnings calendar refresh failed: %s", exc)
        db.rollback()
        refreshed = False
    failed_at = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    _set_setting(db, FAILED_KEY, "" if refreshed else failed_at)
    db.commit()


def _tracked(db: Session) -> tuple[set[str], set[str]]:
    """(held, watched), uppercased."""
    txs = list(db.scalars(select(Transaction)).all())
    held = {t.upper() for t in engine.open_positions(engine.replay(txs))}
    watched = {t.upper() for t in db.scalars(select(WatchlistItem.ticker))}
    return held, watched


def _refresh(db: Session) -> bool:
    """One calendar call into the cache; False when it brought no calendar."""
    from app.routers.settings import _set_setting

    body = alphavantage.get(
        db,
        {"function": "EARNINGS_CALENDAR", "horizon": HORIZON},
        purpose="earnings calendar",
        use_reserve=True,  # the calendar owns the reserved daily call
    )
    if body is None:  # no key/budget, transport, or an AV notice — keep stale
        return False
    head = body.lstrip().splitlines()[0].lower() if body.strip() else ""
    if "symbol" not in head or "reportdate" not in head:
        # An empty body or an unexpected shape once parsed as "no events"
        # and wiped the cached calendar for the day.
        log.warning("earnings calendar: answer is not the CSV feed — keeping the stale cache")
        return False
    held, watched = _tracked(db)
    tracked = held | watched
    events: dict[str, list[str]] = {}
    fiscal_ends: dict[str, dict[str, str]] = {}
    for row in csv.DictReader(io.StringIO(body)):
        sym = (row.get("symbol") or "").strip().upper()
        day = (row.get("reportDate") or "").strip()
        fiscal = (row.get("fiscalDateEnding") or "").strip()
        if sym in tracked and day:
            events.setdefault(sym, []).append(day)
            if fiscal:
                fiscal_ends.setdefault(sym, {})[day] = fiscal
    # AV's calendar is FORWARD-looking: a report date drops out the day
    # after the print. Carry the trailing week over from the old cache so
    # the transcript fetcher's retry window survives refreshes.
    keep_from = (date.today() - timedelta(days=KEEP_PAST_DAYS)).isoformat()
    old = cache(db)
    for sym, days in (old.get("events") or {}).items():
        if not isinstance(days, list):
            continue
        for day in days:
            if keep_from <= str(day) <= date.today().isoformat():
                if str(day) not in events.get(sym, []):
                    events.setdefault(sym, []).append(str(day))
                    old_fiscal = (old.get("fiscal_ends") or {}).get(sym, {}).get(str(day))
                    if old_fiscal:
                        fiscal_ends.setdefault(sym, {})[str(day)] = old_fiscal
    # Dividend dates ride the same daily refresh (Yahoo info fields for
    # held names — the Calendar tab's best-effort dividend leg).
    from app.services import calendar as calendar_service  # late: avoids the import cycle

    dividends = calendar_service.capture_dividends(db, held)
    _set_setting(
        db,
        CACHE_KEY,
        json.dumps(
            {
                "fetched_at": datetime.now(timezone.utc)
                .replace(tzinfo=None)
                .isoformat(),
                "events": {t: sorted(set(ds)) for t, ds in sorted(events.items())},
                # reportDate -> fiscalDateEnding, the transcript fetcher's
                # quarter source (AV wants fiscal quarters, not report days)
                "fiscal_ends": fiscal_ends,
                "dividends": dividends,
            }
        ),
    )
    db.commit()
    log.info(
        "earnings calendar refreshed: dates for %d of %d tracked name(s), "
        "dividend fields for %d",
        len(events),
        len(tracked),
        len(dividends),
    )
    return True


# --- The day-before reminder (stage 7, D9) ----------------------------------
# One Discord message, sent by the 15-minute check, naming every holding that
# reports tomorrow. It reads the stored calendar only (never the network) and
# keeps a small record of what it sent, so each holding and report date is
# announced once.

REMINDER_SETTING = "earnings_reminder_enabled"
SENT_KEY = "earnings_reminders_sent"  # {"<report date>": ["TICKER", ...]}
REMINDER_HOUR = 9  # local hour: the first check at or after it sends


def _sent_record(db: Session) -> dict[str, list[str]]:
    from app.routers.settings import get_setting

    try:
        data = json.loads(get_setting(db, SENT_KEY) or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        d: [t for t in v if isinstance(t, str)]
        for d, v in data.items()
        if isinstance(d, str) and isinstance(v, list)
    }


def send_reminders(db: Session, now: datetime | None = None) -> list[str]:
    """Send the "earnings tomorrow" message when due; the tickers named, or
    [] when nothing was sent. ``now`` is the local wall clock (a seam for
    tests). On the local day before a holding's report date, the first call
    at or after REMINDER_HOUR sends ONE message for every open position that
    reports tomorrow and was not announced yet. A ticker is recorded only
    after the POST succeeded, so a failed POST is tried again by the next
    checks of that day and never after it (a report date that is today or
    past is not "tomorrow"); a day the app was down gets no late reminder.
    Never fetches. A webhook failure is logged by its safe description only."""
    from app.routers.settings import _set_setting, get_setting, truthy
    from app.services import notify

    if not truthy(get_setting(db, REMINDER_SETTING)):
        return []
    url = notify._webhook(db)  # "" when Discord alerts are off or have no webhook
    if not url:
        return []
    now = now or datetime.now()
    today = now.date()
    stored = _sent_record(db)
    record = {d: t for d, t in stored.items() if d >= today.isoformat()}
    changed = record != stored  # past dates are pruned
    sent: list[str] = []
    if now.hour >= REMINDER_HOUR:
        tomorrow = (today + timedelta(days=1)).isoformat()
        held = {
            t.upper()
            for t in engine.open_positions(
                engine.replay(list(db.scalars(select(Transaction)).all()))
            )
        }
        events = cache(db).get("events")
        events = events if isinstance(events, dict) else {}
        already = set(record.get(tomorrow, []))
        due = sorted(
            t
            for t in held
            if t not in already and tomorrow in (events.get(t) or [])
        )
        if due:
            try:
                notify.send(url, f"\U0001f4c5 Earnings tomorrow: {', '.join(due)}")
            except Exception as exc:  # the webhook URL is a secret: describe, never print it
                log.warning("earnings reminder not sent: %s", notify.safe_error(exc))
            else:
                record[tomorrow] = sorted(already | set(due))
                sent = due
                changed = True
    if changed:
        _set_setting(db, SENT_KEY, json.dumps(record) if record else "")
        db.commit()
    return sent
