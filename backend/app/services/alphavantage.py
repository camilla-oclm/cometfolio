"""Central Alpha Vantage gate — ONE place spends the free tier's 25-call/day
budget, so the accounting can't lie and no consumer can starve another.

Rules: the earnings calendar's single daily call is RESERVED (enrichment
draws from the rest); budget days follow UTC (AV's presumed reset); a
refusal or an AV rate-limit notice is a silent no-op for the consumer
(stale cache, skipped enrichment — never an error surface). The One Button
never touches this: every AV spend rides the background maintenance loop.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

API_URL = "https://www.alphavantage.co/query"
DAILY_BUDGET = 25
CALENDAR_RESERVE = 1  # always held back for the earnings calendar
BUDGET_KEY = "alphavantage_budget"
FETCH_TIMEOUT_SECONDS = 60
# AV's free tier also paces: bursts get a "spread your requests out"
# notice (NOT the daily cap). Space consecutive calls out instead.
MIN_CALL_INTERVAL_SECONDS = 1.6
_last_call_at = 0.0
# Substrings of the notice payloads AV answers instead of data when a key
# is missing/invalid or the daily limit is hit.
NOTICE_KEYS = ("Information", "Note", "Error Message")


def api_key(db: Session) -> str:
    from app.routers.settings import get_setting  # late: routers import services

    return get_setting(db, "alphavantage_api_key").strip()


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def budget_state(db: Session) -> dict:
    """{"day", "used", "exhausted"} for the current UTC day."""
    from app.routers.settings import get_setting

    raw = get_setting(db, BUDGET_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict) or data.get("day") != _today():
        return {"day": _today(), "used": 0, "exhausted": False}
    return {
        "day": _today(),
        "used": int(data.get("used") or 0),
        "exhausted": bool(data.get("exhausted")),
    }


def _save(db: Session, state: dict) -> None:
    from app.routers.settings import _set_setting

    _set_setting(db, BUDGET_KEY, json.dumps(state))
    db.commit()


def remaining(db: Session, use_reserve: bool = False) -> int:
    s = budget_state(db)
    if s["exhausted"]:
        return 0
    ceiling = DAILY_BUDGET if use_reserve else DAILY_BUDGET - CALENDAR_RESERVE
    return max(0, ceiling - s["used"])


def _describe(exc: Exception) -> str:
    """Log-safe error text: the status code or exception type, never the
    URL (which carries the key as a query parameter)."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is not None:
        return f"HTTP {status}"
    return type(exc).__name__


def get(
    db: Session,
    params: dict,
    *,
    purpose: str,
    use_reserve: bool = False,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> str | None:
    """One gated Alpha Vantage request. Returns the response text, or None
    when there is no key, no budget, a transport failure, or AV answered a
    notice instead of data (only the DAILY-cap notice marks the day
    exhausted; burst-pacing notices are transient). Consumers treat None
    as "keep what you have"."""
    key = api_key(db)
    if not key:
        return None
    if remaining(db, use_reserve=use_reserve) <= 0:
        log.info("alpha vantage: budget refused %s", purpose)
        return None
    state = budget_state(db)
    state["used"] += 1
    _save(db, state)
    global _last_call_at
    wait = MIN_CALL_INTERVAL_SECONDS - (time.monotonic() - _last_call_at)
    if wait > 0:
        time.sleep(wait)  # gate runs in background threads only — blocking is fine
    _last_call_at = time.monotonic()
    try:
        resp = httpx.get(
            API_URL, params={**params, "apikey": key}, timeout=timeout
        )
        resp.raise_for_status()
    except Exception as exc:
        # str(exc) of an HTTPStatusError embeds the request URL — apikey and
        # all — and this WARNING lands in the persistent journal.
        log.warning("alpha vantage: %s failed: %s", purpose, _describe(exc))
        return None
    body = resp.text
    notice = _notice(body)
    if notice is not None:
        # AV's notices can quote the key back; the log is persistent.
        notice = re.sub(re.escape(key), "***", notice, flags=re.IGNORECASE)
        log.warning("alpha vantage: %s answered a notice: %.140s", purpose, notice)
        lowered = notice.lower()
        # Only the DAILY cap exhausts the day; a burst-pacing notice
        # ("spread your requests out", "per second") is transient — the
        # consumer just retries on its own schedule.
        if "per day" in lowered or "daily" in lowered:
            state = budget_state(db)
            state["exhausted"] = True
            _save(db, state)
        return None
    log.info(
        "alpha vantage: %s ok (%d/%d used today)",
        purpose,
        budget_state(db)["used"],
        DAILY_BUDGET,
    )
    return body


def _notice(body: str) -> str | None:
    """The notice text when the payload is an AV notice instead of data.
    Real JSON payloads (e.g. transcripts) have data keys; notices are a
    single known key."""
    stripped = body.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        data = json.loads(stripped)
    except ValueError:
        return None
    if isinstance(data, dict) and data and set(data) <= set(NOTICE_KEYS):
        return " ".join(str(v) for v in data.values())
    return None
