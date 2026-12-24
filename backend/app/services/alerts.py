"""Price/move alert evaluation.

An alert is armed until its rule first matches, then stamped with the trigger
time/price and silent until the user re-arms it. Two things change that: a
day-move alert with ``repeat`` on becomes eligible again at the next session
(it fires at most once per session), and an alert with ``session_only`` on is
judged from regular-session data only. Evaluation runs from the background
refresh and lazily on API reads. Missing market data never fires an alert:
no quote, no trigger (absence of data must not look like a signal, same as
everywhere else in the app). New triggers are pushed to Discord when a
webhook is configured (services.notify); a push that failed is re-sent by the
15-minute maintenance check, never by the polled read endpoints.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import COST_RULES, DAY_RULES, Alert, AlertRule, Transaction, WatchlistItem
from app.services import market_data, notify
from app.services.clock import local_date_of_utc
from app.services.quotes import close_state, quote_state, session_asof

log = logging.getLogger(__name__)

# Wall-clock time of the last evaluation, for /api/status (None = never).
last_check: float | None = None

# evaluate() runs concurrently from the background loop and two polled read
# endpoints (each with its own Session). Serialize the select-match-claim so an
# alert can't be matched by two callers and pushed to Discord twice.
_eval_lock = threading.Lock()


def cost_trigger_price(rule: AlertRule, threshold: float, avg_cost: float | None) -> float | None:
    """The price a cost rule triggers at, for an average cost; None when the
    ticker has no average cost (not held)."""
    if avg_cost is None or avg_cost <= 0:
        return None
    sign = 1 if rule == AlertRule.COST_ABOVE else -1
    return avg_cost * (1 + sign * threshold / 100)


def matches(
    rule: AlertRule,
    threshold: float,
    price: float | None,
    day_pct: float | None,
    avg_cost: float | None = None,
) -> bool:
    if rule == AlertRule.PRICE_ABOVE:
        return price is not None and price >= threshold
    if rule == AlertRule.PRICE_BELOW:
        return price is not None and price <= threshold
    if rule == AlertRule.DAY_GAIN:
        return day_pct is not None and day_pct >= threshold
    if rule == AlertRule.DAY_LOSS:
        return day_pct is not None and day_pct <= -threshold
    if rule in COST_RULES:
        level = cost_trigger_price(rule, threshold, avg_cost)
        if price is None or level is None:
            return False
        return price >= level if rule == AlertRule.COST_ABOVE else price <= level
    return False


def average_costs(db: Session) -> dict[str, float]:
    """{ticker: average cost} of the positions open now, in each ticker's own
    currency (main units, the unit quote_state's price is in). One replay of
    all transactions: callers ask only when a cost alert is involved."""
    from app.services import portfolio

    txs = list(db.scalars(select(Transaction)).all())
    positions = portfolio.open_positions(portfolio.replay(txs))
    return {t: p.avg_cost for t, p in positions.items() if p.avg_cost > 0}


def judged_state(
    alert: Alert, ticker: str, quote: dict
) -> tuple[float | None, float | None] | None:
    """(price, day_change_pct) the alert is judged on, or None when it must
    not be evaluated now. An ordinary alert reads whatever print the quote
    carries. A session-only one reads regular-session data: a live regular
    print as is; nothing at all during pre-market / after-hours; on a closed
    session the official close (never a stale extended print), the day change
    already being measured to it; no session information at all is judged
    like an ordinary alert."""
    _, price, day_pct = quote_state(ticker, quote)
    if not alert.session_only:
        return price, day_pct
    close, session = close_state(ticker, quote)
    if session in ("pre", "post"):
        return None
    if session == "closed":
        if close is None:
            return None  # no official close to judge on
        return close, day_pct
    return price, day_pct


def eligible_again(alert: Alert, quote: dict, now: datetime) -> bool:
    """Whether a FIRED repeat alert may fire again: the quote's session is
    later than the one it fired in. Without a session date on the quote the
    app's local day stands in (local day of now vs local day of the trigger),
    and a fired alert with no recorded session uses the local day of its
    trigger stamp (it fired before repeat was switched on)."""
    last = alert.triggered_session or local_date_of_utc(alert.triggered_at)
    current = session_asof(quote) or local_date_of_utc(now)
    return last is None or current > last


def evaluate(db: Session) -> list[Alert]:
    """Check armed alerts (and fired repeat alerts) against live quotes; stamp
    and return new triggers."""
    global last_check
    last_check = time.time()
    # Claim triggers under the lock (select -> match -> commit), so a concurrent
    # caller can't match the same alert: it re-reads the candidates after our
    # commit (populate_existing, so a row its session already holds is
    # refreshed) and finds the new trigger stamp and session. The commit
    # publishes the claim; the Discord push happens after release so a slow
    # webhook doesn't block other evaluators.
    with _eval_lock:
        candidates = list(
            db.scalars(
                select(Alert)
                .where(or_(Alert.triggered_at.is_(None), Alert.repeat.is_(True)))
                .execution_options(populate_existing=True)
            ).all()
        )
        if not candidates:
            return []
        quotes = market_data.get_quotes(sorted({a.ticker for a in candidates}))
        now = datetime.now(timezone.utc)
        costs = (
            average_costs(db) if any(a.rule in COST_RULES for a in candidates) else {}
        )
        fired: list[Alert] = []
        for alert in candidates:
            quote = quotes.get(alert.ticker, {})
            if alert.triggered_at is not None and not (
                alert.rule in DAY_RULES and eligible_again(alert, quote, now)
            ):
                continue
            state = judged_state(alert, alert.ticker, quote)
            if state is None:
                continue
            price, day_pct = state
            if not matches(alert.rule, alert.threshold, price, day_pct, costs.get(alert.ticker)):
                continue
            # A fresh trigger, whether the first or a repeat's next one: the
            # seen mark and the push state belong to the trigger, so a repeat
            # is shown as unseen and pushed (and retried) like a new alert.
            alert.triggered_at = now
            alert.triggered_price = price
            alert.triggered_session = session_asof(quote)
            alert.seen_at = None
            alert.pushed_at = None
            alert.push_attempts = 0
            fired.append(alert)
        if fired:
            db.commit()
    if fired:
        log.info("alerts triggered: %s", ", ".join(a.ticker for a in fired))
        notify.push_alerts(db, fired)
    return fired


# --- "Notify me at target" bell: an alert linked to a watchlist item. ------
# The link (Alert.watchlist_item_id) is app-managed; these helpers own its
# lifecycle and never commit — the calling router commits the transaction.


def target_rule(target: float, price: float) -> AlertRule:
    """Direction for a target alert: at/below the current price -> PRICE_BELOW
    (waiting for a dip), above it -> PRICE_ABOVE (waiting for a breakout)."""
    return AlertRule.PRICE_BELOW if target <= price else AlertRule.PRICE_ABOVE


def linked_alert(db: Session, item_id: int) -> Alert | None:
    """The alert acting as the armed bell for a watchlist item, if any."""
    return db.scalar(select(Alert).where(Alert.watchlist_item_id == item_id))


def _live_price(ticker: str) -> float | None:
    _, price, _ = quote_state(ticker, market_data.get_quotes([ticker]).get(ticker, {}))
    return price


def _reset_trigger(alert: Alert) -> None:
    alert.triggered_at = None
    alert.triggered_price = None
    alert.triggered_session = None
    alert.seen_at = None
    # The push state belongs to the trigger: the next firing is pushed (and
    # retried) like a new one. routers/alerts.rearm clears the same fields.
    alert.pushed_at = None
    alert.push_attempts = 0


def arm_target(db: Session, item: WatchlistItem) -> Alert | None:
    """Create or re-arm the bell alert at the item's current target_price.
    Direction comes from a live quote; returns None when no usable price
    exists (never guess a side). Re-arming clears any trigger state — a new
    level is a new intent. The caller ensures target_price is set."""
    price = _live_price(item.ticker)
    if not price:
        return None
    alert = linked_alert(db, item.id) or Alert(
        ticker=item.ticker, watchlist_item_id=item.id
    )
    alert.rule = target_rule(item.target_price, price)
    alert.threshold = item.target_price
    _reset_trigger(alert)
    db.add(alert)
    return alert


def sync_target(db: Session, item: WatchlistItem) -> None:
    """Keep the bell in line after a target edit: cleared target -> the bell
    goes away; new target -> threshold follows, direction re-derived from a
    live quote (kept unchanged when there is none), trigger state cleared.
    No-op when the item has no bell — no quote is fetched then."""
    alert = linked_alert(db, item.id)
    if alert is None:
        return
    if item.target_price is None:
        db.delete(alert)
        return
    price = _live_price(item.ticker)
    if price:
        alert.rule = target_rule(item.target_price, price)
    alert.threshold = item.target_price
    _reset_trigger(alert)


def zone_alerts(db: Session, items: list[WatchlistItem]) -> dict[int, Alert]:
    """The buy-zone bells: item id -> the investor's own "price below" alert
    at the top of that item's zone. An ordinary alert, listed and deleted with
    the others; the zone's top is the link."""
    zones = {i.ticker: i for i in items if i.zone_high is not None}
    if not zones:
        return {}
    found = db.scalars(
        select(Alert)
        .where(
            Alert.ticker.in_(zones),
            Alert.rule == AlertRule.PRICE_BELOW,
            Alert.watchlist_item_id.is_(None),
            Alert.advice_call_id.is_(None),
        )
        .order_by(Alert.id)
    )
    return {zones[a.ticker].id: a for a in found if a.threshold == zones[a.ticker].zone_high}


def sync_zone(db: Session, bell: Alert | None, zone_high: float | None) -> None:
    """The zone was edited: its bell follows to the new top, armed again, and
    goes with a cleared zone. No-op without a bell."""
    if bell is None or bell.threshold == zone_high:
        return
    if zone_high is None:
        db.delete(bell)
        return
    bell.threshold = zone_high
    _reset_trigger(bell)


def disarm_target(db: Session, item_id: int) -> None:
    """Delete the bell alert if present (bell off / item removed). Idempotent."""
    alert = linked_alert(db, item_id)
    if alert is not None:
        db.delete(alert)


# --- Anchor-level alerts: one armed price alert per open, level-anchored -----
# advisor call (WP2 of the 2026-09-06 review, M4). The link
# (Alert.advice_call_id) is app-managed like the bell's: advice.sync_level_alerts
# feeds the scorecard rows in, and this module owns the row lifecycle.


def level_threshold(ticker: str, level: float) -> float | None:
    """A call's anchor in the alert's unit. Levels are stored in Yahoo's
    native history units (pence for London names quoted in pence) while
    thresholds compare in the quote currency the user sees (GBP) — the same
    normalization the evaluator applies to the live price. None when a
    London name's unit is unknown (no info, nothing stored): no level is
    converted on a guess."""
    from app.services import fx  # late import: fx -> market_data, mirrors quotes

    _, value = fx.normalize(fx.ticker_currency(ticker), level)
    return None if value is None else float(value)


def call_rule(action: str) -> AlertRule:
    """A buy anchors to support, so the alert waits for the dip; a trim or
    exit anchors to resistance, so it waits for the rally. Decided from the
    side, not a live quote: the sup/res convention fixes the direction
    without a fetch, and a level the price has already crossed fires on the
    next evaluation — which is exactly "the anchor is offered now"."""
    return AlertRule.PRICE_BELOW if action == "buy" else AlertRule.PRICE_ABOVE


def _call_notes(row) -> str:
    size = f" {row.size_hint}" if row.size_hint else ""
    return f"Advisor {row.action} call{size} · act by {row.act_by.isoformat()}"


def sync_call_levels(db: Session, rows) -> dict[str, int]:
    """Reconcile the alert book with the scorecard's open record (``rows`` =
    advice.scorecard's scored rows): every open, level-anchored call still
    inside its follow window gets one armed alert on its anchor — created
    here, retuned and re-armed when a fold adopts a new level, its notes
    refreshed as the act-by date moves — and a call that closed, lapsed,
    lost its anchor or ran out its window loses its still-ARMED alert. A
    fired one stays: it records that the market offered the level, which
    the user may still want to see. Commits."""
    today = date.today()
    wanted = {
        r.id: r
        for r in rows
        if r.status == "open"
        and r.level is not None
        and r.act_by is not None
        and r.act_by >= today
    }
    linked = {
        a.advice_call_id: a
        for a in db.scalars(select(Alert).where(Alert.advice_call_id.is_not(None)))
    }
    created = retuned = removed = 0
    for call_id, r in wanted.items():
        rule = call_rule(r.action)
        threshold = level_threshold(r.ticker, r.level)
        if threshold is None:
            continue  # unit unknown this pass: no alert made, an existing one kept as is
        alert = linked.get(call_id)
        if alert is None:
            db.add(
                Alert(
                    ticker=r.ticker,
                    rule=rule,
                    threshold=threshold,
                    notes=_call_notes(r),
                    advice_call_id=call_id,
                )
            )
            created += 1
            continue
        if alert.rule != rule or abs(alert.threshold - threshold) > 1e-9:
            alert.rule = rule
            alert.threshold = threshold
            _reset_trigger(alert)  # a new level is a new intent
            retuned += 1
        alert.notes = _call_notes(r)
    for call_id, alert in linked.items():
        if call_id not in wanted and alert.triggered_at is None:
            db.delete(alert)
            removed += 1
    db.commit()
    if created or retuned or removed:
        log.info(
            "anchor-level alerts: %d created, %d retuned, %d removed",
            created,
            retuned,
            removed,
        )
    return {"created": created, "retuned": retuned, "removed": removed}


def disarm_call(db: Session, call_id: int) -> None:
    """Delete whatever alert watches a call's anchor — the call is leaving
    the record (API delete, report delete). Never commits; the caller's
    transaction does."""
    for alert in db.scalars(select(Alert).where(Alert.advice_call_id == call_id)):
        db.delete(alert)
