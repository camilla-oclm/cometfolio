"""Push notifications for triggered alerts, and one-off notices.

One channel for now: a Discord webhook, configured in Settings next to the
other integrations. Pushes are best-effort — a failed post is logged and
surfaced in /api/status, but never blocks alert evaluation; the trigger is
already stamped in the database and visible in the app either way. The HTTP
POST itself runs on a short-lived daemon thread with a bounded grace wait,
so a hung webhook cannot stall the alert endpoints for the full TIMEOUT.

A failed push is sent again: each POST is counted on the alert
(push_attempts, committed before the POST) and a success stamps pushed_at.
The 15-minute maintenance check re-sends, marked "(delayed)", what fired in
the last RETRY_WINDOW and is not pushed, until MAX_PUSH_ATTEMPTS POSTs were
tried. An alert that fired while Discord was off made no attempt and is
never sent later.

A notice (``send_notice``: how a One Button run ended) has no row to count
tries on: the calling background thread tries it a few times and gives up.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Alert, AlertRule
from app.services.clock import local_time_of_utc

log = logging.getLogger(__name__)

WEBHOOK_PREFIXES = (
    "https://discord.com/api/webhooks/",
    "https://discordapp.com/api/webhooks/",
)
TIMEOUT = 10.0
# How long push_alerts waits for its webhook thread before detaching. The
# common case (Discord answering promptly) finishes inside it, keeping
# last_push/last_error fresh when the caller returns; a hung webhook stops
# blocking the request path after this instead of the full TIMEOUT — the
# daemon thread finishes the post (and the observability update) on its own.
PUSH_GRACE_SECONDS = 1.0
# Discord rejects content over 2000 chars; leave headroom. More alerts than
# fit go out as several messages.
MAX_CONTENT = 1900
# A failed push is retried by the 15-minute check until this many POSTs
# were tried for the trigger (the first included) or it fired this long ago.
MAX_PUSH_ATTEMPTS = 5
RETRY_WINDOW = timedelta(hours=24)
# Seconds to wait before each try of a notice: one try per entry.
NOTICE_WAITS = (0, 30, 120)

# Observability for /api/status (None = never / no error).
last_push: float | None = None
last_error: str | None = None

# Alert ids whose POST may still be running: a worker outlives push_alerts
# when the webhook is slow (it waits PUSH_GRACE_SECONDS, the POST up to
# TIMEOUT). The retry pass skips them. A count, not a set: a re-armed alert
# can fire again while its earlier POST is still out.
_flight_lock = threading.Lock()
_in_flight: Counter[int] = Counter()
# Pushes that succeeded but whose pushed_at could not be written (the
# database was busy): {alert id: (triggered_at, pushed_at)}. The next retry
# pass writes them before it picks anything to send.
_unstamped: dict[int, tuple[datetime, datetime]] = {}

_RULE_TEXT = {
    AlertRule.PRICE_ABOVE: "price above",
    AlertRule.PRICE_BELOW: "price below",
    AlertRule.DAY_GAIN: "day gain ≥",
    AlertRule.DAY_LOSS: "day loss ≥",
    AlertRule.COST_ABOVE: "above your cost",
    AlertRule.COST_BELOW: "below your cost",
}


def _format_alert(alert: Alert) -> str:
    from app.services.quotes import display_currency

    ccy = display_currency(alert.ticker)
    if alert.rule in (AlertRule.PRICE_ABOVE, AlertRule.PRICE_BELOW):
        rule = f"{_RULE_TEXT[alert.rule]} {alert.threshold:,.2f} {ccy}"
    elif alert.rule in (AlertRule.COST_ABOVE, AlertRule.COST_BELOW):
        rule = f"{alert.threshold:g}% {_RULE_TEXT[alert.rule]}"
    else:
        rule = f"{_RULE_TEXT[alert.rule]} {alert.threshold:g}%"
    line = f"**{alert.ticker}** {rule}"
    if alert.triggered_price is not None:
        line += f" — triggered at {alert.triggered_price:,.2f} {ccy}"
    if alert.notes:
        line += f" ({alert.notes})"
    return line


def _fired_at(alert: Alert) -> str:
    """When the alert fired, on the local clock: the time alone today, with
    the date before that."""
    when = local_time_of_utc(alert.triggered_at)
    if when.date() == datetime.now().astimezone().date():
        return f"{when:%H:%M}"
    return f"{when:%Y-%m-%d %H:%M}"


def _messages(fired: list[Alert], delayed: bool = False) -> list[tuple[str, list[Alert]]]:
    """(content, the alerts it names) for as many messages as ``fired`` needs
    to stay within MAX_CONTENT."""
    head = "\U0001f514 Portfolio alert" + ("s" if len(fired) > 1 else "")
    if delayed:
        head += " (delayed)"
    out: list[tuple[str, list[Alert]]] = []
    content, named = head, []
    for a in fired:
        line = _format_alert(a)
        if delayed:
            line += f" · fired {_fired_at(a)}"
        line = line[: MAX_CONTENT - len(head) - 1]  # one line must fit a message
        if named and len(content) + 1 + len(line) > MAX_CONTENT:
            out.append((content, named))
            content, named = head, []
        content += "\n" + line
        named.append(a)
    out.append((content, named))
    return out


def send(url: str, content: str) -> None:
    """POST one message to a Discord webhook; raises on any failure."""
    resp = httpx.post(url, json={"content": content[:MAX_CONTENT]}, timeout=TIMEOUT)
    resp.raise_for_status()


def safe_error(exc: Exception) -> str:
    """A short, user-safe description of a webhook failure.

    Never build this from ``str(exc)``: httpx embeds the full request URL —
    including the webhook's secret token — in HTTPStatusError text, and that
    string is surfaced via /api/status and the discord/test 502. Report the
    status code or the exception type only.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Discord rejected the request (HTTP {exc.response.status_code})"
    if isinstance(exc, httpx.TimeoutException):
        return "Discord webhook timed out"
    return f"Discord webhook error ({type(exc).__name__})"


def send_notice(url: str, content: str) -> bool:
    """Send one message that belongs to no alert, trying again after a pause
    when the POST fails; True once it got through. It blocks for the waits
    and the POSTs, so only a background thread may call it."""
    global last_push, last_error
    for wait in NOTICE_WAITS:
        if wait:
            time.sleep(wait)
        try:
            send(url, content)
        except Exception as exc:  # the webhook URL is a secret: describe, never print it
            last_error = safe_error(exc)
            log.warning("Discord notice failed: %s", last_error)
            continue
        last_push = time.time()
        last_error = None
        return True
    return False


def _push_worker(url: str, messages: list[tuple[str, list[tuple[int, datetime]]]]) -> None:
    """The blocking webhook POSTs plus the observability update, run on their
    own daemon thread. Each message comes with (alert id, triggered_at) per
    alert it names: plain values, never ORM rows, since this thread can
    outlive the caller's session. A success is stamped before the ids leave
    the in-flight count, so a retry pass never sees a sent alert as unsent.
    The first failure stops the rest; they stay unpushed. Calls ``send``
    through the module global so tests (and the Settings test button seam)
    keep working."""
    global last_push, last_error
    waiting = [i for _, sent in messages for i, _ in sent]
    try:
        for content, sent in messages:
            try:
                send(url, content)
            except Exception as exc:  # a webhook hiccup must not break evaluation
                last_error = safe_error(exc)
                log.warning("Discord alert push failed: %s", safe_error(exc))
                return
            last_push = time.time()
            last_error = None
            log.info("pushed %d alert(s) to Discord", len(sent))
            _stamp_pushed(sent, datetime.now(timezone.utc))
            ids = [i for i, _ in sent]
            _land(ids)
            del waiting[: len(ids)]
    finally:
        _land(waiting)


def _land(ids: list[int]) -> None:
    with _flight_lock:
        _in_flight.subtract(ids)
        for i in ids:
            if _in_flight[i] <= 0:
                del _in_flight[i]


def _write_stamps(db: Session, stamps: dict[int, tuple[datetime, datetime]]) -> None:
    """pushed_at for each {id: (triggered_at, pushed_at)}, on the SAME trigger
    only: an alert re-armed (or re-armed and fired again) while its POST ran
    keeps its new state. Commits."""
    for alert_id, (triggered_at, pushed_at) in stamps.items():
        db.execute(
            update(Alert)
            .where(
                Alert.id == alert_id,
                Alert.triggered_at == triggered_at,
                Alert.pushed_at.is_(None),
            )
            .values(pushed_at=pushed_at)
        )
    db.commit()


def _stamp_pushed(sent: list[tuple[int, datetime]], when: datetime) -> None:
    """Record a successful push in a short session of the worker's own (the
    caller's session may be closed by now). If that write fails, the stamp
    is handed to the next retry pass instead."""
    stamps = {alert_id: (triggered_at, when) for alert_id, triggered_at in sent}
    try:
        with SessionLocal() as db:
            _write_stamps(db, stamps)
    except Exception as exc:
        log.warning(
            "could not record %d pushed alert(s) (%s); the next check will",
            len(stamps), type(exc).__name__,
        )
        with _flight_lock:
            _unstamped.update(stamps)


def _webhook(db: Session) -> str:
    """The webhook URL when Discord alerts are on and configured, else ''."""
    from app.routers.settings import get_setting, truthy

    if not truthy(get_setting(db, "discord_alerts_enabled")):
        return ""
    return get_setting(db, "discord_webhook_url").strip()


def _dispatch(db: Session, url: str, alerts: list[Alert], delayed: bool) -> None:
    """Count the attempt on each alert and commit it, then POST on a daemon
    thread, waited for at most PUSH_GRACE_SECONDS. The ids count as in
    flight from before that commit until the worker is done, so a retry
    pass can never pick an alert whose POST may be running."""
    messages = [
        (content, [(a.id, a.triggered_at) for a in named])
        for content, named in _messages(alerts, delayed)
    ]
    ids = [alert_id for _, sent in messages for alert_id, _ in sent]
    with _flight_lock:
        _in_flight.update(ids)
    for a in alerts:
        a.push_attempts = (a.push_attempts or 0) + 1
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        log.warning(
            "could not record the push attempt of %d alert(s) (%s); sending anyway",
            len(ids), type(exc).__name__,
        )
    worker = threading.Thread(
        target=_push_worker,
        args=(url, messages),
        name="discord-push",
        daemon=True,
    )
    try:
        worker.start()
    except Exception:
        _land(ids)
        raise
    worker.join(PUSH_GRACE_SECONDS)


def push_alerts(db: Session, fired: list[Alert]) -> None:
    """Best-effort Discord push for newly triggered alerts.

    The message is built here — the ORM rows need the caller's live session —
    but the HTTP POST runs on a short-lived daemon thread. push_alerts waits
    at most PUSH_GRACE_SECONDS for it (a prompt Discord answer lands inside
    that), so a hung webhook can't pin an alert endpoint for the full
    TIMEOUT; the worker updates last_push/last_error whenever it finishes.
    Each alert's push_attempts is raised and committed before the POST, and
    a success stamps pushed_at. With Discord off or no webhook nothing is
    tried: push_attempts stays 0 and the alert is never sent later.
    """
    if not fired:
        return
    url = _webhook(db)
    if url:
        _dispatch(db, url, fired, delayed=False)


def retry_unpushed(db: Session, skip: set[int] | frozenset[int] = frozenset()) -> list[int]:
    """Send again, in one message marked "(delayed)", every alert whose push
    failed: fired within RETRY_WINDOW, not pushed, tried at least once and
    fewer than MAX_PUSH_ATTEMPTS times. Only the 15-minute maintenance check
    calls this: the polled alert endpoints evaluate too and would spend the
    tries in seconds. ``skip`` holds what that check fired moments ago (its
    first attempt was just made); alerts whose POST may still be running
    are left alone too. Returns the ids sent."""
    _drain_unstamped(db)
    url = _webhook(db)
    if not url:
        return []
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - RETRY_WINDOW
    with _flight_lock:
        busy = set(_in_flight) | set(_unstamped) | set(skip)
    due = [
        a
        for a in db.scalars(
            select(Alert)
            .where(
                Alert.triggered_at.is_not(None),
                Alert.triggered_at >= cutoff,
                Alert.pushed_at.is_(None),
                Alert.push_attempts >= 1,
                Alert.push_attempts < MAX_PUSH_ATTEMPTS,
            )
            .order_by(Alert.triggered_at, Alert.id)
        ).all()
        if a.id not in busy
    ]
    if not due:
        return []
    log.info("re-sending %d alert(s) whose Discord push failed", len(due))
    _dispatch(db, url, due, delayed=True)
    return [a.id for a in due]


def _drain_unstamped(db: Session) -> None:
    """Write the stamps a worker could not (see _stamp_pushed)."""
    with _flight_lock:
        stamps = dict(_unstamped)
    if not stamps:
        return
    try:
        _write_stamps(db, stamps)
    except Exception as exc:
        db.rollback()
        log.warning(
            "could not record %d pushed alert(s) (%s); trying again next check",
            len(stamps), type(exc).__name__,
        )
        return
    with _flight_lock:
        for alert_id, stamp in stamps.items():
            if _unstamped.get(alert_id) == stamp:
                del _unstamped[alert_id]
