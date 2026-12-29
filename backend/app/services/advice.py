"""Advice scorecard: hold the adviser accountable for what it commits to.

Redesigned 2026-07-29 after the v1 park: v1 extracted every ticker mention
from whole reports and scored each mention separately, so the record drowned
in watch/hold noise and week-over-week repeats. The unit now is the
STANDING CALL — one row per opinion the adviser currently holds:

- extraction reads ONLY the report's '## Bottom line' (the section the
  prompts contractually require to state ticker + action + sizing), and
  keeps only commitments: buy, trim, exit. Watch belongs to the watchlist
  and hold is prose — neither is scored. Since the one-sizing-voice split
  (audit #1) the review lens writes verdicts, not orders, and is skipped
  entirely (NON_COMMITTING_KINDS), and so is the journal, a letter written
  beside the moves report — every call comes from the moves desk;
- a re-affirmation (same ticker, same side, while the call is open) folds
  into the existing row — times_affirmed climbs, last_affirmed_at moves,
  the action updates to the latest wording (a trim that becomes an exit
  stays one escalating opinion) while size/rationale/horizon/name are
  adopt-if-present: a pass that omits one keeps the standing value;
- an opposite-side call RESOLVES the open one (reversed_at = the adviser
  withdrew it) and opens its own row;
- an explicit bottom-line HOLD on the ticker RESOLVES the open call too
  (superseded_at = the adviser stood it down in words) without opening
  anything — the only walk-away path a sell-side call has, since those
  never lapse by silence (2026-08-06);
- a call that WAITS ("buy ~$100 after the 2026-12-10 print, only if …") is
  no order yet: until that day it has no ticket, its 14 days start after it,
  and not acting costs nothing (2026-12-29). Read from the line's own
  wording on every read, never stored;
- a call also resolves by being followed (trade log) or by expiring at
  RET_WINDOW_DAYS — both computed on read, never stored. Stored columns
  remain extraction-time facts only;
- the investor can DECLINE a call with a reason (declined_at /
  declined_reason, WP5 of the 2026-09-06 review): decided, not forgotten.
  A declined call leaves the Today table, is scored in its own bucket to
  the window's end, and is closed for re-pitching — a same-side line on
  the name stores nothing until the tracker sees NEW EVIDENCE since the
  decline (an EVIDENCE_MOVE_PCT stored-close move, a sentiment flip, an
  earnings date passed, the anchor level offered), and then opens a fresh
  row for a fresh decision. A trade on the call's side still outranks it.

Scoring keeps v1's bones: followed = trade-log match in a 14-day window;
returns are ratios within the ticker's own close series (GBp pence cancels);
hit is direction-aware (a fall after a sell-side call is the move avoided);
a reversed call is judged only up to the day it was withdrawn. The headline
rollup is followed-vs-ignored: what acting on the advice was worth against
what the ignored advice would have been worth, both direction-aligned.

The extraction rides the News model like the other mechanical pipelines and
must never fail report generation — a report without extracted calls is
picked up later by the backfill. A report whose bottom line is missing or
commits to nothing is stamped at zero calls without any LLM spend.
"""
import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AdviceCall,
    AdvisorReport,
    Candidate,
    OpenOrder,
    PriceBar,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.schemas import (
    AdviceCallOut,
    CallDiff,
    CallDiffItem,
    RecapItem,
    RecapResponse,
    ScorecardKindSummary,
    ScorecardOverall,
)
from app.services import alerts as alert_engine
from app.services import fx, llm_providers, market_data, news, technicals
from app.database import own_writes, write_generation
from app.services.clock import local_date_of_utc
from app.services.quotes import display_currency, quote_state

log = logging.getLogger(__name__)

ACTIONS = ("buy", "trim", "exit")     # commitments only — no watch, no hold
BUY_SIDE = ("buy",)                   # a hit = the price rose afterwards
SELL_SIDE = ("trim", "exit")          # a hit = the price fell afterwards
# A bottom-line hold is extracted as a RETIREMENT SIGNAL only: it never
# stores or affirms a row, but on a ticker with a standing call it stamps
# superseded_at — the adviser walked away in words, not just silence.
RETIRE_ACTIONS = ("hold",)
# A bottom-line WATCH on a name with a standing BUY proposal stands that
# proposal down too (2026-09-06 review, E12): "NVDA — watch; the buy is
# off for now" is the lens withdrawing an entry in words. On a held name a
# watch retires nothing — a reduction needs a hold or an opposite-side call.
WATCH_ACTION = "watch"
_KNOWN_ACTIONS = ACTIONS + RETIRE_ACTIONS + (WATCH_ACTION,)
# One sizing voice (audit #1, 2026-07-31): the review lens is the risk desk —
# its bottom line renders agree/dispute/watch verdicts on the standing
# record, never sized orders, so it is not extracted at all. Guarded here
# (not just by its prompt) because a 'dispute: trim deeper' verdict would
# false-extract as exactly the re-sizing the split removes. Legacy
# review-kind rows keep their attribution; moves affirms them from now on.
# The journal is a letter about the quarter, not an order desk either
# (2026-12-29): it is written at the same time as the moves report and cannot
# see it, so its "hold" lines stood down calls that report had just restated.
NON_COMMITTING_KINDS = frozenset({"review", "journal"})
FOLLOW_WINDOW_DAYS = 14
# Silence lapse (audit #3, re-based 2026-09-06 review E3): an un-entered buy
# proposal its own lens has stopped restating lapses once the silence has
# lasted this many TRADING days — measured from the last affirmation to the
# newest silent same-kind report. It used to be two silent REPORTS, which on
# a two-to-six-reports-a-day cadence meant hours; it is judged to the first
# silent report's date, as before. Affirmations reset the clock.
LAPSE_SILENT_TRADING_DAYS = 3
MAX_CALLS_PER_REPORT = 8
EXTRACT_MAX_TOKENS = 4_000
# The model's second chance when its first answer is prose or cut off: the
# reasoning some hosted models write INTO the content field (glm-5.3 ignores
# both the schema and think=False) ran ~15k characters before any JSON.
EXTRACT_RETRY_MAX_TOKENS = 16_000
# Closes are fetched from a few days before the earliest call so the
# call-day base close exists even when the call landed on a weekend.
CLOSES_LOOKBACK_DAYS = 7
RET_WINDOW_DAYS = 90
# An event call ("trim before the Aug 11 print") is judged through the
# event plus this buffer — the days the reaction needs to print — and its
# horizon can only SHORTEN the 90-day window, never extend it.
HORIZON_BUFFER_DAYS = 3
HORIZON_MAX_DAYS = 365  # a stated date further out than this is junk
# A stated anchor level is stored only with provenance: it must sit within
# this of one of the ticker's own computed S/R zones (the digest's source).
LEVEL_MATCH_TOL = 0.005
# Degraded fallback when the S/R recompute is unavailable (network): the
# level must at least sit near the call-day price to be believable.
LEVEL_SANITY_BAND = 0.30
# A level the investor states in a dispute or a note on the name is
# provenance too (2026-09-16): the desk could agree to move an entry into
# "the investor's mid-80s zone" and write no number — the rules allow
# only the digest's computed levels, and "mid-80s" is nobody's swing level
# — so the fold kept the stale 96.80 anchor and its deadline. The words
# parse to ranges, one per number or phrase: a number ("85", "$85.50",
# within INVESTOR_LEVEL_TOL), a range ("83-87", "83 to 87", "between 83 and
# 87") or a decade phrase ("mid 80s" = 83–87, "low 80s" = 80–83.5, "high
# 80s" = 86.5–90, "80s" = 80–90); percentages, ISO dates, "10-Q", "Q3" and
# "#123" are skipped.
INVESTOR_LEVEL_TOL = LEVEL_MATCH_TOL
# Not every number in a note is a price ("wait 2 weeks", "3 reports in"): one
# counts as a level only within this factor of the name's own price, so from
# half of it to twice it. Without a price nothing vouches for the number.
INVESTOR_LEVEL_SPAN = 2.0
_INV_DECADE = re.compile(r"\b(?:(low|lower|mid|middle|high|upper)[- ]?)?(\d{2,3})s\b", re.I)
_INV_BETWEEN = re.compile(
    r"\bbetween\s+\$?(\d[\d,]*(?:\.\d+)?)\s+and\s+\$?(\d[\d,]*(?:\.\d+)?)(?![\d.%])", re.I
)
_INV_RANGE = re.compile(
    r"(?<![\d.#-])\$?(\d[\d,]*(?:\.\d+)?)\s*(?:-|–|—|to)\s*\$?(\d[\d,]*(?:\.\d+)?)(?![\d.%-])", re.I
)
_INV_NUMBER = re.compile(r"(?<![A-Za-z\d.#-])\$?(\d[\d,]*(?:\.\d+)?)(?![\d.%-])")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def investor_levels(text: str) -> list[tuple[float, float]]:
    """The price ranges an investor's words name, as (low, high) pairs — see
    INVESTOR_LEVEL_TOL. Decade phrases first, then ranges, then lone
    numbers, each match blanked so its digits are not read twice."""
    if not text:
        return []
    t = _ISO_DATE.sub(" ", text)
    out: list[tuple[float, float]] = []

    def blank(m: "re.Match[str]") -> str:
        return " " * (m.end() - m.start())

    for m in _INV_DECADE.finditer(t):
        base = float(m.group(2))
        word = (m.group(1) or "").lower()
        if word in ("low", "lower"):
            out.append((base, base + 3.5))
        elif word in ("mid", "middle"):
            out.append((base + 3.0, base + 7.0))
        elif word in ("high", "upper"):
            out.append((base + 6.5, base + 10.0))
        else:
            out.append((base, base + 10.0))
    t = _INV_DECADE.sub(blank, t)
    for pat in (_INV_BETWEEN, _INV_RANGE):
        for m in pat.finditer(t):
            try:
                a, b = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
            except ValueError:
                continue
            lo, hi = min(a, b), max(a, b)
            if lo > 0:
                out.append((lo, hi))
        t = pat.sub(blank, t)
    for m in _INV_NUMBER.finditer(t):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if v > 0:
            out.append((v * (1 - INVESTOR_LEVEL_TOL), v * (1 + INVESTOR_LEVEL_TOL)))
    return out


def plausible_levels(text: str, price: float | None) -> list[tuple[float, float]]:
    """investor_levels near enough to ``price`` (the name's, in the currency
    the app shows) to be levels: see INVESTOR_LEVEL_SPAN."""
    if not price or price <= 0:
        return []
    return [
        (lo, hi)
        for lo, hi in investor_levels(text)
        if hi >= price / INVESTOR_LEVEL_SPAN and lo <= price * INVESTOR_LEVEL_SPAN
    ]


def levels_text(ranges: list[tuple[float, float]]) -> str:
    """"83.00–87.00 or 94.53–95.47": each stated level its own range, never
    one stretched over the prices between them."""
    return " or ".join(f"{lo:,.2f}–{hi:,.2f}" for lo, hi in ranges)


def in_main_unit(ticker: str, value: float | None) -> float | None:
    """A stored price or level in the currency the app shows. price_at_call and
    level are kept in Yahoo's quote unit, like the closes they are compared
    with: pence for most London names, which the page then labelled GBP
    (2026-12-22 review). None when a London name's unit is unknown. No
    network: the currency Yahoo last reported, or the exchange's."""
    shown = fx.normalize(fx.ticker_currency(ticker, {}), value)[1]
    return shown if shown is None or shown == value else round(shown, 6)


def shown_level(call: "AdviceCall") -> float | None:
    """The call's anchor in the currency the app shows; as stored when the
    unit is unknown (the number the report wrote says more than none)."""
    level = in_main_unit(call.ticker, call.level)
    return call.level if level is None else level


def _in_quote_unit(ticker: str, stated: float, ref_price: float | None) -> float:
    """A level as a report states it, in the unit it is stored in. The digest
    shows a pence name in pounds, an older report may repeat pence: the
    reading nearer the name's price (``ref_price``, in the quote unit) wins."""
    unit = in_main_unit(ticker, 1.0)
    if not unit or unit == 1:
        return stated
    quoted = round(stated / unit, 6)
    if ref_price and abs(math.log(stated / ref_price)) < abs(math.log(quoted / ref_price)):
        return stated
    return quoted


def known_price(db: Session, ticker: str) -> float | None:
    """The name's price as the app shows it: the newest stored close, else the
    cached quote."""
    close = db.scalars(
        select(PriceBar.close)
        .where(PriceBar.ticker == ticker)
        .order_by(PriceBar.date.desc())
        .limit(1)
    ).first()
    if close is not None:
        return in_main_unit(ticker, close)
    try:
        return quote_state(ticker, market_data.get_quotes([ticker]).get(ticker) or {}, {})[1]
    except Exception:  # an outage costs the hint, not the digest
        return None


def _investor_ranges(
    db: Session, ticker: str, standing: "AdviceCall | None", price: float | None
) -> list[tuple[float, float]]:
    """The levels the investor stated on this name, in the currency the app
    shows: the standing call's dispute (answered or not — the words stay on
    the row until a re-dispute) and the open notes on the ticker. ``price``
    is the name's, in the same currency (plausible_levels)."""
    from app.models import InvestorNote

    texts = [standing.dispute] if standing is not None and standing.dispute else []
    texts += list(
        db.scalars(
            select(InvestorNote.text).where(
                func.upper(InvestorNote.ticker) == ticker.upper(),
                InvestorNote.archived_at.is_(None),
            )
        )
    )
    return [r for t in texts for r in plausible_levels(t, price)]

# The worked example inside this prompt keeps its dates decades in the past
# ON PURPOSE: a model that echoes the example instead of extracting would
# otherwise store a plausible-looking deadline indistinguishable from a
# stated one — a past date fails the horizon window check and stores nothing.
EXTRACT_SYSTEM = (
    "You extract the committed calls from the '## Bottom line' of a "
    "portfolio advisor report. Return only commitments to act now: "
    '"buy" (initiate or add), "trim" (reduce but keep), "exit" (sell '
    "fully). trim and exit apply only to positions the investor holds — "
    "advice to pass on, avoid, or drop a merely-watched name is not a "
    "call; omit it. A sale that funds a buy is itself a trim or exit call. "
    'An explicit hold/keep line on a named ticker is action "hold" and an '
    'explicit watch line on a named ticker is action "watch" — neither is a '
    "commitment, but return them: a hold may stand an earlier call down and "
    "a watch may stand an earlier buy proposal down. Ignore promote/dismiss "
    "lines on discovery candidates, and anything merely mentioned, "
    'conditional ("if", "could", "consider") or given as a level to watch — '
    "those are not commitments. Tickers exactly as the text writes them "
    "(Yahoo notation) but BARE: a line written \"KDP (Keurig Dr Pepper)\" is "
    'ticker "KDP". name is the company name when the line itself states '
    "one (usually that parenthetical), else empty — never invent one. "
    "size is the text's own sizing words when given "
    '("~1/3", "half", "2-3%"), else empty. rationale is one short clause '
    "with the stated reason. horizon is the calendar date the text "
    "explicitly ties the call to — an earnings date, a print, a stated "
    'deadline ("before the March 9 print" in a report dated 1999-02-20 → '
    '"1999-03-09", resolving the year from the report date you are given) '
    "— formatted YYYY-MM-DD, and "
    "empty when no resolvable date is stated: never infer one from vague "
    'words like "earnings season" or "soon", and a date the call waits for '
    '("after the March 9 print") is not a deadline. level is the single price the '
    'line itself anchors the action to ("toward sup 12.34", "into res '
    '56.78", "at 9.87" → "12.34", "56.78", "9.87" — the bare number, no '
    "currency sign), and empty when the line anchors to none: never infer "
    "one, and never carry a number from any other line. Respond with a "
    "single raw JSON object, no code fences and no other text: "
    '{"calls": [{"ticker": "...", "name": "...", "action": "...", "size": '
    '"...", "rationale": "...", "horizon": "...", "level": "..."}]}. An '
    "empty list is correct when nothing is committed."
)

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "name": {"type": "string"},
                    "action": {"type": "string", "enum": list(_KNOWN_ACTIONS)},
                    "size": {"type": "string"},
                    "rationale": {"type": "string"},
                    "horizon": {"type": "string"},
                    "level": {"type": "string"},
                },
                "required": [
                    "ticker", "name", "action", "size", "rationale", "horizon", "level",
                ],
            },
        }
    },
    "required": ["calls"],
}

_TICKER_RE = r"^[A-Z0-9][A-Z0-9.\-]{0,19}$"
# "KDP (Keurig Dr Pepper)" in the ticker field — the prompt asks for bare
# symbols, but a model that copies the line verbatim must not lose the call.
_ADORNED_TICKER_RE = r"^([A-Za-z0-9][A-Za-z0-9.\-]{0,19})\s*\(([^()]+)\)$"


def _naive_dt(dt: datetime | None) -> datetime | None:
    """Naive UTC for comparisons: SQLite hands back naive stamps while a
    row written in this very session may still carry tzinfo."""
    if dt is not None and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _side(action: str) -> str:
    return "buy" if action in BUY_SIDE else "sell"


def _clean_name(raw: str) -> str:
    """Display-safe company name: whitespace (newlines included) collapsed,
    length capped — model text and provider info fields are both unvetted."""
    return " ".join(raw.split())[:80].strip()


def _dedupe_calls(items: list[dict]) -> list[dict]:
    """One ticker keeps at most one call per SIDE (the bottom line ranks
    most-compelling first, so the first wording wins a within-report
    duplicate); holds and watches dedup on their own key — they have no
    side."""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for c in items:
        action = c["action"]
        key = (c["ticker"], action if action in (RETIRE_ACTIONS + (WATCH_ACTION,)) else _side(action))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def _parse_calls(text: str) -> list[dict]:
    """Validated extractor output: [{ticker, action, size, rationale}, ...].
    Defensive like every model-answer parser here — unknown actions and junk
    symbols are dropped, the list is capped at MAX_CALLS_PER_REPORT (a cap on
    what a model invents: lines parsed as written have none, one stray sentence
    cut nine calls to eight), and one ticker keeps at most
    one call per SIDE (the bottom line ranks most-compelling first, so the
    first wording wins a within-report duplicate)."""
    data = llm_providers.parse_json_object(text)
    items = data.get("calls") if data else None
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for c in items:
        if not isinstance(c, dict):
            continue
        raw_ticker = str(c.get("ticker") or "").strip()
        name = _clean_name(str(c.get("name") or ""))
        adorned = re.match(_ADORNED_TICKER_RE, raw_ticker)
        if adorned:
            # Which side is the symbol? Decided case-sensitively, as
            # written: the verbatim slips "KDP (Keurig Dr Pepper)" and the
            # reversed "Adidas (ADS.DE)" must both land on the real
            # ticker, while a prose parenthetical behind a mixed-case word
            # ("Adidas (German defense)") must stay junk rather than
            # uppercase into a fake symbol and a corrupted standing call.
            outer, inner = adorned.group(1), adorned.group(2).strip()
            if re.match(_TICKER_RE, outer):
                raw_ticker = outer
                if not name:
                    name = _clean_name(inner)
            elif re.match(_TICKER_RE, inner):
                raw_ticker = inner
                if not name:
                    name = _clean_name(outer)
            # else: raw_ticker keeps the full adorned string and is dropped
            # by the symbol check below.
        ticker = raw_ticker.upper()
        action = str(c.get("action") or "").strip().lower()
        if not re.match(_TICKER_RE, ticker) or action not in _KNOWN_ACTIONS:
            continue
        size = str(c.get("size") or "").strip()
        if action == "exit":
            action, sized = _sale_action(size, size)
            size = size if sized else ""
        raw_horizon = str(c.get("horizon") or "").strip()
        try:
            horizon = date.fromisoformat(raw_horizon) if raw_horizon else None
        except ValueError:
            horizon = None  # junk dates are dropped, the 90d backstop applies
        # The anchor level arrives as text ("78.40", "€78.40") — strip
        # everything but the number; junk or non-positive values drop to
        # None (the call survives without an anchor, like a junk horizon).
        raw_level = re.sub(r"[^\d.]", "", str(c.get("level") or ""))
        try:
            level = float(raw_level) if raw_level else None
        except ValueError:
            level = None
        if level is not None and level <= 0:
            level = None
        out.append(
            {
                "ticker": ticker,
                "name": name,
                "action": action,
                "size": size,
                "rationale": str(c.get("rationale") or "").strip(),
                "horizon": horizon,
                "level": level,
            }
        )
    return _dedupe_calls(out)[:MAX_CALLS_PER_REPORT]


# ---------- deterministic bottom-line parser (2026-09-06 review, E1) ----------
#
# The report contract makes '## Bottom line' machine-shaped: one call per
# line — "- TICKER (Company) — action size …; window to YYYY-MM-DD" — with
# anchor levels copied verbatim as "sup 78.40" / "res 96.80". Every stored
# Moves bottom line to date parses this way (303 of 304 lines), so the
# mechanical transcription needs no model at all: no quota, no truncation,
# no reasoning trace in the answer. The model is kept for what does not fit
# the shape — a prose bottom line (the journal's) goes to it whole, and the
# odd free-form line beside parsed ones goes on its own — and its answer is
# now judged before it is trusted (see _extract_with_model).

_ACTION_WORDS = {
    "buy": "buy", "add": "buy", "accumulate": "buy",
    "trim": "trim", "reduce": "trim",
    "exit": "exit", "sell": "exit",
    "hold": "hold", "keep": "hold",
    "watch": "watch", "promote": "promote", "pass": "pass",
}
# Bold or code marks may close anywhere around the name ("**AAA (Alpha)** —
# buy"), the name may hold a parenthesis of its own, and a comma may stand for
# the dash after it.
_CALL_LINE = re.compile(
    r"^\s*(?:[-*•]\s*|\d+[.)]\s*)?[*_`]*\s*"
    r"(?P<sym>[A-Za-z0-9][A-Za-z0-9.\-]{0,19})[*_`]*"
    r"\s*(?:\((?P<paren>(?:[^()]|\([^()]*\)){1,80})\)[*_`]*)?"
    r"\s*(?:—|–|-|:|→|(?<=[)*_`]),)\s*[*_`]*\s*"
    r"(?P<action>buy|add|accumulate|trim|reduce|exit|sell|hold|keep|watch|promote|pass)\b(?!-side\b)[*_`]*"
    r"(?P<rest>.*)$",
    re.I,
)
_MARKUP = re.compile(r"\*\*|__|`")
# "8.2% → 6%" is "8.2% to 6%".
_PCT_ARROW = re.compile(r"(%)\s*(?:→|->)\s*(?=~?\s?\d)")
# Upper-case tokens that open a prose line and look like symbols but aren't.
_NOT_TICKERS = {
    "NO", "NONE", "NOTE", "NA", "N/A", "ALL", "TODAY", "THE", "AND", "OR",
    "US", "EU", "UK", "AI", "ETF", "CIO", "IPO", "FX", "FY", "Q1", "Q2", "Q3",
    "Q4", "EPS", "PE", "YTD", "ATH", "SMA", "RSI", "ATR", "CPI", "FOMC", "ECB",
    "FED", "GDP", "TWR", "XIRR", "OK", "ATM", "LLM", "API", "YOY", "QOQ", "DCA",
    "TTM", "USD", "EUR", "GBP", "CHF", "JPY", "MARKET",
}
# "sell" and "exit" close the position unless the line itself states a partial
# size: see _sale_action.
_PARTIAL_SELL = re.compile(
    r"\b(?:half|a third|two[- ]thirds|a quarter|1/3|1/2|2/3|1/4|3/4|part|partial|partially|"
    r"partly|some|(?!100(?:\.0+)?\s?%)\d+(?:\.\d+)?\s?%\s+of(?!\s+(?:the\s+)?(?:book|portfolio)))\b",
    re.I,
)
# "exit to raise cash to 10%", "trim, bringing the theme to 20%": the target of
# something else than the position. Read as its size, the ticket sold too little.
_OTHER_TARGET = re.compile(r"\b(?:cash|themes?|sectors?|exposure|sleeve|group)\b", re.I)
# "sell ~30%": a part of the position. Only straight after the action word: a
# later percentage is a reason ("exit into res 96.80 (+2.1%)"), and "exit the
# ~8.5% position" states its weight.
_BARE_PCT = re.compile(
    r"\s*(?:about\s+|roughly\s+)?~?\s?(?!(?:100|0)(?:\.0+)?\s?%)\d+(?:\.\d+)?\s?%"
    r"(?!\s+(?:position|weight|holding|stake|of\s+(?:the\s+)?(?:book|portfolio)))",
    re.I,
)
# Words for all of it: before a partial size they outrank it ("sell all 4
# shares", "exit the remaining half"), after it they say something else
# ("sell half, fully valued").
_FULL_SELL = re.compile(
    r"\b(?:full|fully|entire|entirely|whole|completely|everything|remaining|"
    r"all(?![\s-]+(?:but|time)\b))\b",
    re.I,
)
# A staged exit is still an exit ("half now, the rest after the print").
_THE_REST = re.compile(r"\bthe\s+(?:rest|remainder)\b", re.I)
# The money an exit frees, or the position's worth in brackets, is not its size
# ("exit at market, freeing ~$310", "exit (~$118) at market").
_FREED_BEFORE = re.compile(
    r"(?:\b(?:free(?:s|ing)?|rais(?:es|ing)|releas(?:es|ing)|proceeds(?:\s+of)?|"
    r"position\s+worth|fund(?:s|ing)|redeploy(?:s|ing)?|rotat(?:es|ing))\s+"
    r"(?:about\s+|roughly\s+)?|\(\s*)$",
    re.I,
)
_FREED_AFTER = re.compile(r"\s*(?:of\s+|in\s+)?(?:proceeds|freed|raised)\b", re.I)
# A size's currency: the three the lenses write with a symbol, and the ISO
# codes a tracked name can be quoted in, written before the number
# ("~CHF 100") — the parsers here, in shadow_book and in CallActions.tsx
# read the same set.
AMOUNT_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP"}
AMOUNT_CODES = (
    "USD", "EUR", "GBP", "CHF", "JPY", "KRW", "SEK", "NOK", "DKK", "CAD", "AUD", "HKD",
)
_CODES = "|".join(AMOUNT_CODES)
_NUM = r"\d(?:[\d,]*\d)?(?:\.\d+)?"
_AMOUNT_SIZE = (
    r"~?\s?(?:[$€£]|\b(?:" + _CODES + r")\s?)\s?" + _NUM
    + r"(?:\s?k\b)?(?:\s+(?:staged|total|now|initial|starter|more)\b)?"
)
# The sizing conventions the contract asks for, earliest match in the
# action clause wins: "trim to 6%", "buy ~$100 staged", "buy ~CHF 100",
# "exit full position", "half now", a bare "~8.5%".
_SIZE_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"\bto\s+~?\s?\d+(?:\.\d+)?\s?%(?:\s+(?:weight|of (?:the )?(?:portfolio|book)))?",
        _AMOUNT_SIZE,
        r"\b(?:full|entire|whole)\s+position\b|\b(?:fully|entirely|completely)\b|\ball of it\b",
        r"~?\s?" + _NUM + r"(?:\s?k)?\s?(?:shares?|sh)\b",
        r"\b(?:half|a third|two[- ]thirds|one[- ]third|a quarter|three[- ]quarters|"
        r"1/3|1/2|2/3|1/4|3/4)\b(?:\s+(?:now|of (?:the )?position))?",
        r"~?\s?\d+(?:\.\d+)?\s?%(?:\s+of (?:the )?position)?",
    )
]
# Where the action clause ends and the reasons begin.
_CLAUSE_END = re.compile(r"[;—–]|\s-\s")
_ISO_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
# A date the line ties the call to as a deadline outranks any other date on
# it ("before earnings 2026-10-28; window to 2026-09-17" -> 09-17).
_DEADLINE_DATE = re.compile(
    r"(?:window\s+(?:to|through|until|ends?)|by|before|until|through|into|"
    r"deadline|last session|act by|decide by|no later than)\s+(?:the\s+)?"
    r"(20\d\d-\d\d-\d\d)",
    re.I,
)
# A month-name date counts only in a deadline context ("before the Aug 11
# print", "by Sept 12"): a bare "the Aug 20 buy" is a reference to the past,
# and resolving it forward minted a year-out horizon in the rebuild.
_MONTH_DATE = re.compile(
    r"(?:by|before|until|through|into|ahead of|window\s+(?:to|through|until|ends?)|"
    r"deadline|last session|act by|decide by|no later than)\s+(?:the\s+)?"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d\d))?\b",
    re.I,
)
# A date the call waits FOR is not its deadline ("buy ~$100 after the
# 2026-12-10 print"): stored as one, doing as told on the day after read as not
# following (2026-12-22 review). A deadline word or a comma in between ends the
# reach ("after the pullback, by 2026-12-18").
_WAIT_DATE = re.compile(
    r"\b(?:(?<!not )(?:after|post|following)|once|not\s+(?:before|until)|no\s+(?:earlier|sooner)\s+than)\b"
    r"(?:(?!\b(?:by|before|until|through|into|ahead|window|deadline|within)\b)[^;,—–]){0,60}?"
    r"(?:20\d\d-\d\d-\d\d|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b)",
    re.I,
)
# The leg of a staged line that is for now: such a line is an order today,
# whatever its other half waits for.
_STAGED = re.compile(
    r"\b(?:half|third|staged?|tranche|now|today|rest|remainder|the other)\b", re.I
)
# "not before 2026-12-10" allows the day itself; "not before the 2026-12-10
# print" and every "after" do not.
_FROM_THE_DAY = re.compile(r"^(?:not|no)\b", re.I)
_EVENT_WORD = re.compile(r"\s*(?:earnings|print|report|results?|release|guidance|call)\b", re.I)
# A date the line does not wait for: the plan is looked at again after it, or
# the date is one of two ways in ("in the zone or after the print").
_NOT_A_WAIT = re.compile(r"\b(?:or|(?:re-?assess|re-?check|review|revisit|reconsider|decid|judg|updat)\w*)\s*$", re.I)
# The line holds only on a condition the investor has to check. A bare "if"
# counts only where the terms start with it: further on it is a side remark
# ("toward sup 39.50 if offered", "void if the 12.00 level breaks").
_CONDITION = re.compile(
    r"\bonly\s+(?:if|when|once)\b|\bprovided\b|\bas\s+long\s+as\b|\bunless\b|^\W*if\b", re.I
)
# The reason closes the line: "… , from cash — because orders grew 12%".
_REASON = re.compile(r"\s*[—–-]+\s*because\s+", re.I)
_MONTHS = {
    m: i
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
    )
}
_LEVEL_CCY = r"(?:[$€£]|(?:" + _CODES + r")\s?)?"
_LEVEL_SR = re.compile(
    r"\b(?:sup|res|support|resistance)\s+~?" + _LEVEL_CCY + r"(\d[\d,]*(?:\.\d+)?)", re.I
)
# "at 85.00" or "at 85" (2026-09-16: an integer too, so the number the rules ask
# for lands whichever way the desk writes it; a percentage or a count is
# excluded by the lookahead, and provenance drops a stray number anyway). A
# comma or a full stop after it ends the clause, not the number ("at 85.00,
# from cash" was read as an order at market until 2026-12-29).
_LEVEL_AT = re.compile(r"\bat\s+~?" + _LEVEL_CCY + r"(\d[\d,]*(?:\.\d{1,2})?)(?![\d%]|[.,]\d)")
# "exit full position at market" states, in words, that the call anchors to
# NO level. A fold must clear a standing anchor on it rather than keep it
# (the adopt-if-present rule left a row showing "⚓ 14.75 · not offered yet"
# beside a report that had moved the order to at-market — 2026-09-06
# review, U2 — and would have armed an alert on a level nobody waits for).
_AT_MARKET = re.compile(r"\bat\s+(?:the\s+)?market\b", re.I)
_UPPER_TOKEN = re.compile(r"\b[A-Z][A-Z0-9]{1,5}(?:[.\-][A-Z0-9]{1,4})?\b")
_ACTION_ANY = re.compile(
    r"\b(buy|add|accumulate|trim|reduce|exit|sell|hold|keep|watch)\b", re.I
)


def _resolve_month_date(m: re.Match, report_day: date) -> date | None:
    month = _MONTHS[m.group(1)[:3].lower()]
    day = int(m.group(2))
    year = int(m.group(3)) if m.group(3) else report_day.year
    try:
        resolved = date(year, month, day)
    except ValueError:
        return None
    if not m.group(3) and resolved < report_day:  # "Jan 9" written in December
        try:
            resolved = date(year + 1, month, day)
        except ValueError:
            return None
    return resolved


def _iso_date(raw: str) -> date | None:
    """None for a date that does not exist ("2026-11-31"): the lens does
    write them, and it then counts as not stated."""
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _line_horizon(text: str, report_day: date) -> date | None:
    """The date the line ties the call to: a stated deadline first, else the
    only other date it names (an earnings day), else a month-name date with
    the year resolved from the report's. A date the call waits for
    (_WAIT_DATE) is none of these. Validation (at or after the report
    day, within a year) happens where the call is stored."""
    text = _WAIT_DATE.sub(" ", text)
    m = _DEADLINE_DATE.search(text)
    deadline = _iso_date(m.group(1)) if m else None
    if deadline is not None:
        return deadline
    for raw in _ISO_DATE.findall(text):
        named = _iso_date(raw)
        if named is not None:
            return named
    mm = _MONTH_DATE.search(text)
    return _resolve_month_date(mm, report_day) if mm else None


def split_reason(text: str) -> tuple[str, str]:
    """A call line's terms and its reason ("— because …"), the reason without
    the word. Only the terms are read for sizes, dates, levels and money: a
    price or a date inside the reason is evidence, not an instruction."""
    parts = _REASON.split(text or "", maxsplit=1)
    terms = parts[0].strip()
    return terms, parts[1].strip().rstrip(".") if len(parts) > 1 else ""


def _nearest_month_date(month: str, day: int, near: date) -> date | None:
    """"Dec 10" as the date closest to ``near``: a line may wait for a print
    ahead, or still name the one that was yesterday."""
    options = []
    for year in (near.year - 1, near.year, near.year + 1):
        try:
            options.append(date(year, _MONTHS[month[:3].lower()], day))
        except ValueError:
            continue
    return min(options, key=lambda d: abs(d - near), default=None)


def wait_of(text: str, said_on: date) -> tuple[date, date] | None:
    """(the date the whole line waits for, the first day a trade fits it), or
    None when it waits for none. A line with a leg for today beside the one
    that waits, or with a deadline before the date, is an order today."""
    terms, _ = split_reason(text)
    m = _WAIT_DATE.search(terms)
    if m is None:
        return None
    before = terms[: m.start()]
    if _STAGED.search(before) or _NOT_A_WAIT.search(before):
        return None
    iso = _ISO_DATE.search(m.group(0))
    if iso is not None:
        day = _iso_date(iso.group(1))
    else:
        named = re.search(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})$", m.group(0))
        day = _nearest_month_date(named.group(1), int(named.group(2)), said_on) if named else None
    if day is None:
        return None
    # Only a stated deadline: another date on the line may be a remark.
    by = _DEADLINE_DATE.search(_WAIT_DATE.sub(" ", terms))
    deadline = _iso_date(by.group(1)) if by else None
    if deadline is not None and deadline <= day:
        return None
    if _FROM_THE_DAY.match(m.group(0)) and not _EVENT_WORD.match(terms, m.end()):
        return day, day
    first = day + timedelta(days=1)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    return day, first


def is_conditional(text: str) -> bool:
    """The line's terms hold only if something the investor must check does."""
    return bool(_CONDITION.search(split_reason(text)[0]))


def _line_size(rest: str, exiting: bool = False) -> tuple[str, tuple[int, int] | None]:
    """The sizing words of the action clause (up to the first ';' or dash),
    normalized, with their span in ``rest`` so the rationale can skip them.
    ``exiting`` (the line says "exit") leaves out the money the exit frees."""
    clause = _CLAUSE_END.split(rest, maxsplit=1)[0]
    best: re.Match | None = None
    for pat in _SIZE_PATTERNS:
        m = next(
            (
                m
                for m in pat.finditer(clause)
                if not (
                    exiting
                    and pat.pattern == _AMOUNT_SIZE
                    and (_FREED_BEFORE.search(clause[: m.start()]) or _FREED_AFTER.match(clause, m.end()))
                )
                and not (pat in (_SIZE_PATTERNS[0], _SIZE_PATTERNS[-1]) and _OTHER_TARGET.search(clause[: m.start()]))
            ),
            None,
        )
        if m and (best is None or m.start() < best.start()):
            best = m
    if best is None:
        return "", None
    if best.re is _SIZE_PATTERNS[-1]:
        # "trim from 8.2% to 6%": the target, not the weight it starts from.
        best = _SIZE_PATTERNS[0].search(clause, best.end()) or best
    return " ".join(best.group(0).split()), best.span()


def _sale_action(rest: str, size: str, at: int = 0) -> tuple[str, bool]:
    """What a "sell" or "exit" line asks for: "trim" when it states a partial
    size ("sell down to 5%", "exit half", "sell ~$100", "sell 4 shares"),
    else "exit", since the order ticket for an exit is the whole position
    (2026-12-22 review). ``at`` is where ``size`` starts in ``rest``. The
    second value: whether the size words still say what to do now ("sell all
    4 shares" is all of it, so they don't)."""
    from app.services.shadow_book import partial_size  # late import: shadow_book -> advice

    # A dash straight after the action word opens the clause ("sell — half").
    clause = next((c for c in _CLAUSE_END.split(rest) if c.strip()), "")
    head = re.match(r"[\s,:]*[^,]*", clause).group(0)  # before the first reason
    word, pct = _PARTIAL_SELL.search(head), _BARE_PCT.match(head)
    parts = [m.start() for m in (word, pct) if m]
    if partial_size(size):
        parts.append(at)
    if not parts:
        return "exit", True
    if _THE_REST.search(clause):
        return "exit", True
    full = _FULL_SELL.search(clause)
    if full and full.start() < min(parts):
        return "exit", False
    return "trim", True


# ---------- a size in the ticker's own currency ----------
#
# A call states its amount in the currency the name is quoted in (2026-11-25):
# the order ticket and the shadow book turn an amount into shares only when
# the two match, so "buy ~$100" on a EUR-quoted name sized nothing —
# the ticket read "convert before sizing" and the shadow book skipped it.
# The lenses are told so and given the rates (the digest's FX line); a line
# that still states another currency is restated here before it is stored.
_SYMBOL_OF = {code: sym for sym, code in AMOUNT_SYMBOLS.items()}
_AMOUNT = re.compile(
    r"~?\s?(?:(?P<sym>[$€£])|\b(?P<code>" + _CODES + r")\s?)\s?"
    r"(?P<num>" + _NUM + r")(?P<k>\s?k\b)?",
    re.I,
)


def _rate_on(from_ccy: str, to_ccy: str, day: date) -> float | None:
    """1 ``from_ccy`` in ``to_ccy`` at the stored close on ``day`` or the
    nearest earlier one (the basis day, like price_at_call), else the live
    rate; None when neither is known."""
    try:
        series = fx.get_rate_series(from_ccy, to_ccy, (day - timedelta(days=10)).isoformat())
    except Exception:
        series = None
    if series is not None:
        upto = series.dropna()
        upto = upto.loc[upto.index <= pd.Timestamp(day)]
        if not upto.empty and float(upto.iloc[-1]) > 0:
            return float(upto.iloc[-1])
    try:
        rate = fx.get_rate(from_ccy, to_ccy)
    except Exception:
        rate = None
    return rate if rate and rate > 0 else None


def _fmt_amount(value: float, ccy: str) -> str:
    """"~€86", "~£1,250", "~CHF 92": a converted amount, rounded (it was a
    "~" figure to begin with)."""
    num = f"{value:,.0f}" if value >= 10 else f"{value:.2f}".rstrip("0").rstrip(".")
    sym = _SYMBOL_OF.get(ccy)
    return f"~{sym}{num}" if sym else f"~{ccy} {num}"


def size_in_currency(size: str, ccy: str, day: date) -> str:
    """``size`` with every amount in another currency restated in ``ccy`` (the
    ticker's quote currency) at ``day``'s rate: "~$100 staged" on a EUR name
    becomes "~€86 staged". Unchanged when it states no amount, already
    states ``ccy``, or no rate is known (the ticket then says so)."""
    if not size or not ccy:
        return size
    rates: dict[str, float | None] = {}

    def restate(m: re.Match) -> str:
        src = AMOUNT_SYMBOLS[m.group("sym")] if m.group("sym") else m.group("code").upper()
        if src == ccy:
            return m.group(0)
        if src not in rates:
            rates[src] = _rate_on(src, ccy, day)
        rate = rates[src]
        if rate is None:
            return m.group(0)
        value = float(m.group("num").replace(",", "")) * (1000 if m.group("k") else 1)
        lead = " " if m.group(0)[:1].isspace() else ""
        return lead + _fmt_amount(value * rate, ccy)

    return _AMOUNT.sub(restate, size)


def _line_level(rest: str) -> float | None:
    """The single price the line anchors the action to: a copied swing
    level ("toward sup 78.40", "into res 96.80") or an explicit "at 9.87".
    A target or a zone edge without the sup/res tag is not an anchor —
    provenance is checked against the ticker's own S/R zones when stored."""
    m = _LEVEL_SR.search(rest) or _LEVEL_AT.search(rest)
    if not m:
        return None
    try:
        level = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return level if level > 0 else None


# Room for the date, the condition and the money of a call that waits: at 160
# the condition was cut in half (2026-12-29).
TERMS_MAX_CHARS = 320
REASON_MAX_CHARS = 240


def _shortened(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—–-") + "…"


def _line_rationale(rest: str, size_span: tuple[int, int] | None) -> str:
    text = rest
    if size_span is not None:
        text = rest[: size_span[0]] + rest[size_span[1] :]
    text = re.sub(r"\s+(?=[,;])", "", " ".join(text.split())).strip(" ,;:—–-.")
    return _shortened(text, TERMS_MAX_CHARS)


# ---------- funding (read-time, from the line's own wording) ----------
#
# The Today table's funding column (2026-09-06 review, U1/M1): where the
# money for a buy comes from, as the bottom line itself words it — "from
# cash", "funded by the MRK/HON exit proceeds", "from the next deposit".
# Read from the stored rationale on every read (the rationale keeps the
# line's latest wording minus its size words), never stored: a fold that
# rewords the funding updates it for free, and the existing record needs
# no rebuild. Tickers must be upper-case as written (the inner group turns
# case-insensitivity back off), so "from a sale" yields nothing rather
# than a fake symbol.
_FUNDING = re.compile(
    r"\b(?:funded\s+(?:by|from|with|out\s+of)|from|using|out\s+of)\s+"
    r"(?:the\s+)?"
    r"(?P<src>(?:(?:next|new|fresh|idle|spare|existing|current|available)\s+)?"
    r"(?:(?-i:[A-Z]{3})\s+(?=cash\b))?"
    r"(?:cash\b|deposit\b|money\b|dividends?\b|proceeds\b"
    r"|(?:(?-i:[A-Z][A-Z0-9.\-]*(?:/[A-Z][A-Z0-9.\-]*)*)\s+)?"
    r"(?:exit|trim|sale|sales)\b(?:\s+proceeds)?))",
    re.I,
)


def funding_of(text: str) -> str:
    """The funding source a call line states, normalized to one space per
    gap ("cash", "MRK/HON exit proceeds", "fresh cash"), or "" when it
    states none."""
    m = _FUNDING.search(split_reason(text)[0])
    return " ".join(m.group("src").split()) if m else ""


def waits_for_deposit(funding: str) -> bool:
    """Is a buy with this funding one the next deposit may pay for? Yes when
    the line says so or names no source; not when it is paid from the cash
    already there or from a sale."""
    return not funding or bool(re.search(r"\b(?:deposit|new|fresh|money)\b", funding, re.I))


def parse_bottom_line(text: str, report_day: date) -> tuple[list[dict], list[str]]:
    """Deterministic read of a contract-shaped bottom line: the calls in the
    same dict shape ``_parse_calls`` yields from the model, plus the lines
    that did not fit the shape (for the model, or for nothing). Tickers are
    taken as written and must be upper-case symbols; a reversed
    "Company (TICKER)" is accepted like the adorned form the model path
    already tolerates."""
    calls: list[dict] = []
    leftovers: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _CALL_LINE.match(line)
        if m is None:
            leftovers.append(line)
            continue
        sym = m.group("sym")
        paren = _clean_name(m.group("paren") or "")
        ticker, name = sym, paren
        if not (re.match(_TICKER_RE, sym) and sym == sym.upper() and re.search(r"[A-Z]", sym)):
            # "Adidas (ADS.DE)" — the symbol sits in the parenthetical.
            if paren and re.match(_TICKER_RE, paren) and paren == paren.upper():
                ticker, name = paren, _clean_name(sym)
            else:
                leftovers.append(line)
                continue
        if ticker in _NOT_TICKERS:
            leftovers.append(line)
            continue
        if name.upper() == ticker:
            name = ""  # "MRK (MRK)" — the symbol repeated is not a company name
        word = m.group("action").lower()
        rest, reason = split_reason(_PCT_ARROW.sub(r"\1 to ", _MARKUP.sub("", m.group("rest"))))
        action = _ACTION_WORDS[word]
        if action not in _KNOWN_ACTIONS:
            continue  # promote / pass: not commitments, not retirements
        size, span = _line_size(rest, word == "exit") if action in ACTIONS else ("", None)
        if action == "exit":
            action, sized = _sale_action(rest, size, span[0] if span else 0)
            if not sized:
                size, span = "", None
        clause = _CLAUSE_END.split(rest, maxsplit=1)[0]
        rationale = _line_rationale(rest, span) if action in ACTIONS else ""
        if rationale and reason:
            rationale += f" — because {_shortened(reason, REASON_MAX_CHARS)}"
        elif reason and action in ACTIONS:
            rationale = f"— because {_shortened(reason, REASON_MAX_CHARS)}"
        waits = wait_of(rest, report_day) if action in ACTIONS else None
        calls.append(
            {
                "ticker": ticker,
                "name": name,
                "action": action,
                "size": size,
                "rationale": rationale,
                "horizon": _line_horizon(rest, report_day) if action in ACTIONS else None,
                "waits_for": waits[0] if waits else None,
                "level": _line_level(rest) if action in ACTIONS else None,
                "at_market": bool(action in ACTIONS and _AT_MARKET.search(clause)),
            }
        )
    return calls, leftovers


def _looks_like_call(line: str) -> bool:
    """A leftover line worth a model read: it names a symbol-shaped token and
    uses an action word — anything else is prose the parser rightly skipped."""
    if not _ACTION_ANY.search(line):
        return False
    return any(t not in _NOT_TICKERS for t in _UPPER_TOKEN.findall(line))


# ---------- the investor's disputes (WP5b) ----------
#
# A dispute is the investor disagreeing with a standing call and wanting an
# answer, not a closure (Declined is the closure). The digest marks the call
# INVESTOR DISPUTES, the shared rules make the next Moves report answer it
# under a '## Investor disputes' heading — one paragraph per ticker,
# beginning with the ticker — and this parser reads that section back the
# way parse_bottom_line reads the bottom line: no model, no inference.

DISPUTE_ANSWER_KINDS = frozenset({"moves"})  # the sizing desk owns the answer
DISPUTE_MAX_CHARS = 500
DISPUTE_ANSWER_MAX_CHARS = 2_000
_DISPUTES_HEADING = re.compile(r"(?im)^#{1,6}\s*investor disputes?\s*$")
_ANY_HEADING = re.compile(r"(?m)^#{1,6}\s+\S")
_DISPUTE_PARA = re.compile(
    r"^(?:[-*•]\s*)?(?:\*\*|__)?\s*(?P<sym>[A-Za-z0-9][A-Za-z0-9.\-]{0,19})"
    r"(?:\s*\((?P<paren>[^()]+)\))?"
)


def dispute_section(content: str) -> str:
    """Text under the last '## Investor disputes' heading, up to the next
    heading of any level; '' when the report has no such section."""
    matches = list(_DISPUTES_HEADING.finditer(content))
    if not matches:
        return ""
    last = matches[-1]
    rest = content[last.end():]
    nxt = _ANY_HEADING.search(rest)
    return (rest[: nxt.start()] if nxt else rest).strip()


def _paragraph_ticker(line: str) -> str | None:
    """The ticker a dispute paragraph opens with — 'MRK — …', 'MRK (Merck
    & Co.) — …', '**MRK**: …', '- MRK …' or the reversed 'Merck
    (MRK) — …' — or None when the line opens with prose."""
    m = _DISPUTE_PARA.match(line)
    if m is None:
        return None
    sym, paren = m.group("sym"), _clean_name(m.group("paren") or "")
    if re.match(_TICKER_RE, sym) and sym == sym.upper() and re.search(r"[A-Z]", sym):
        ticker = sym
    elif paren and re.match(_TICKER_RE, paren) and paren == paren.upper():
        ticker = paren
    else:
        return None
    return None if ticker in _NOT_TICKERS else ticker


def parse_dispute_answers(content: str) -> dict[str, str]:
    """{ticker: paragraph} from the report's '## Investor disputes' section:
    a paragraph is the lines from one ticker-opening line to the next (or a
    blank line), whole and whitespace-normalized — the desk's answer in its
    own words. Deterministic, like parse_bottom_line; a report without the
    section answers nothing. The first paragraph per ticker wins."""
    section = dispute_section(content)
    if not section:
        return {}
    answers: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current is not None and buf:
            text = " ".join(" ".join(buf).split())
            if text and current not in answers:
                answers[current] = text

    for raw in section.splitlines():
        line = raw.strip()
        if not line:
            flush()
            current, buf = None, []
            continue
        ticker = _paragraph_ticker(line)
        if ticker is not None:
            flush()
            current, buf = ticker, [line]
        elif current is not None:
            buf.append(line)
    flush()
    return answers


def _store_dispute_answers(db: Session, report: AdvisorReport) -> int:
    """Stamp the report's '## Investor disputes' paragraphs on the disputed
    calls they answer: every call disputed (and still unanswered) BEFORE
    the report whose ticker has a paragraph. Chronology matters for the
    backfill — a dispute raised after the report cannot have been answered
    by it. Returns the number answered; commits with the extraction."""
    if report.kind not in DISPUTE_ANSWER_KINDS:
        return 0
    answers = parse_dispute_answers(report.content)
    if not answers:
        return 0
    when = _naive_dt(report.created_at)
    pending = db.scalars(
        select(AdviceCall).where(
            AdviceCall.disputed_at.is_not(None),
            AdviceCall.dispute_answered_at.is_(None),
            AdviceCall.ticker.in_(list(answers)),
        )
    ).all()
    n = 0
    for call in pending:
        if _naive_dt(call.disputed_at) > when:
            continue
        call.dispute_answer = answers[call.ticker][:DISPUTE_ANSWER_MAX_CHARS]
        call.dispute_answered_report_id = report.id
        call.dispute_answered_at = report.created_at
        n += 1
        log.info(
            "report #%s: answered the investor's dispute on %s (%s)",
            report.id,
            call.ticker,
            call.action,
        )
    return n


# ---------- the review desk's verdicts (WP4, review U11) ----------
#
# The CIO review's bottom line is agree: / dispute: / watch: lines on the
# standing record. The moves desk answers them inside its report; the user
# only needs the resolution — so the verdict on each open call is read here,
# deterministically, from the latest review and worn as a badge on the row,
# and the desk-to-desk dialogue stays in the reports.

_VERDICT_LINE = re.compile(
    r"^\s*(?:[-*•]\s*|\d+[.)]\s*)?\**\s*(?P<verdict>agree|dispute)\s*\**\s*:\s*\**\s*"
    r"(?P<sym>[A-Za-z0-9][A-Za-z0-9.\-]{0,19})\**(?:\s*\((?P<paren>[^()]+)\))?\**"
    r"\s*(?P<rest>.*)$",
    re.I,
)


def parse_review_verdicts(content: str) -> dict[str, tuple[str, str]]:
    """{ticker: (verdict, line)} from a review report's bottom line — the
    'agree:' / 'dispute:' lines that open with a ticker ('agree: MRK (Merck
    & Co.) exit — …', '**dispute:** Adidas (ADS.DE) — …'). The line
    text after the verdict word is kept whole for the badge's hover. The
    first line per ticker wins; 'watch:' lines are risks, not verdicts on a
    call, and are skipped."""
    from app.services.advisor import _bottom_line  # late import: advisor calls back into this module

    out: dict[str, tuple[str, str]] = {}
    for raw in _bottom_line(content).splitlines():
        m = _VERDICT_LINE.match(raw.strip())
        if m is None:
            continue
        sym, paren = m.group("sym"), _clean_name(m.group("paren") or "")
        if re.match(_TICKER_RE, sym) and sym == sym.upper() and re.search(r"[A-Z]", sym):
            ticker = sym
        elif paren and re.match(_TICKER_RE, paren) and paren == paren.upper():
            ticker = paren
        else:
            continue
        if ticker in _NOT_TICKERS or ticker in out:
            continue
        text = raw.strip()
        text = re.sub(
            r"^\s*(?:[-*•]\s*|\d+[.)]\s*)?\**\s*(?:agree|dispute)\s*\**\s*:\s*\**\s*", "", text, flags=re.I
        )
        out[ticker] = (m.group("verdict").lower(), " ".join(text.split()))
    return out


def _extract_with_model(db: Session, report: AdvisorReport, text: str) -> list[dict]:
    """The model read of bottom-line text the parser could not shape. The
    answer is judged before it is trusted: an empty answer is a
    transport-shaped flake (raise — the report stays unstamped for the
    backfill); prose, or a cut-off answer with no JSON object in it, earns
    one retry with a far larger budget and an explicit JSON-only nudge, and
    raises if that fails too. A stamped "nothing committed" is reserved for
    an answer that actually parsed to an empty list."""
    model, think = news.llm_config(db)
    # The report date rides along so a stated "August 11" resolves to a
    # concrete horizon year.
    dated = f"Report dated {local_date_of_utc(report.created_at).isoformat()}:\n{text}"
    # Mechanical transcription of a few bottom-line rows: a configured
    # reasoning level is forced OFF here — a think=max pass spent the whole
    # token budget thinking and returned empty content (seen twice,
    # 2026-08-07/09). Non-thinking configs pass through unchanged.
    think_param = False if think else think
    attempts = (
        (EXTRACT_MAX_TOKENS, EXTRACT_SYSTEM),
        (
            EXTRACT_RETRY_MAX_TOKENS,
            EXTRACT_SYSTEM
            + " Output the JSON object only — no reasoning, no commentary "
            "before or after it.",
        ),
    )
    last: llm_providers.ChatResult | None = None
    for budget, system in attempts:
        result = llm_providers.chat_full(
            db,
            model,
            system,
            dated,
            schema=EXTRACT_SCHEMA,
            max_tokens=budget,
            think=think_param,
        )
        content = news.strip_think(result.content).strip()
        if not content:
            # A thinking-only answer is a transport-shaped flake, NOT
            # "nothing committed": leave the report unstamped so the
            # backfill retries it. Stamping here silently dropped two
            # affirmation folds and cascaded into false lapses.
            raise llm_providers.ProviderError(
                f"extractor returned empty content for report #{report.id}"
            )
        if llm_providers.parse_json_object(content) is not None:
            return _parse_calls(content)
        last = result
        log.warning(
            "report #%s: extractor answer unusable (done_reason=%r, %d chars, "
            "%d-token budget) — %s",
            report.id,
            result.done_reason,
            len(content),
            budget,
            "retrying with a larger budget" if budget == EXTRACT_MAX_TOKENS else "giving up",
        )
    raise llm_providers.ProviderError(
        f"extractor returned no usable JSON for report #{report.id} twice "
        f"(done_reason={last.done_reason if last else None!r})"
    )


def _validated_level(
    ticker: str,
    stated: float | None,
    ref_price: float | None,
    investor: list[tuple[float, float]] | None = None,
) -> float | None:
    """The bottom line's stated anchor level, kept only with provenance: it
    must sit inside a range the investor stated on the name (`investor`, a
    dispute or note — 2026-09-16) or match one of the ticker's own computed
    S/R zones (what the digest showed the model) within LEVEL_MATCH_TOL.
    When the recompute is unavailable (network), fall back to a
    ±LEVEL_SANITY_BAND check against the call-day price; with neither
    available the level is dropped — an unverifiable number must not enter
    the record. The call itself always survives; only its anchor is at
    stake. Returned in the quote's own unit (_in_quote_unit), the one it is
    stored in; ``investor`` is in the currency the app shows."""
    if stated is None:
        return None
    stated = _in_quote_unit(ticker, stated, ref_price)
    shown = in_main_unit(ticker, stated) or stated
    if investor and any(lo <= shown <= hi for lo, hi in investor):
        log.info("kept level %.4f on %s — inside the investor's stated zone", stated, ticker)
        return stated
    zones: list[dict] = []
    try:
        df = market_data.get_history(ticker, period="1y")
        if df is not None and not df.empty:
            zones = technicals.sr_levels(df)
    except Exception:  # a flaky fetch must not fail extraction
        zones = []
    if zones:
        if any(abs(stated - z["level"]) <= z["level"] * LEVEL_MATCH_TOL for z in zones):
            return stated
        log.info(
            "dropped level %.4f on %s — matches no computed S/R zone",
            stated,
            ticker,
        )
        return None
    if ref_price:
        if abs(stated - ref_price) <= ref_price * LEVEL_SANITY_BAND:
            return stated
        log.info(
            "dropped level %.4f on %s — outside the sanity band of the "
            "call-day price %.4f (S/R unavailable)",
            stated,
            ticker,
            ref_price,
        )
        return None
    log.info("dropped level %.4f on %s — unverifiable (no S/R, no price)", stated, ticker)
    return None


def _resolve_name(db: Session, ticker: str, stated: str = "") -> str | None:
    """Company name for a stored call, best effort and extraction-time only
    (scorecard reads must stay offline): the bottom line's own wording wins,
    else the discovery pool's researched name, else a quote-provider info
    lookup — everything swallowed, because a missing name is a cosmetic gap
    and extraction must never fail a report over one."""
    if stated:
        return stated
    try:
        pooled = db.scalars(
            select(Candidate.name).where(func.upper(Candidate.ticker) == ticker)
        ).first()
        if pooled:
            return _clean_name(pooled) or None
        info = market_data.get_info(ticker)
        return (
            _clean_name(str(info.get("shortName") or info.get("longName") or ""))
            or None
        )
    except Exception:
        return None


def _price_on_or_before(closes: pd.DataFrame, ticker: str, day: date) -> float | None:
    """The stored close on `day` or the nearest earlier one, for the
    price-at-call audit column (display only — returns use ratios within
    the same series, so this never mixes units into the scoring)."""
    if closes.empty or ticker not in closes.columns:
        return None
    series = closes[ticker].dropna()
    if series.empty:
        return None
    upto = series.loc[series.index <= pd.Timestamp(day)]
    if upto.empty:
        return None
    value = float(upto.iloc[-1])
    return value if value > 0 else None


def _core_symbols(core: set[str]) -> set[str]:
    """Core holdings plus their bare base symbols — reports write crypto
    pairs both ways ("BTC-USD" and "BTC"), and a call on either form is
    the same out-of-scope advice."""
    out = set(core)
    for sym in core:
        base, _, _ = sym.partition("-")
        if base:
            out.add(base)
    return out


def _call_day(call: AdviceCall) -> date:
    """The local calendar day the call was first made: the day its windows
    start from. Its stamp is naive UTC, so a call stamped between local
    midnight and UTC midnight (00:00 to 02:00 in a Paris summer) has a UTC
    date one day before its local one. The basis close and the 90-day target
    in _returns always read the local day; the window end and the follow
    window read the UTC date, so for those calls the window closed a day
    before the 90-day return was due (an event call never got one) and a
    trade from the evening before the call counted as following it."""
    return local_date_of_utc(call.created_at)


def _waits(call: AdviceCall) -> tuple[date, date] | None:
    """wait_of on the call's latest wording. Accepts the scored rows too."""
    return wait_of(call.rationale, local_date_of_utc(call.last_affirmed_at or call.created_at))


def _deadline(call: AdviceCall) -> date | None:
    """The call's stated event date, unless its latest wording waits for that
    day or a later one: "toward 40.00 by Dec 1" that became "after the Dec 10
    print" has no deadline of Dec 1 left."""
    waits = _waits(call)
    if call.horizon_date is not None and waits is not None and call.horizon_date <= waits[0]:
        return None
    return call.horizon_date


def is_waiting(call: AdviceCall, today: date) -> bool:
    """The date the call waits for has not passed: nothing to do yet."""
    waits = _waits(call)
    return waits is not None and today < waits[1]


def _window_end(call: AdviceCall) -> date:
    """The last day this call is judged on: 90 days from the local day it
    was first made, shortened — never extended — by a stated event horizon
    plus the reaction buffer."""
    end = _call_day(call) + timedelta(days=RET_WINDOW_DAYS)
    deadline = _deadline(call)
    if deadline is not None:
        end = min(end, deadline + timedelta(days=HORIZON_BUFFER_DAYS))
    return end


def _follow_end(call: AdviceCall) -> date:
    """The last day a trade counts as following the call: 14 days from its
    most recent affirmation — a standing call the lens keeps restating keeps
    inviting action (ENEL.MI, affirmed ×42 and bought on days 17 and 24,
    read as "not followed" while the window hung off the first call date;
    2026-09-06 review E2) — but an event call must be acted on BEFORE its
    event: selling after the print the advice warned about is not following
    it. A call that waits for a date gets its 14 days from the first day it
    can be done: they ran out before the print it waited for (2026-12-29).
    The returns anchor stays the first call date. Both days are local
    (_call_day)."""
    start = _call_day(call)
    anchor = local_date_of_utc(call.last_affirmed_at or call.created_at)
    waits = _waits(call)
    if waits is not None:
        anchor = max(anchor, waits[1])
    end = anchor + timedelta(days=FOLLOW_WINDOW_DAYS)
    deadline = _deadline(call)
    if deadline is not None:
        end = min(end, deadline)
    return max(end, start)


def _held_on(ticker: str, day: date, txs: list[Transaction]) -> float:
    """Quantity of the ticker held at the end of `day`, from the trade log."""
    return sum(
        t.quantity if t.type in (TxType.BUY, TxType.RSU) else -t.quantity
        for t in txs
        if t.ticker == ticker
        and t.type in (TxType.BUY, TxType.SELL, TxType.RSU)
        and t.date <= day
    )


def _acted_by(db: Session, call: AdviceCall, when: date, txs: list[Transaction]) -> str:
    """_followed as of ``when``: only the trades and orders dated up to that
    day, so a chronological rebuild reads each report the way the live pass
    did."""
    orders = list(
        db.scalars(
            select(OpenOrder).where(
                OpenOrder.status.in_(("open", "filled")), OpenOrder.placed_at <= when
            )
        )
    )
    return _followed(call, [t for t in txs if t.date <= when], orders)


def _done_before(
    db: Session, call: AdviceCall, when: date, txs: list[Transaction], day: date
) -> bool:
    """Did the investor act on the call, and before ``day``?"""
    followed = _acted_by(db, call, when, txs)
    if followed not in ("yes", "partial"):
        return False
    acted = _acted_on(call, [t for t in txs if t.date <= when], [], followed)
    return acted is not None and acted < day


def _decline_stands(db: Session, call: AdviceCall, when: date, txs: list[Transaction]) -> bool:
    """The investor's no still closes the call: nothing the adviser writes
    reopens it (a hold line in between used to, 2026-12-22 review), only a
    trade or an order of theirs on its side does. The rule _status shows."""
    return call.declined_at is not None and _acted_by(db, call, when, txs) == "no"


def _open_call_at(
    db: Session, ticker: str, when: date, txs: list[Transaction]
) -> AdviceCall | None:
    """The ticker's standing call still open as of `when`, or None.

    At most one call per ticker is open at any time (extraction runs
    chronologically and an opposite-side call reverses the open one), so
    only the newest non-reversed row needs judging: it is closed if its
    judging window ended (90 days, or its own stated event), it was stood
    down, or it lapsed. A call the investor already ACTED on stays open for
    folding (2026-09-06 review E6): the lens restating an executed call is
    acknowledging it, not making a new one — closing it minted three CAT
    trim rows in five days, each stood down separately."""
    call = db.scalars(
        select(AdviceCall)
        .where(AdviceCall.ticker == ticker, AdviceCall.reversed_at.is_(None))
        .order_by(AdviceCall.created_at.desc(), AdviceCall.id.desc())
        .limit(1)
    ).first()
    if call is None or call.action not in ACTIONS:
        return None
    declined = _decline_stands(db, call, when, txs)
    # Checked AFTER the newest-row fetch, not in the query: a superseded
    # newest row must keep blocking older non-reversed rows from
    # resurfacing, exactly like the lapse check below. A declined row stood
    # down before 2026-12-22 is still the investor's no.
    if call.superseded_at is not None and not declined:
        return None
    start = _call_day(call)
    if start > when or when >= _window_end(call):
        return None
    if declined:
        # The investor's decision is terminal for the row: it neither
        # lapses nor folds. It still stands here so an opposite-side call
        # reverses it and a same-side re-pitch meets the decline guard.
        return call
    # A lapsed proposal is closed for folding too: the lens walked away, so
    # a later re-pitch is a NEW opinion with its own anchor, not affirmation
    # ×N of one nobody stood behind. Same computation the scorecard shows —
    # only reports up to the extraction date count (backfill chronology).
    kind_reports = [
        t for t in _extracted_report_times(db, call.kind) if local_date_of_utc(t) <= when
    ]
    if _lapsed_on(call, txs, kind_reports) is not None:
        return None
    # An EXECUTED call its lens then fell silent on for as long is closed
    # for folding too (2026-09-17). E6 keeps a followed row open while the
    # lens keeps restating it — the days right after a fill, when it is
    # acknowledging the execution — but once it has dropped the name for
    # LAPSE_SILENT_TRADING_DAYS trading days the plan was carried out, and
    # a later same-side line is a NEW call: a "second buy" and a
    # "zone add" pitched a week after the fills folded into the rows
    # already marked followed, read "Followed", and left the Today
    # box and the Open list empty for the very lines the bottom line asked
    # for. Only an acted-on call closes this way: an unacted sell-side call
    # stays live by design, and an unacted buy on a name already held keeps
    # folding rather than opening a second open row on the ticker. Judged
    # as of the report day (_acted_by).
    if _silent_since(call, kind_reports) is not None:
        if _acted_by(db, call, when, txs) in ("yes", "partial"):
            return None
    return call


def _basis_day(created_at: datetime) -> date:
    """The day whose last stored close anchors a call's price: the day
    BEFORE the call's local day. A session's bar is stored only once it is
    complete, so this is the newest close the tracker — and the model
    reading the digest — had when the call was made; weekend calls anchor on
    Friday. price_at_call and the scored return both use it, so a row and
    its percentage agree by construction (2026-09-06 review E4: scoring
    from the first close AFTER the call day dropped the call-day move and
    disagreed with the displayed price by a session)."""
    return local_date_of_utc(created_at) - timedelta(days=1)


def extract_in_order(db: Session, report: AdvisorReport) -> bool:
    """Extract `report` only once every OLDER unstamped report has been
    extracted, oldest first. The fold/reverse logic assumes chronology (a
    standing call is judged against the ticker's newest row), so a report
    whose extraction flaked must never be extracted BEHIND newer ones:
    that inserted a duplicate open row and left an opposite-side call
    unreversed (2026-09-02 review). If an older report still fails, this
    one stays unstamped too and the backfill drains the queue in order.
    Returns True when `report` itself got stamped."""
    older = list(
        db.scalars(
            select(AdvisorReport)
            .where(
                AdvisorReport.calls_extracted_at.is_(None),
                AdvisorReport.id != report.id,
                AdvisorReport.created_at <= report.created_at,
            )
            .order_by(AdvisorReport.created_at, AdvisorReport.id)
        ).all()
    )
    for prior in older:
        try:
            extract_for_report(db, prior)
        except llm_providers.ProviderError as exc:
            log.warning(
                "report #%s left unstamped: older report #%s failed extraction "
                "(%s) — the backfill retries them in order",
                report.id,
                prior.id,
                exc,
            )
            return False
    extract_for_report(db, report)
    return True


def extract_for_report(db: Session, report: AdvisorReport) -> int:
    """Extract the report's bottom-line commitments and fold them into the
    standing record. Returns the number of NEW calls stored (affirmations
    and reversals mutate existing rows); stamps the report either way so
    "extracted, nothing committed" never gets reprocessed. A NON_COMMITTING
    kind (review) is stamped without ever calling the extractor — zero
    spend, zero rows. Raises ProviderError only on transport-level failure
    (nothing stamped then, so the backfill retries it later)."""
    from app.services.advisor import _bottom_line, core_holdings  # late import: advisor calls back into this module

    text = _bottom_line(report.content)
    # The Moves desk's answers to the investor's disputes ride their own
    # section, whatever the bottom line did — stored before the calls fold
    # so the answer and any fold/stand-down carry the same report stamp.
    _store_dispute_answers(db, report)
    calls: list[dict] = []
    if text and report.kind not in NON_COMMITTING_KINDS:
        # Parser first: a contract-shaped bottom line is read without any
        # model; only the lines that did not fit the shape — or the whole
        # text when none did (a prose bottom line) — go to the model.
        parsed, leftovers = parse_bottom_line(text, local_date_of_utc(report.created_at))
        if not parsed:
            calls = _extract_with_model(db, report, text)
        else:
            calls = _dedupe_calls(parsed)
            odd = [line for line in leftovers if _looks_like_call(line)]
            if odd:
                calls = _dedupe_calls(calls + _extract_with_model(db, report, "\n".join(odd)))
            log.info(
                "report #%s: bottom line parsed deterministically — %d call line(s), "
                "%d left to the model",
                report.id,
                len(parsed),
                len(odd),
            )
    # Core holdings never enter the scorecard. The lens rules already keep
    # them out of '## Bottom line', but a narrative CORE HOLD mention can
    # still slip through — filter deterministically rather than trusting
    # two LLMs in a row.
    if calls:
        core = _core_symbols(core_holdings(db))
        blocked = [c for c in calls if c["ticker"] in core]
        if blocked:
            log.warning(
                "report #%s: dropped %d extracted call(s) on core holding(s) %s",
                report.id,
                len(blocked),
                ", ".join(sorted({c["ticker"] for c in blocked})),
            )
            calls = [c for c in calls if c["ticker"] not in core]
    new_calls = 0
    if calls:
        when = report.created_at
        # The local day, like the call rows it is compared with (_call_day)
        # and the basis close (_basis_day).
        day = local_date_of_utc(when)
        txs = list(db.scalars(select(Transaction).order_by(Transaction.date)).all())
        # "On the radar" for the unlisted-buy guard: the watchlist as it is
        # now, plus every name ever transacted and every promoted candidate.
        # The guard exists to stop the lens front-running a promote decision
        # on a pool name; a chronological rebuild has no watchlist history,
        # and a proposal on a name the investor went on to buy
        # was plainly on it at the time.
        watched = set(db.scalars(select(WatchlistItem.ticker)).all())
        watched |= {t.ticker for t in txs}
        watched |= set(
            db.scalars(select(Candidate.ticker).where(Candidate.status == "promoted")).all()
        )
        closes = market_data.get_close_series(
            [c["ticker"] for c in calls],
            (day - timedelta(days=CLOSES_LOOKBACK_DAYS)).isoformat(),
        )
        committed = {c["ticker"] for c in calls if c["action"] in ACTIONS}
        # Rows this report opens: the session does not flush on its own (a
        # flush here would hold the write lock through the lookups below), so
        # _open_call_at does not see them yet.
        opened: dict[str, AdviceCall] = {}

        def standing_call(ticker: str) -> AdviceCall | None:
            return opened.get(ticker) or _open_call_at(db, ticker, day, txs)

        def retirable_call(ticker: str) -> AdviceCall | None:
            """The call a hold, a watch or a rejection stands down: never one
            the investor declined, which is closed already and must keep
            meeting the re-pitch guard."""
            call = standing_call(ticker)
            if call is None or _decline_stands(db, call, day, txs):
                return None
            return call

        for c in calls:
            if c["action"] == WATCH_ACTION:
                # A watch on a name with a standing BUY proposal stands the
                # proposal down in words (the NVDA "the buy stays stood
                # down" line); on anything else it is inert. Never stores.
                if c["ticker"] in committed:
                    continue
                standing = retirable_call(c["ticker"])
                if standing is not None and _side(standing.action) == "buy":
                    standing.superseded_at = when
                    log.info(
                        "report #%s: watch stood down the standing buy call on %s",
                        report.id,
                        standing.ticker,
                    )
                continue
            if c["action"] in RETIRE_ACTIONS:
                # An explicit hold stands the ticker's standing call down —
                # the adviser walked away in words, not just silence (the
                # only retirement a sell-side call has; buy proposals get it
                # ahead of their silence lapse). A report that both commits
                # on a ticker and holds it is contradictory: the commitment
                # wins and the hold is dropped. Never stores a row.
                if c["ticker"] in committed:
                    continue
                standing = retirable_call(c["ticker"])
                if standing is not None:
                    standing.superseded_at = when
                    log.info(
                        "report #%s: hold stood down the standing %s call on %s",
                        report.id,
                        standing.action,
                        standing.ticker,
                    )
                continue
            # A stated horizon must sit at or ahead of the report day and
            # within reason; anything else is treated as unstated (90d
            # backstop). Same-day stands: "trim before today's print" on the
            # print's own morning is a real event call, and dropping its date
            # would hand it the 90d window the event cap exists to prevent.
            horizon = c["horizon"]
            if horizon is not None and not (
                day <= horizon <= day + timedelta(days=HORIZON_MAX_DAYS)
            ):
                horizon = None
            # Position as of the START of the call day: a name sold on the
            # call day itself was held when the call was made (TXN, sold
            # the morning of its exit call — a follow, not a phantom).
            if c["action"] in SELL_SIDE and _held_on(c["ticker"], day - timedelta(days=1), txs) <= 1e-9:
                # "Exit ROST" about a name never owned is the adviser
                # REJECTING a candidate, not a call anyone can act on — it
                # could never be followed and reads as nonsense advice. If
                # it contradicts a standing entry call, that withdrawal is
                # real signal (the adviser changed its mind on the entry) —
                # record the reversal; either way, store no row.
                standing = retirable_call(c["ticker"])
                if standing is not None and _side(standing.action) == "buy":
                    standing.reversed_at = when
                log.info(
                    "report #%s: dropped position-less %s call on %s",
                    report.id,
                    c["action"],
                    c["ticker"],
                )
                continue
            if c["action"] in BUY_SIDE and c["ticker"] not in watched and (
                _held_on(c["ticker"], day - timedelta(days=1), txs) <= 1e-9
            ):
                # "Buy SYY" about a name neither held nor watchlisted is the
                # adviser front-running the investor's promote decision —
                # discovery candidates reach the buy side only once the
                # investor moves them to the watchlist. The moves mandate
                # says so; enforce it deterministically rather than trusting
                # two LLMs in a row (same stance as the CORE HOLD filter).
                log.info(
                    "report #%s: dropped buy call on unlisted %s",
                    report.id,
                    c["ticker"],
                )
                continue
            ref_price = _price_on_or_before(closes, c["ticker"], _basis_day(when))
            ccy: str | None = None
            if c["size"] and _AMOUNT.search(c["size"]):
                # In the name's own currency before it folds or stores, so a
                # re-affirmation restating "~$100" on a EUR name does not
                # put the dollar figure back on the row.
                ccy = display_currency(c["ticker"])
                sized = size_in_currency(c["size"], ccy, _basis_day(when))
                if sized != c["size"]:
                    log.info(
                        "report #%s: %s sized %r, restated in %s as %r",
                        report.id, c["ticker"], c["size"], ccy, sized,
                    )
                    c["size"] = sized
            standing = standing_call(c["ticker"])
            waits_for = c.get("waits_for")
            if (
                standing is not None
                and waits_for is not None
                and _side(standing.action) == _side(c["action"])
                and _done_before(db, standing, day, txs, waits_for)
            ):
                # The investor already acted, and the line asks for a trade
                # after a date still ahead of that one: the second half of a
                # staged buy is a call of its own. Folded into the done row it
                # read "followed" and never reached the Today table.
                standing = None
            investor = []
            if c["level"] is not None:
                price = in_main_unit(c["ticker"], ref_price) or known_price(db, c["ticker"])
                investor = _investor_ranges(db, c["ticker"], standing, price)
            level = _validated_level(c["ticker"], c["level"], ref_price, investor=investor)
            if (
                standing is not None
                and _side(standing.action) == _side(c["action"])
                and _decline_stands(db, standing, day, txs)
            ):
                # The investor declined this very call. The lenses are told
                # so and asked not to restate it; enforce it here too (two
                # LLMs in a row, as with every other guard): without new
                # evidence since the decline the line stores nothing — no
                # fold, no new row, the decision stands. With new evidence
                # the case has changed, so a FRESH row opens for a fresh
                # decision; the declined row keeps its own record.
                evidence = new_evidence_since(
                    db, standing, local_date_of_utc(standing.declined_at), day
                )
                if evidence is None:
                    log.info(
                        "report #%s: %s re-pitched on %s, declined %s (%r) — no new "
                        "evidence since, stored nothing",
                        report.id,
                        c["action"],
                        c["ticker"],
                        local_date_of_utc(standing.declined_at).isoformat(),
                        standing.declined_reason,
                    )
                    continue
                log.info(
                    "report #%s: %s re-pitched on %s after the investor declined it — "
                    "new evidence (%s), opening a fresh row",
                    report.id,
                    c["action"],
                    c["ticker"],
                    evidence,
                )
                standing = None
            if standing is not None and _side(standing.action) == _side(c["action"]):
                # Re-affirmation: same opinion restated (or escalated
                # trim<->exit) — the row keeps its anchor date and price,
                # the wording moves to the latest report's. Size, horizon,
                # level, rationale and name are adopt-if-present only:
                # extraction is noisy, and a pass that misses the size, the
                # date, the anchor, the why or the name must not erase a
                # known one — the standing value stands until a fold states
                # a new one (or the event passes).
                standing.action = c["action"]
                before = _waits(standing)
                if waits_for is not None and (before is None or before[0] != waits_for):
                    # From "toward 40.00 by Dec 1" to "after the Dec 10 print"
                    # is a new setup: the old price and deadline go unless the
                    # line states them again.
                    standing.level = None
                    standing.horizon_date = None
                if c["size"]:
                    standing.size_hint = c["size"]
                if c["rationale"]:
                    standing.rationale = c["rationale"]
                moved = level is not None and (
                    standing.level is None or abs(level - standing.level) > 1e-9
                )
                if horizon is not None:
                    standing.horizon_date = horizon
                elif moved and standing.horizon_date is not None:
                    # A re-anchored setup is a new setup (2026-09-16): the
                    # deadline that belonged to the old level does not carry
                    # over unless the line restates it — a row kept "today"
                    # from its 96.80 line after the desk moved to the
                    # investor's zone and would have expired on the wrong
                    # anchor.
                    standing.horizon_date = None
                if level is not None:
                    standing.level = level
                elif c.get("at_market"):
                    standing.level = None  # the line says so in words
                if c["name"]:
                    standing.name = c["name"]
                elif not standing.name:
                    # Pre-0019 rows carry NULL — a re-affirmation is the
                    # organic moment to fill one (no backfill by design).
                    standing.name = _resolve_name(db, c["ticker"])
                # Affirmations count DAYS, not reports (2026-09-06 review
                # E6): the lens can run six times a day, and "×42" in 24
                # days read as conviction while measuring press frequency.
                prev_day = local_date_of_utc(standing.last_affirmed_at or standing.created_at)
                if local_date_of_utc(when) != prev_day:
                    standing.times_affirmed = (standing.times_affirmed or 1) + 1
                standing.last_affirmed_at = when
                continue
            if standing is not None:
                # Opposite side: the adviser withdrew the standing call.
                standing.reversed_at = when
            opened[c["ticker"]] = AdviceCall(
                report_id=report.id,
                kind=report.kind,
                created_at=when,
                ticker=c["ticker"],
                name=_resolve_name(db, c["ticker"], c["name"]),
                action=c["action"],
                size_hint=c["size"],
                rationale=c["rationale"],
                horizon_date=horizon,
                level=level,
                last_affirmed_at=when,
                times_affirmed=1,
                price_at_call=ref_price,
                currency=ccy or display_currency(c["ticker"]),
            )
            db.add(opened[c["ticker"]])
            new_calls += 1
    report.calls_extracted_at = datetime.now(timezone.utc)
    db.commit()
    return new_calls


def remaining_unextracted(db: Session) -> int:
    return len(
        db.scalars(
            select(AdvisorReport.id).where(AdvisorReport.calls_extracted_at.is_(None))
        ).all()
    )


def delete_for_report(db: Session, report_id: int) -> None:
    """Take a deleted report's calls with it (no FK cascade in SQLite here),
    and each call's anchor-level alert with the call."""
    for call in db.scalars(
        select(AdviceCall).where(AdviceCall.report_id == report_id)
    ):
        alert_engine.disarm_call(db, call.id)
        db.delete(call)


def revert_stamps_for_report(db: Session, report: AdvisorReport) -> None:
    """A deleted report's stand-downs and reversals go with it.

    Both retirement stamps are written as the stamping report's own
    ``created_at`` (see the extraction pass), so timestamp equality IS the
    provenance — nulling the match re-opens exactly the calls this report
    retired, nothing else. Without this, deleting a report leaves its
    retirements as ghosts: as on 2026-08-06, where a deleted
    hold report kept a ×8 exit call stood down, so the next report's
    re-affirmation minted a duplicate call with a reset anchor.

    Affirmation folds are deliberately NOT unwound: a fold overwrites the
    prior wording/count in place (no history to restore from), and an extra
    affirmation retires nothing — it cannot fragment the record the way a
    ghost stamp does.
    """
    when = report.created_at
    for call in db.scalars(
        select(AdviceCall).where(AdviceCall.superseded_at == when)
    ):
        call.superseded_at = None
    for call in db.scalars(
        select(AdviceCall).where(AdviceCall.reversed_at == when)
    ):
        call.reversed_at = None
    # …and the dispute answers it gave (WP5b): the question re-opens for
    # the next Moves report, the investor's words stay.
    for call in db.scalars(
        select(AdviceCall).where(AdviceCall.dispute_answered_report_id == report.id)
    ):
        call.dispute_answer = ""
        call.dispute_answered_report_id = None
        call.dispute_answered_at = None


def delete_call(db: Session, call_id: int) -> bool:
    """Delete one standing call; returns False when it doesn't exist.

    The escape hatch for rows born of a bug (the 2026-08-05 SYY buy predated
    the unlisted-buy guard), deliberately API-only: the scorecard is a track
    record, and pruning it should stay a rare, explicit act — not a button
    next to every uncomfortable verdict."""
    call = db.get(AdviceCall, call_id)
    if call is None:
        return False
    alert_engine.disarm_call(db, call_id)
    db.delete(call)
    db.commit()
    return True


# ---------- the investor's answer: declined, with a reason (2026-09-06 review WP5, D3) ----------
#
# "Ignored" could not be told from "forgot" or "declined" because the app
# never asked (U10): MRK sat open and unexecuted for ten days while the lens
# re-argued the case daily. Declining is a stored decision on the row; the
# cost or benefit of it keeps accruing in its own bucket, the lenses read
# the reason in the digest, and a re-pitch is discarded at extraction until
# new evidence arrives (M10).

# What counts as NEW EVIDENCE on a declined call, all DB-local: a stored
# close move of at least this much since the decline day, an accepted
# sentiment flip, an earnings date passed, or the anchor level offered.
# Newly stored articles or briefs are deliberately not evidence — every One
# Button press produces those, so they would reopen every decline daily.
EVIDENCE_MOVE_PCT = 10.0


def new_evidence_since(
    db: Session, call: AdviceCall, since: date, until: date | None = None
) -> str | None:
    """A short, dated reason the case on ``call`` has changed since the
    investor declined it on ``since`` — or None when nothing the tracker
    can see has. Read by the extraction guard (re-pitch allowed?) and the
    digest (the lens is told the same fact), so the two never disagree.
    ``call`` is the stored row, whose level is in the unit of the stored
    bars; a scored one has it in the currency the app shows."""
    until = until or date.today()
    if until <= since:
        return None
    reasons: list[str] = []
    basis = min(_basis_day(call.created_at), since)
    bars = db.execute(
        select(PriceBar.date, PriceBar.close, PriceBar.low, PriceBar.high)
        .where(
            PriceBar.ticker == call.ticker,
            PriceBar.date >= basis - timedelta(days=CLOSES_LOOKBACK_DAYS),
            PriceBar.date <= until,
        )
        .order_by(PriceBar.date)
    ).all()
    base = next((b for b in reversed(bars) if b.date <= since), None)
    latest = bars[-1] if bars else None
    if base is not None and latest is not None and latest.date > base.date and base.close:
        pct = (latest.close / base.close - 1) * 100
        if abs(pct) >= EVIDENCE_MOVE_PCT:
            reasons.append(
                f"price {pct:+.1f}% since the decline (close {latest.date.isoformat()})"
            )
    if call.level is not None:

        def offered(items: list) -> bool:
            if call.action in BUY_SIDE:
                return any((b.low if b.low is not None else b.close) <= call.level for b in items)
            return any((b.high if b.high is not None else b.close) >= call.level for b in items)

        # News only when the investor had not said no to it already: an anchor
        # on offer between the call's basis close and the decline was part of
        # what they declined.
        from_day = max((b.date for b in bars if b.date <= basis), default=basis)
        before = [b for b in bars if from_day <= b.date <= since]
        if offered([b for b in bars if b.date > since]) and not offered(before):
            reasons.append(f"the anchor level {shown_level(call):,.2f} was offered")
    flips = [
        f
        for f in news.snapshot_flips(
            db, [call.ticker], days=max((date.today() - since).days, 0) + 1
        )
        if since < f["date"] <= until
    ]
    if flips:
        f = flips[0]
        reasons.append(
            f"sentiment flipped {f['from_label']} -> {f['to_label']} ({f['date'].isoformat()})"
        )
    from app.services import earnings  # late import: earnings -> settings router

    events = earnings.cache(db).get("events") or {}
    dates = events.get(call.ticker.upper(), []) if isinstance(events, dict) else []
    passed = sorted(
        d for d in dates if isinstance(d, str) and since.isoformat() < d <= until.isoformat()
    )
    if passed:
        reasons.append(f"earnings reported {passed[0]}")
    return "; ".join(reasons) if reasons else None


def decline_call(db: Session, call_id: int, reason: str) -> AdviceCall:
    """Record the investor's no on a call. Refused (ValueError) when the
    trade log or the order book already says they acted — acting is
    acting, and a resting order must be cancelled before the call can be
    declined. The call's anchor alert goes with it. Commits."""
    call = db.get(AdviceCall, call_id)
    if call is None:
        raise LookupError(f"No call with id {call_id}")
    if call.action not in ACTIONS:
        raise ValueError("Only buy / trim / exit calls can be declined")
    txs = list(db.scalars(select(Transaction).order_by(Transaction.date)).all())
    orders = list(
        db.scalars(select(OpenOrder).where(OpenOrder.status.in_(("open", "filled"))))
    )
    followed = _followed(call, txs, orders)
    if followed in ("yes", "partial"):
        raise ValueError("The trade log says this call was acted on — it can't be declined")
    if followed == "order":
        raise ValueError("An order rests behind this call — cancel it first, then decline")
    if call.reversed_at is not None:
        raise ValueError("The adviser already withdrew this call")
    call.declined_at = datetime.now(timezone.utc)
    call.declined_reason = " ".join(reason.split())[:300]
    alert_engine.disarm_call(db, call_id)
    db.commit()
    db.refresh(call)
    return call


def reconsider_call(db: Session, call_id: int) -> AdviceCall:
    """Clear a decline — the call stands again (and its anchor alert comes
    back on the next sync). Commits."""
    call = db.get(AdviceCall, call_id)
    if call is None:
        raise LookupError(f"No call with id {call_id}")
    call.declined_at = None
    call.declined_reason = ""
    db.commit()
    db.refresh(call)
    return call


def dispute_call(db: Session, call_id: int, text: str) -> AdviceCall:
    """Record the investor's dispute on a standing call (WP5b): a flag on
    the row, never a status — the call stays open and keeps scoring. A new
    dispute clears any previous answer (a re-dispute re-opens the
    question). Refused (ValueError) unless the call is OPEN as the record
    reads it now: a followed, declined, lapsed, stood-down, reversed or
    expired call has nothing left to answer. Commits."""
    call = db.get(AdviceCall, call_id)
    if call is None:
        raise LookupError(f"No call with id {call_id}")
    status = next((j.status for c, j in judged_offline(db) if c.id == call_id), None)
    if status != "open":
        raise ValueError(
            f"Only an open call can be disputed — this one reads {status or 'unknown'}"
        )
    call.disputed_at = datetime.now(timezone.utc)
    call.dispute = " ".join(text.split())[:DISPUTE_MAX_CHARS]
    call.dispute_answer = ""
    call.dispute_answered_report_id = None
    call.dispute_answered_at = None
    db.commit()
    db.refresh(call)
    return call


def withdraw_dispute(db: Session, call_id: int) -> AdviceCall:
    """Withdraw a dispute: the flag comes off the row (the digest stops
    demanding an answer). A landed answer stays on the record with the
    words it answered; an unanswered dispute is cleared whole. Commits."""
    call = db.get(AdviceCall, call_id)
    if call is None:
        raise LookupError(f"No call with id {call_id}")
    call.disputed_at = None
    if call.dispute_answered_at is None:
        call.dispute = ""
    db.commit()
    db.refresh(call)
    return call


# ---------- scoring (computed on read, never stored) ----------


def _answers(order: OpenOrder, call: AdviceCall) -> bool:
    """The order is the investor acting on this call: its ticker and side, and
    either placed inside the follow window or recorded for this very call (the
    Placed button), whatever the day, like a linked fill (_linked)."""
    if order.ticker != call.ticker or order.side != ("BUY" if call.action == "buy" else "SELL"):
        return False
    if order.advice_call_id is not None and call.id is not None and order.advice_call_id == call.id:
        return True
    return _call_day(call) <= order.placed_at <= _follow_end(call)


def _order_backed(call: AdviceCall, orders: list[OpenOrder]) -> bool:
    """Is a RESTING broker order standing behind this call (_answers)? Only
    status "open" counts here: a filled order shows up as its transaction (or
    via _filled_order when the fill landed after the window), and a cancelled
    one is withdrawn intent, not action."""
    return any(o.status == "open" and _answers(o, call) for o in orders)


def _filled_order(call: AdviceCall, orders: list[OpenOrder]) -> OpenOrder | None:
    """A FILLED broker order that answers the call: following that outlived
    the window. A limit can rest past the window's end and fill weeks later;
    the commitment was made in time, only the market's fill came late, and
    without this the call would flip from "order resting" to IGNORED the
    moment it finally executed."""
    return next((o for o in orders if o.status == "filled" and _answers(o, call)), None)


def _fill_day(order: OpenOrder, rows: list[Transaction]) -> date | None:
    """The day a filled order executed: its linked transaction's trade date,
    falling back to the day it was marked filled."""
    if order.filled_transaction_id is not None:
        for t in rows:
            if t.id == order.filled_transaction_id:
                return t.date
    return local_date_of_utc(order.resolved_at)


def _linked(tx: Transaction, call: AdviceCall) -> bool:
    """The transaction names this call (the Filled button, 2026-09-10). Both
    ids must be real: an unsaved call and an unlinked trade are both None
    and must not read as a match."""
    link = getattr(tx, "advice_call_id", None)
    return link is not None and call.id is not None and link == call.id


def _followed(
    call: AdviceCall, txs: list[Transaction], orders: list[OpenOrder] = ()
) -> str:
    """Did the investor act on the call within the follow window (14 days,
    but never past a stated event)? "partial" = acted, but not the called
    shape (e.g. exit call, only trimmed). "order" = no fill yet, but a
    resting broker order stands behind the call — judgment suspended: the
    row joins neither the followed nor the ignored headline bucket until
    the order fills (a transaction) or is cancelled (back to unacted). An
    order placed within the window that fills AFTER it still counts as
    followed — acting means committing in time, not the market's fill
    schedule. The trim/exit shape is judged on the days of the counted sales
    themselves (a late fill's day included), not at the window's end: a sale
    of everything after it read as partial, and so did an exit followed by a
    small re-buy (2026-12-22 review)."""
    start = _call_day(call)
    end = _follow_end(call)
    rows = [t for t in txs if t.ticker == call.ticker and t.type != TxType.DIVIDEND]
    # A fill the investor linked to this call (the Filled button, 2026-09-10)
    # counts whatever its calendar date: the click is the act, and a trade
    # dated the day before the report that caught up with it is still the
    # investor doing what the call says. Like the order link, explicit wins.
    in_window = [t for t in rows if start <= t.date <= end or _linked(t, call)]
    buys = [t for t in in_window if t.type == TxType.BUY]
    sells = [t for t in in_window if t.type == TxType.SELL]

    if call.action == "buy":
        if buys or _filled_order(call, orders) is not None:
            return "yes"
        return "order" if _order_backed(call, orders) else "no"
    if call.action in ("trim", "exit"):
        sold_on = sorted(t.date for t in sells)
        if not sells:
            filled = _filled_order(call, orders)
            if filled is None:
                return "order" if _order_backed(call, orders) else "no"
            sold_on = [_fill_day(filled, rows) or end]
        if call.action == "exit":
            # Done once any of the sales left nothing.
            return "yes" if any(_held_on(call.ticker, d, rows) <= 1e-9 for d in sold_on) else "partial"
        # A trim that emptied the position overshot.
        return "partial" if _held_on(call.ticker, sold_on[-1], rows) <= 1e-9 else "yes"
    return "no"


@dataclass
class Returns:
    """A call's judged moves plus the two dates that make them readable: the
    close they run from and the close they run to."""

    ret_now: float | None = None
    ret_90: float | None = None
    basis_date: date | None = None
    as_of: date | None = None


def _returns(
    closes: pd.DataFrame, ticker: str, created_at: datetime, end_day: date | None = None
) -> Returns:
    """The move since the call to the latest close, and the move over the
    first 90 days once that window has elapsed — both as percentages, both
    ratios within the ticker's own close series. The base is the last close
    on or before the call's basis day (``_basis_day``: the day before the
    call's local day — the same close ``price_at_call`` shows); a name with
    no close before the call falls back to its first close after it.
    `end_day` caps the judged window: a reversed call — or an event call
    past its horizon — is measured only while the advice stood. Both values
    need a close strictly AFTER the base close: a day-zero call is pending —
    not a 0.00% "miss"."""
    out = Returns()
    if closes.empty or ticker not in closes.columns:
        return out
    series = closes[ticker].dropna()
    if series.empty:
        return out
    basis = pd.Timestamp(_basis_day(created_at))
    before = series.loc[series.index <= basis]
    if not before.empty:
        base_idx = before.index[-1]
    else:
        after_basis = series.loc[series.index > basis]
        if after_basis.empty:
            return out
        base_idx = after_basis.index[0]
    base = float(series.loc[base_idx])
    if base <= 0:
        return out
    out.basis_date = base_idx.date()
    after = series.loc[series.index > base_idx]
    if end_day is not None:
        after = after.loc[after.index <= pd.Timestamp(end_day)]
    if after.empty:
        return out
    out.ret_now = (float(after.iloc[-1]) / base - 1) * 100
    out.as_of = after.index[-1].date()
    call_day = local_date_of_utc(created_at)
    target = pd.Timestamp(call_day + timedelta(days=RET_WINDOW_DAYS))
    window_complete = pd.Timestamp(date.today()) >= target and (
        end_day is None or pd.Timestamp(end_day) >= target
    )
    if window_complete:
        upto = after.loc[after.index <= target]
        if not upto.empty:
            out.ret_90 = (float(upto.iloc[-1]) / base - 1) * 100
    return out


def _hit(action: str, ret_90: float | None, ret_now: float | None) -> bool | None:
    """Direction-aware verdict on the call's primary window (90 days once
    elapsed, else to date). Sell-side calls are hits when the price FELL
    afterwards — that's the move the advice avoided."""
    basis = ret_90 if ret_90 is not None else ret_now
    if basis is None:
        return None
    return basis > 0 if action in BUY_SIDE else basis < 0


def _extracted_report_times(db: Session, kind: str) -> list[datetime]:
    """Ascending creation times of the kind's EXTRACTED reports — the
    silence stream _lapsed_on counts against. Unextracted reports never
    count: they haven't had their chance to re-affirm yet, and an undrained
    backfill must not lapse the whole book retroactively."""
    return list(
        db.scalars(
            select(AdvisorReport.created_at)
            .where(
                AdvisorReport.kind == kind,
                AdvisorReport.calls_extracted_at.is_not(None),
            )
            .order_by(AdvisorReport.created_at)
        )
    )


def _trading_days_after(start: date, end: date) -> int:
    """Weekdays strictly after ``start`` up to and including ``end``."""
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def _silent_since(call: AdviceCall, kind_reports: list[datetime]) -> date | None:
    """The date of the FIRST same-kind report that went silent on the call,
    once that silence has spanned LAPSE_SILENT_TRADING_DAYS trading days
    after the last affirmation (silent extracted reports reaching that far)
    — None while the lens is still restating the call, or fell quiet only
    just now. Silence is the one signal the record reads from what the lens
    did NOT say: _lapsed_on turns it into the lapse of an abandoned entry
    proposal, _open_call_at into the close of an executed call's folding."""
    anchor = call.last_affirmed_at or call.created_at
    silents = [dt for dt in kind_reports if dt > anchor]
    if not silents:
        return None
    days = _trading_days_after(local_date_of_utc(anchor), local_date_of_utc(silents[-1]))
    if days < LAPSE_SILENT_TRADING_DAYS:
        return None
    return local_date_of_utc(silents[0])


def _lapsed_on(
    call: AdviceCall, txs: list[Transaction], kind_reports: list[datetime]
) -> date | None:
    """The date an abandoned entry proposal LAPSED, or None (computed on
    read, never stored). Only an opposite-side call can reverse a standing
    call — but silence is a signal too: a buy proposal its own lens has
    stopped restating for LAPSE_SILENT_TRADING_DAYS trading days (silent
    extracted same-kind reports spanning that long after the last
    affirmation), while the investor never entered, is a pick the adviser
    itself walked away from. Judging it on the full 90-day drift polluted
    the ignored bucket with positions nobody stood behind (audit #3), so it
    lapses at the FIRST silent report's date and is judged only to there.
    Sell-side calls never lapse: they concern a held position, which keeps
    them live until acted on or reversed."""
    if call.action not in BUY_SIDE:
        return None
    lapse_day = _silent_since(call, kind_reports)
    if lapse_day is None:
        return None
    if _held_on(call.ticker, lapse_day, txs) > 1e-9:
        return None  # entered after all (if late) — not an abandoned pick
    return lapse_day


def _status(
    call: AdviceCall, followed: str, today: date, lapsed_on: date | None = None
) -> str:
    """The call's lifecycle bucket, derived on read: reversal and
    supersession are stored facts; followed, lapse and window expiry (90
    days, or the call's own stated event) are recomputed against the live
    trade log, the report stream and the calendar. A lapse outranks expiry
    — it happened first and says more."""
    if call.reversed_at is not None:
        return "reversed"
    if followed in ("yes", "partial"):
        return "followed"
    if call.declined_at is not None and followed == "no":
        # The investor's own decision, taken before the adviser walked away
        # or the window ran out — it owns the row's account either way.
        return "declined"
    if call.superseded_at is not None:
        return "superseded"
    if lapsed_on is not None:
        return "lapsed"
    if today >= _window_end(call):
        return "expired"
    return "open"


def _offered_from(call: AdviceCall) -> date:
    """The first day a price at the anchor is an offer: not before the date
    the call waits for."""
    waits = _waits(call)
    return max(_call_day(call), waits[1]) if waits is not None else _call_day(call)


def _level_offered(
    call: AdviceCall, bars: list[tuple[date, float | None, float | None, float]], until: date
) -> bool:
    """Did the market trade at the call's anchor between the call date and
    ``until``? Judged on stored daily ranges; a row without low/high
    (pre-0023 history, same-day quote captures) falls back to its close —
    deliberately conservative: a close through the level is proof, an
    intraday touch a close-only row can't see is missed."""
    if call.level is None:
        return False
    start = _offered_from(call)
    buys = _side(call.action) == "buy"
    for day, low, high, close in bars:
        if day < start or day > until:
            continue
        probe = (low if low is not None else close) if buys else (
            high if high is not None else close
        )
        if probe is None:
            continue
        if (buys and probe <= call.level) or (not buys and probe >= call.level):
            return True
    return False


def _level_gap(
    call: AdviceCall, bars: list[tuple[date, float | None, float | None, float]], until: date
) -> float | None:
    """How far the market stayed from an UNOFFERED anchor at its closest
    approach between the call date and ``until``, as a % of the level
    (positive: a buy's lows stayed that far above it, a sell's highs that
    far below). The "entry missed by 0.2%" detail of the resolution note.
    None without bars in the window."""
    if call.level is None or call.level <= 0:
        return None
    start = _offered_from(call)
    buys = _side(call.action) == "buy"
    probes = []
    for day, low, high, close in bars:
        if day < start or day > until:
            continue
        probe = (low if low is not None else close) if buys else (
            high if high is not None else close
        )
        if probe is not None:
            probes.append(probe)
    if not probes:
        return None
    nearest = min(probes) if buys else max(probes)
    gap = (nearest - call.level) if buys else (call.level - nearest)
    return max(gap, 0.0) / call.level * 100


def _aligned(row: AdviceCallOut) -> float | None:
    """The call's return with its direction folded in: what following it
    was (or would have been) worth. A sell-side call's avoided fall counts
    positive."""
    basis = row.ret_90_pct if row.ret_90_pct is not None else row.ret_now_pct
    if basis is None:
        return None
    return basis if row.action in BUY_SIDE else -basis


def _avg(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


@dataclass
class Judgment:
    """A call's lifecycle as the trade log, the order book and the report
    stream tell it — no prices anywhere: followed (yes / partial / no /
    order), the day an entry proposal lapsed, the status bucket and the
    act-by date (the last day a trade still counts as following)."""

    followed: str
    lapsed_on: date | None
    status: str
    act_by: date
    # The day the investor acted (first in-window trade on the call's side,
    # a filled order's fill day, a resting order's placing day); None while
    # unacted. The resolution note and the Monday recap date follows by it.
    acted_on: date | None = None
    # The broker order behind the call (resting, or filled after being
    # placed in the window) — the Filled button links its transaction to
    # exactly this one. None when no order answers the call.
    order_id: int | None = None


def _backing_order(call: AdviceCall, orders: list[OpenOrder]) -> OpenOrder | None:
    """The order standing behind the call by the same evidence _followed
    reads (_answers): the earliest resting one, else a filled one."""
    resting = sorted(
        (o for o in orders if o.status == "open" and _answers(o, call)),
        key=lambda o: (o.placed_at, o.id),
    )
    if resting:
        return resting[0]
    return _filled_order(call, orders)


def _acted_on(
    call: AdviceCall, txs: list[Transaction], orders: list[OpenOrder], followed: str
) -> date | None:
    """When the investor acted on the call, by the same evidence _followed
    reads: the earliest counted trade on the call's side, else the fill
    day of an order that answers it, else — for a call answered by a
    RESTING order — the day that order was placed. None when unacted."""
    if followed == "no":
        return None
    start = _call_day(call)
    end = _follow_end(call)
    want_tx = TxType.BUY if call.action == "buy" else TxType.SELL
    trades = sorted(
        t.date
        for t in txs
        if t.ticker == call.ticker
        and t.type == want_tx
        and (start <= t.date <= end or _linked(t, call))
    )
    if trades:
        return trades[0]
    filled = _filled_order(call, orders)
    if filled is not None:
        rows = [t for t in txs if t.ticker == call.ticker]
        return _fill_day(filled, rows) or filled.placed_at
    backing = _backing_order(call, orders)
    return backing.placed_at if backing is not None else None


def _judge(
    call: AdviceCall,
    txs: list[Transaction],
    orders: list[OpenOrder],
    kind_reports: list[datetime],
    today: date,
) -> Judgment:
    followed = _followed(call, txs, orders)
    acted = followed in ("yes", "partial")
    # A trade inside the follow window voids a lapse or a stand-down: the
    # investor acted on the call, so it is judged on its real path, not
    # capped at the day the lens went quiet BEFORE the trade (the followed
    # headline was systematically understated). A decline is terminal the
    # same way: a declined proposal does not lapse.
    declined = call.declined_at is not None and followed == "no"
    lapsed_on = None if (acted or declined) else _lapsed_on(call, txs, kind_reports)
    backing = _backing_order(call, orders) if followed != "no" else None
    return Judgment(
        followed=followed,
        lapsed_on=lapsed_on,
        status=_status(call, followed, today, lapsed_on),
        act_by=_follow_end(call),
        acted_on=_acted_on(call, txs, orders, followed),
        order_id=backing.id if backing is not None else None,
    )


def judged_offline(db: Session) -> list[tuple[AdviceCall, Judgment]]:
    """Every commitment row (newest first) with its lifecycle judgment,
    from the trade log, the order book and the report stream alone — no
    price store, no network — so a page that must render instantly (the
    Calendar) shows the same open / followed / lapsed states the scorecard
    does. scorecard() layers the priced fields onto these very judgments:
    one registry, however many surfaces render it (2026-09-06 review, U2).
    Rows whose action predates the commitments-only rules (a not-yet-wiped
    v1 table) are skipped rather than mis-scored."""
    calls = [
        c
        for c in db.scalars(
            select(AdviceCall).order_by(
                AdviceCall.created_at.desc(), AdviceCall.id.desc()
            )
        ).all()
        if c.action in ACTIONS
    ]
    if not calls:
        return []
    txs = list(db.scalars(select(Transaction).order_by(Transaction.date)).all())
    # Open AND filled: an open order suspends judgment ("order"), while a
    # filled one placed in-window counts as followed even when the fill
    # itself landed after the window. Cancelled stays out — withdrawn intent.
    orders = list(
        db.scalars(select(OpenOrder).where(OpenOrder.status.in_(("open", "filled"))))
    )
    today = date.today()
    # The silence streams for the lapse check, one query per lens present.
    report_times = {
        k: _extracted_report_times(db, k) for k in sorted({c.kind for c in calls})
    }
    return [(c, _judge(c, txs, orders, report_times[c.kind], today)) for c in calls]


def scorecard(
    db: Session,
) -> tuple[list[AdviceCallOut], list[ScorecardKindSummary], ScorecardOverall | None]:
    """Every standing call (newest first) scored against the trade log and
    the price store, plus the per-lens rollup and the overall track record.
    The lifecycle states come from judged_offline; this adds what the price
    store says (returns, hit, benchmark excess, was the anchor offered)."""
    judged = judged_offline(db)
    if not judged:
        return [], [], None
    calls = [c for c, _ in judged]

    from app.services.advisor import _benchmark, last_report  # late import: advisor calls back into this module

    # The review desk's latest verdicts (WP4, U11): a badge on each open
    # call the latest review had in front of it — agree / dispute — read
    # from that report's bottom line, never stored.
    review = last_report(db, "review")
    verdicts = parse_review_verdicts(review.content) if review is not None else {}
    review_at = _naive_dt(review.created_at) if review is not None else None

    earliest = min(_call_day(c) for c in calls)
    # The benchmark rides the same closes fetch — one extra column, no extra
    # round trip — so every call can be judged against just-hold-the-market
    # over its exact window (audit #6).
    bench = _benchmark(db)
    closes = market_data.get_close_series(
        sorted({c.ticker for c in calls} | {bench}),
        (earliest - timedelta(days=CLOSES_LOOKBACK_DAYS)).isoformat(),
    )

    today = date.today()
    # Daily ranges for the was-the-level-offered check — the closes fetch
    # above just refreshed these same tickers' store rows.
    level_tickers = sorted({c.ticker for c in calls if c.level is not None})
    bars_by_ticker: dict[str, list[tuple[date, float | None, float | None, float]]] = {}
    if level_tickers:
        for t, d, lo, hi, cl in db.execute(
            select(PriceBar.ticker, PriceBar.date, PriceBar.low, PriceBar.high, PriceBar.close)
            .where(PriceBar.ticker.in_(level_tickers), PriceBar.date >= earliest)
            .order_by(PriceBar.date)
        ):
            bars_by_ticker.setdefault(t, []).append((d, lo, hi, cl))
    out: list[AdviceCallOut] = []
    followed_bucket: list[AdviceCallOut] = []
    ignored_bucket: list[AdviceCallOut] = []
    never_offered_bucket: list[AdviceCallOut] = []
    as_of_latest: date | None = None
    for c, judgment in judged:
        followed = judgment.followed
        acted = followed in ("yes", "partial")
        lapsed_on = judgment.lapsed_on
        # An event call's judged move ends at its window (the event + buffer,
        # 90d at most); a reversal, a supersession or a lapse ends it earlier
        # still. A plain 90-day call keeps the uncapped to-date fallback for
        # sparse close series.
        caps = [
            d
            for d in (
                local_date_of_utc(c.reversed_at),
                local_date_of_utc(c.superseded_at) if not acted else None,
                _window_end(c) if c.horizon_date is not None else None,
                lapsed_on,
            )
            if d is not None
        ]
        cap = min(caps) if caps else None
        judged = _returns(closes, c.ticker, c.created_at, cap)
        ret_now, ret_90 = judged.ret_now, judged.ret_90
        # The benchmark over the SAME window and cap; excess is the call's
        # move minus the market's, and _hit reads excess with the same
        # direction rules (a sell-side call "hits" when the position went on
        # to LAG the benchmark the freed capital would have earned).
        bench_judged = _returns(closes, bench, c.created_at, cap)
        bench_now, bench_90 = bench_judged.ret_now, bench_judged.ret_90
        row = AdviceCallOut.model_validate(c)
        # The one place the record turns from the quote's unit into the
        # currency it is labelled with: every page, the digest and the shadow
        # book read these rows. The checks below read the stored call.
        row.price_at_call = in_main_unit(c.ticker, c.price_at_call)
        row.level = shown_level(c)
        row.last_affirmed_at = c.last_affirmed_at or c.created_at
        row.followed = followed
        row.ret_now_pct = ret_now
        row.ret_90_pct = ret_90
        row.basis_date = judged.basis_date
        row.as_of = judged.as_of
        row.act_by = judgment.act_by
        row.funding = funding_of(c.rationale)
        row.terms, row.reason = split_reason(c.rationale)
        row.conditional = is_conditional(c.rationale)
        row.horizon_date = _deadline(c)
        waits = _waits(c)
        if waits is not None:
            row.waits_for, row.act_from = waits
        if judged.as_of is not None and (as_of_latest is None or judged.as_of > as_of_latest):
            as_of_latest = judged.as_of
        row.hit = _hit(c.action, ret_90, ret_now)
        row.excess_now_pct = (
            ret_now - bench_now
            if ret_now is not None and bench_now is not None
            else None
        )
        row.excess_90_pct = (
            ret_90 - bench_90 if ret_90 is not None and bench_90 is not None else None
        )
        row.hit_excess = _hit(c.action, row.excess_90_pct, row.excess_now_pct)
        row.lapsed_on = lapsed_on
        row.status = judgment.status
        row.acted_on = judgment.acted_on
        row.order_id = judgment.order_id
        row.aligned_pct = _aligned(row)
        if c.level is not None:
            until = min(today, _follow_end(c))
            bars = bars_by_ticker.get(c.ticker, [])
            row.level_offered = _level_offered(c, bars, until)
            if not row.level_offered:
                row.level_gap_pct = _level_gap(c, bars, until)
        row.outcome = _outcome(row, today)
        if (
            row.status == "open"
            and verdicts
            and review_at is not None
            and _naive_dt(c.created_at) <= review_at
            and c.ticker in verdicts
        ):
            row.review_verdict, row.review_verdict_text = verdicts[c.ticker]
            row.review_report_id = review.id
            row.reviewed_at = review.created_at
        out.append(row)
        if followed in ("yes", "partial"):
            followed_bucket.append(row)
        elif (
            followed != "order"
            and row.status not in ("lapsed", "superseded", "declined")
            and today > _follow_end(c)
        ):
            # "Ignored" means the follow window CLOSED without action — a
            # call still inside its window is pending a decision, and
            # counting it here would let half-formed situations dominate
            # the followed-vs-ignored headline. A LAPSED or SUPERSEDED
            # proposal is out too: the adviser walked away from it, the
            # investor didn't ignore it.
            # And a call with an order RESTING behind it is neither bucket:
            # the investor acted, the market just hasn't filled it — the
            # headline math would overstate either way.
            if row.level_offered is False:
                # The market never traded at the call's own anchor while
                # the follow window ran — the setup didn't trigger, and not
                # acting isn't ignoring. Own bucket, out of the aligned
                # averages; hit/returns stay graded from the call date, so
                # a level price never offered while the name ran away is
                # visible, not excused into silence.
                row.never_offered = True
                never_offered_bucket.append(row)
            else:
                ignored_bucket.append(row)

    # Display nicety for rows still unnamed (pre-0019 calls waiting on their
    # organic fold-time fill): borrow the discovery pool's name in memory.
    # Reads never write rows and never touch the network, so the pool is as
    # far as this goes — the response rows are patched, the ORM rows aren't.
    unnamed = {r.ticker for r in out if not r.name}
    if unnamed:
        pool = {
            str(t).upper(): n
            for t, n in db.execute(
                select(Candidate.ticker, Candidate.name).where(
                    func.upper(Candidate.ticker).in_(unnamed), Candidate.name != ""
                )
            )
        }
        for r in out:
            if not r.name:
                r.name = _clean_name(pool.get(r.ticker, "")) or None

    # What the answering report did with each disputed call — from the
    # record (its stamps and the call diff), never from the answer's words.
    answered = [r for r in out if r.dispute_answered_report_id is not None]
    if answered:
        outcomes = _dispute_outcomes(db, answered)
        for r in answered:
            r.dispute_outcome = outcomes.get(r.id, "kept")

    summaries: list[ScorecardKindSummary] = []
    for kind in sorted({r.kind for r in out}):
        rows = [r for r in out if r.kind == kind]
        followed_rows = [r for r in rows if r.followed in ("yes", "partial")]
        buy_rows = [r for r in rows if r.action in BUY_SIDE]
        sell_rows = [r for r in rows if r.action in SELL_SIDE]

        def _judge(items: list[AdviceCallOut]) -> tuple[int, int, float | None]:
            """(scored, hits, hit rate) — the rate's denominator is the
            SCORED calls only; pending/unpriced ones don't count against it."""
            scored = [r for r in items if r.hit is not None]
            hits = sum(1 for r in scored if r.hit)
            rate = hits / len(scored) * 100 if scored else None
            return len(scored), hits, rate

        def _avg_ret(items: list[AdviceCallOut]) -> float | None:
            return _avg(
                [
                    r.ret_90_pct if r.ret_90_pct is not None else r.ret_now_pct
                    for r in items
                ]
            )

        buy_scored, buy_hits, buy_rate = _judge(buy_rows)
        sell_scored, sell_hits, sell_rate = _judge(sell_rows)
        summaries.append(
            ScorecardKindSummary(
                kind=kind,
                calls=len(rows),
                followed_pct=len(followed_rows) / len(rows) * 100 if rows else None,
                buy_calls=len(buy_rows),
                sell_calls=len(sell_rows),
                buy_scored=buy_scored,
                sell_scored=sell_scored,
                buy_hits=buy_hits,
                sell_hits=sell_hits,
                buy_hit_rate=buy_rate,
                sell_hit_rate=sell_rate,
                avg_buy_ret_pct=_avg_ret(buy_rows),
                avg_sell_ret_pct=_avg_ret(sell_rows),
            )
        )

    # The resolution notes read the finished rows (status, buckets, prices).
    for r in out:
        r.note = _note(r, today)

    # "Not acting has cost": every unacted call whose setup triggered — a
    # superset of the ignored bucket that also holds the calls still inside
    # their window, because the cost of leaving an exit unexecuted accrues
    # from the call day, not from the day the window closes (review U4).
    not_acting_bucket = [r for r in out if r.outcome == "unacted"]
    # Declined with a reason: the investor's decisions, on their own account.
    declined_bucket = [r for r in out if r.outcome == "declined"]

    def _since(items: list[AdviceCallOut]) -> date | None:
        return min((local_date_of_utc(r.created_at) for r in items), default=None)

    scored = [r for r in out if r.hit is not None]
    scored_excess = [r for r in out if r.hit_excess is not None]
    overall = ScorecardOverall(
        calls=len(out),
        open_calls=sum(1 for r in out if r.status == "open"),
        followed_calls=len(followed_bucket),
        ignored_calls=len(ignored_bucket),
        scored=len(scored),
        hits=sum(1 for r in scored if r.hit),
        hit_rate=(
            sum(1 for r in scored if r.hit) / len(scored) * 100 if scored else None
        ),
        followed_avg_aligned_pct=_avg([_aligned(r) for r in followed_bucket]),
        ignored_avg_aligned_pct=_avg([_aligned(r) for r in ignored_bucket]),
        lapsed_calls=sum(1 for r in out if r.status == "lapsed"),
        superseded_calls=sum(1 for r in out if r.status == "superseded"),
        never_offered_calls=len(never_offered_bucket),
        benchmark=bench,
        as_of=as_of_latest,
        scored_excess=len(scored_excess),
        hits_excess=sum(1 for r in scored_excess if r.hit_excess),
        hit_rate_excess=(
            sum(1 for r in scored_excess if r.hit_excess) / len(scored_excess) * 100
            if scored_excess
            else None
        ),
        record_since=_since(out),
        acting_since=_since(followed_bucket),
        not_acting_calls=len(not_acting_bucket),
        not_acting_open_calls=sum(1 for r in not_acting_bucket if r.status == "open"),
        not_acting_avg_aligned_pct=_avg([r.aligned_pct for r in not_acting_bucket]),
        not_acting_since=_since(not_acting_bucket),
        declined_calls=len(declined_bucket),
        declined_avg_aligned_pct=_avg([r.aligned_pct for r in declined_bucket]),
        declined_since=_since(declined_bucket),
        disputes_raised=sum(
            1 for r in out if r.disputed_at is not None or r.dispute_answered_at is not None
        ),
        disputes_answered=len(answered),
        disputes_changed=sum(
            1 for r in answered if r.dispute_outcome in DISPUTE_CHANGED_OUTCOMES
        ),
    )
    return out, summaries, overall


# ---------- one build of the scored record per burst (2026-11-14 review C8) ----------
#
# The Advisor page asks /scorecard, /today, /recap and /shadow at once, and
# each used to rebuild the whole scored record. shared_scorecard() lets a
# burst share ONE build, kept SHARED_SCORECARD_TTL_SECONDS at most. Verdicts
# stay computed on read and nothing is stored in the database: the build is
# scorecard() itself, held in memory.
#
# The key is (database, write generation, local day). The write generation
# (database.write_generation) moves after every transaction that wrote
# anything: a decline or its withdrawal, a dispute or its answer, a note, a
# trade, an order or its status, a deleted call, a price bar written or
# rewritten, a setting. It moves once the write has committed, before the
# writing request answers, so a read that follows a write always gets a
# fresh build. The local day covers what changes with the calendar alone
# (follow windows closing, "today" in the lapse and act-by checks). The
# 15 seconds bound anything else that moves under a build without a write
# (another process writing the file), and are a ceiling, not a promise.
#
# The shared build holds plain response models (every field a scalar), no
# ORM row, and every caller gets its own copy, so no endpoint can change
# what another one reads. Live quotes are not part of it: /today asks for
# them per request.

SHARED_SCORECARD_TTL_SECONDS = 15.0
_clock = time.monotonic  # patched by tests
_shared_guard = threading.Lock()  # guards _shared
_shared_build = threading.Lock()  # one build at a time: a burst waits for it
# (key, monotonic time the build started, (rows, summaries, overall))
_shared: tuple[tuple, float, tuple] | None = None

ScorecardResult = tuple[
    list[AdviceCallOut], list[ScorecardKindSummary], ScorecardOverall | None
]


def _shared_key(db: Session) -> tuple:
    # id(bind): tests run several databases in one process.
    return (id(db.get_bind()), write_generation(), date.today())


def _shared_hit(key: tuple) -> ScorecardResult | None:
    with _shared_guard:
        if _shared and _shared[0] == key and _clock() - _shared[1] < SHARED_SCORECARD_TTL_SECONDS:
            return _shared[2]
    return None


def _copied(result: ScorecardResult) -> ScorecardResult:
    rows, summaries, overall = result
    return (
        [r.model_copy(deep=True) for r in rows],
        [s.model_copy(deep=True) for s in summaries],
        overall.model_copy(deep=True) if overall is not None else None,
    )


def forget_shared_scorecard() -> None:
    """Drop the shared build (tests start each case without one)."""
    global _shared
    with _shared_guard:
        _shared = None


def shared_scorecard(db: Session) -> ScorecardResult:
    """``scorecard(db)``, built once for a burst of reads and shared for at
    most SHARED_SCORECARD_TTL_SECONDS: the same rows, the same order, each
    caller its own copy. A read after any committed write, or on a new local
    day, builds afresh (see the block comment above)."""
    global _shared
    key = _shared_key(db)
    hit = _shared_hit(key)
    if hit is None:
        with _shared_build:
            # Another request may have built it while this one waited, and
            # a write may have landed meanwhile: look again with a new key.
            key = _shared_key(db)
            hit = _shared_hit(key)
            if hit is None:
                started, own_before = _clock(), own_writes()
                hit = scorecard(db)
                # The build's own writes (the price store saving a closes
                # delta it fetched) are in what it read: keep it under the
                # generation they led to. Anybody else's write during the
                # build may not be in it: keep the generation it started
                # from, and the next read builds afresh.
                generation = write_generation()
                if generation - key[1] == own_writes() - own_before:
                    key = (key[0], generation, key[2])
                with _shared_guard:
                    _shared = (key, started, hit)
    return _copied(hit)


# ---------- accountability: outcome, resolution notes, the Monday recap (2026-09-06 review WP3) ----------
#
# The scorecard answered "was the model right?" and never "did acting or
# not acting on it help me?" — an exit ignored for ten days while the price
# fell showed as a green ✓ (U4). Every row now says whose account it sits
# on (outcome), carries one dated sentence with its price basis (note), and
# the Monday recap reads those sentences back for the week. All computed on
# read from the stored facts, like every verdict — nothing new is stored.


def _outcome(row: AdviceCallOut, today: date) -> str:
    """Whose account the row sits on — see AdviceCallOut.outcome."""
    if row.followed in ("yes", "partial"):
        return "acted"
    if row.followed == "order":
        return "order"
    if row.status == "declined":
        return "declined"
    if row.status in ("lapsed", "superseded", "reversed"):
        return "withdrawn"
    if row.act_from is not None and today < row.act_from:
        return "waiting"
    if row.level is not None and row.level_offered is False:
        return "untriggered"
    return "unacted"


def _fmt_day(day: date | None) -> str:
    return f"{day.day} {day:%b}" if day is not None else "—"


def _fmt_pct(value: float | None) -> str:
    return f"{value:+.1f}%" if value is not None else "—"


def _basis_text(row: AdviceCallOut) -> str:
    """The price basis of a row's return, for the note: '(from 18.50, close
    25 Aug, to 4 Sep)' — the two closes every percentage on the row runs
    between (E4: a return with no dates cannot be checked against the tape)."""
    if row.as_of is None:
        return ""
    if row.price_at_call is not None and row.basis_date is not None:
        return (
            f" (from {row.price_at_call:,.2f}, close {_fmt_day(row.basis_date)},"
            f" to {_fmt_day(row.as_of)})"
        )
    if row.basis_date is not None:
        return f" (close {_fmt_day(row.basis_date)} to {_fmt_day(row.as_of)})"
    return f" (to {_fmt_day(row.as_of)})"


def _note(row: AdviceCallOut, today: date) -> str:
    """One dated sentence per call — how it stands or resolved and what that
    was worth to the investor, in the row's own numbers. The unacted
    sell-side case is the review's MRK row: 'Unexecuted · cost so far −7.9%'
    where the panel used to show a ✓."""
    ret = row.ret_90_pct if row.ret_90_pct is not None else row.ret_now_pct
    aligned = row.aligned_pct
    basis = _basis_text(row)
    sell = row.action in SELL_SIDE
    if row.outcome == "acted":
        how = "Followed" if row.followed == "yes" else "Followed in part"
        head = f"{how} {_fmt_day(row.acted_on)}" if row.acted_on else how
        if aligned is None:
            return f"{head} · no close since the call yet"
        return f"{head} · worth {_fmt_pct(aligned)} since the call{basis}"
    if row.outcome == "order":
        head = f"Order resting since {_fmt_day(row.acted_on)}" if row.acted_on else "Order resting"
        if aligned is None:
            return f"{head} · no close since the call yet"
        return f"{head} · {_fmt_pct(ret)} since the call so far{basis}"
    if row.outcome == "declined":
        # The decline's local day, as the Calendar and the digest show it.
        when = _fmt_day(local_date_of_utc(row.declined_at)) if row.declined_at else "—"
        head = f"Declined {when} — “{row.declined_reason}”"
        if aligned is None:
            return f"{head} · no close since the call yet"
        if aligned == 0:
            return f"{head} · flat since the call{basis}"
        verb = "cost" if aligned > 0 else "saved"
        return f"{head} · declining has {verb} {abs(aligned):.1f}% so far{basis}"
    if row.outcome == "withdrawn":
        if row.status == "lapsed":
            head = f"Lapsed {_fmt_day(row.lapsed_on)} — its lens stopped restating it"
        elif row.status == "superseded":
            head = f"Stood down {_fmt_day(local_date_of_utc(row.superseded_at))} by a hold"
        else:
            head = (
                f"Withdrawn {_fmt_day(local_date_of_utc(row.reversed_at))}"
                " — the adviser called the other way"
            )
        if ret is None:
            return f"{head} · no close while it stood"
        return f"{head} · {_fmt_pct(ret)} while it stood{basis}"
    if row.outcome == "waiting":
        head = f"Waits for {_fmt_day(row.waits_for)}"
        if ret is None:
            return f"{head} · no close since the call yet"
        return f"{head} · {_fmt_pct(ret)} since the call{basis}"
    if row.outcome == "untriggered":
        level = f"{row.level:,.2f}" if row.level is not None else "—"
        gap = f" (missed by {row.level_gap_pct:.1f}%)" if row.level_gap_pct is not None else ""
        closed = row.status != "open" or (row.act_by is not None and row.act_by < today)
        head = (
            f"Anchor {level} never offered while the window ran{gap}"
            if closed
            else f"Anchor {level} not offered yet{gap}"
        )
        if ret is None:
            return f"{head} · no close since the call yet"
        return f"{head} · {_fmt_pct(ret)} since the call{basis}"
    # unacted — open inside the window, window closed, or expired
    closed = row.status != "open" or (row.act_by is not None and row.act_by < today)
    head = "Unexecuted" if sell else "Not entered"
    if closed and row.act_by is not None:
        head += f" · window closed {_fmt_day(row.act_by)}"
    if ret is None:
        return f"{head} · no close since the call yet"
    if sell:
        # An avoided fall the investor didn't avoid: the raw move IS the cost.
        if ret < 0:
            return f"{head} · cost so far {_fmt_pct(ret)}{basis}"
        return f"{head} · up {_fmt_pct(ret)} since the call{basis}"
    if ret > 0:
        return f"{head} · missed {_fmt_pct(ret)} so far{basis}"
    return f"{head} · down {_fmt_pct(ret)} since the call{basis}"


def recap_week(day: date) -> tuple[date, date]:
    """The Monday..Sunday week the recap covers when read on ``day``: the
    most recent week whose Sunday has arrived — on a Sunday the week just
    ending (markets are closed, it is complete), on a Monday the week
    before, and the same week until the next Monday."""
    end = day - timedelta(days=(day.weekday() + 1) % 7)
    return end - timedelta(days=6), end


def week_of(day: date) -> tuple[date, date]:
    """The Monday..Sunday week containing ``day``."""
    end = day + timedelta(days=6 - day.weekday())
    return end - timedelta(days=6), end


_RECAP_EVENT_LABELS = {
    "opened": "opened",
    "followed": "followed",
    "order_placed": "order placed",
    "declined": "declined",
    "lapsed": "lapsed",
    "stood_down": "stood down",
    "reversed": "reversed",
    "window_closed": "window closed unacted",
    "expired": "judging window closed",
}
_RECAP_EVENT_ORDER = tuple(_RECAP_EVENT_LABELS)


def weekly_recap(db: Session, week: date | None = None) -> RecapResponse:
    """What happened to the calls over one week (M5: 'last week: 0 followed,
    2 lapsed, 1 stood down; net effect …') — every dated event of the week
    with the row's own note, then where the record stands: the accountability
    pair and the still-open book. ``week`` = any day of the wanted week;
    default = recap_week(today)."""
    today = date.today()
    start, end = week_of(week) if week is not None else recap_week(today)
    rows, _, overall = shared_scorecard(db)

    def in_week(day: date | None) -> bool:
        return day is not None and start <= day <= end

    items: list[RecapItem] = []
    for r in rows:
        events: list[tuple[str, date]] = []
        made = local_date_of_utc(r.created_at)
        if in_week(made):
            events.append(("opened", made))
        if r.outcome == "acted" and in_week(r.acted_on):
            events.append(("followed", r.acted_on))
        if r.outcome == "order" and in_week(r.acted_on):
            events.append(("order_placed", r.acted_on))
        if r.status == "declined" and in_week(local_date_of_utc(r.declined_at)):
            events.append(("declined", local_date_of_utc(r.declined_at)))
        if r.status == "lapsed" and in_week(r.lapsed_on):
            events.append(("lapsed", r.lapsed_on))
        if r.status == "superseded" and in_week(local_date_of_utc(r.superseded_at)):
            events.append(("stood_down", local_date_of_utc(r.superseded_at)))
        if r.status == "reversed" and in_week(local_date_of_utc(r.reversed_at)):
            events.append(("reversed", local_date_of_utc(r.reversed_at)))
        if (
            r.outcome in ("unacted", "untriggered")
            and r.status in ("open", "expired")
            and in_week(r.act_by)
            and r.act_by < today
        ):
            events.append(("window_closed", r.act_by))
        if r.status == "expired" and in_week(_window_end(r)):
            events.append(("expired", _window_end(r)))
        for event, day in events:
            items.append(
                RecapItem(
                    call_id=r.id, ticker=r.ticker, name=r.name, action=r.action,
                    event=event, day=day, status=r.status,
                    aligned_pct=r.aligned_pct, note=r.note,
                )
            )
    items.sort(key=lambda i: (i.day, i.ticker, _RECAP_EVENT_ORDER.index(i.event)), reverse=True)
    counts = {e: sum(1 for i in items if i.event == e) for e in _RECAP_EVENT_ORDER}
    counts = {e: n for e, n in counts.items() if n}

    open_rows = [r for r in rows if r.status == "open"]
    unacted_open = [r for r in open_rows if r.outcome == "unacted"]
    unacted_open_avg = _avg([r.aligned_pct for r in unacted_open])

    span = f"{_fmt_day(start)} – {_fmt_day(end)}"
    if overall is None:
        summary = f"Last week ({span}): no calls on record yet."
    else:
        happened = ", ".join(
            f"{n} {_RECAP_EVENT_LABELS[e]}" for e, n in counts.items()
        )
        parts = [
            f"Last week ({span}): "
            + (happened if happened else "no call opened or resolved")
            + "."
        ]
        book = f"{len(open_rows)} call{'s' if len(open_rows) != 1 else ''} still open"
        if unacted_open:
            book += f", {len(unacted_open)} unexecuted"
            if unacted_open_avg is not None:
                book += (
                    f" ({'costing' if unacted_open_avg > 0 else 'up'} "
                    f"{abs(unacted_open_avg):.1f}%/call so far)"
                )
        parts.append(book + ".")
        effect = []
        if overall.followed_avg_aligned_pct is not None:
            effect.append(
                f"acting on the advice has been worth "
                f"{_fmt_pct(overall.followed_avg_aligned_pct)}/call "
                f"({overall.followed_calls} call{'s' if overall.followed_calls != 1 else ''}"
                + (f", since {_fmt_day(overall.acting_since)}" if overall.acting_since else "")
                + ")"
            )
        if overall.not_acting_avg_aligned_pct is not None:
            verb = "cost" if overall.not_acting_avg_aligned_pct > 0 else "saved"
            effect.append(
                f"not acting has {verb} {abs(overall.not_acting_avg_aligned_pct):.1f}%/call so far "
                f"({overall.not_acting_calls} call{'s' if overall.not_acting_calls != 1 else ''})"
            )
        if overall.declined_avg_aligned_pct is not None:
            verb = "cost" if overall.declined_avg_aligned_pct > 0 else "saved"
            effect.append(
                f"declining has {verb} {abs(overall.declined_avg_aligned_pct):.1f}%/call so far "
                f"({overall.declined_calls} declined call{'s' if overall.declined_calls != 1 else ''})"
            )
        if effect:
            line = "; ".join(effect)
            parts.append(line[0].upper() + line[1:] + (f" — as of the {_fmt_day(overall.as_of)} close." if overall.as_of else "."))
        summary = " ".join(parts)

    return RecapResponse(
        week_start=start,
        week_end=end,
        generated_on=today,
        counts=counts,
        items=items,
        open_calls=len(open_rows),
        unacted_open_calls=len(unacted_open),
        unacted_open_avg_aligned_pct=unacted_open_avg,
        acting_calls=overall.followed_calls if overall else 0,
        acting_avg_aligned_pct=overall.followed_avg_aligned_pct if overall else None,
        acting_since=overall.acting_since if overall else None,
        not_acting_calls=overall.not_acting_calls if overall else 0,
        not_acting_avg_aligned_pct=overall.not_acting_avg_aligned_pct if overall else None,
        as_of=overall.as_of if overall else None,
        calls_total=len(rows),
        summary=summary,
    )


# ---------- the call diff between consecutive reports (2026-09-06 review, M2) ----------
#
# Calls mutated daily and nothing ever said so (U3): six NVDA instructions
# in eight days, each presented as the settled answer. The deterministic
# parser makes the changelog mechanical — compare the newer bottom line
# with the previous same-lens one by ticker, no model in the loop — and
# the list endpoint carries it on every moves row for the report head and
# the history picker. Only the sizing lens with a machine-shaped bottom
# line qualifies: the review desk writes verdicts, the journal prose.

DIFF_KINDS = frozenset({"moves"})
_DIFF_ORDER = ("reversed", "stood_down", "dropped", "added", "changed")


def _norm_size(size: str) -> str:
    """Sizes compare without their approximation marks and spacing: "to
    ~3%" restates "to 3%", and flagging that as a change buried the real
    ones."""
    text = re.sub(r"[~≈]|\b(?:about|roughly|around|circa)\b", "", (size or "").lower())
    return " ".join(text.split())


def _same_level(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= 1e-6


def _fmt_level(level: float | None) -> str:
    return f"{level:,.2f}" if level is not None else "—"


def _fmt_window(day: date | None) -> str:
    return f"{day:%-d %b}" if day is not None else "—"


def diff_calls(prev: list[dict], new: list[dict]) -> tuple[list[CallDiffItem], int]:
    """Compare two parsed bottom lines (parse_bottom_line's dicts) by
    ticker: what the newer one added (new, or a hold/watch turned into a
    commitment), changed (action escalated, size, anchor level or window),
    stood down (a commitment turned into a hold/watch), dropped (a
    commitment no longer listed — withdrawn under the contract) or reversed
    (the other side). Returns the items in reading order plus the count of
    commitments restated as they were."""

    def first_by_ticker(items: list[dict]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for c in items:
            out.setdefault(c["ticker"], c)
        return out

    old, cur = first_by_ticker(prev), first_by_ticker(new)
    items: list[CallDiffItem] = []
    unchanged = 0
    for ticker, c in cur.items():
        if c["action"] not in ACTIONS:
            continue
        p = old.get(ticker)
        if p is None or p["action"] not in ACTIONS:
            items.append(
                CallDiffItem(
                    ticker=ticker,
                    action=c["action"],
                    change="added",
                    note=f"was {p['action']}" if p is not None else "new",
                )
            )
            continue
        if _side(p["action"]) != _side(c["action"]):
            items.append(
                CallDiffItem(
                    ticker=ticker,
                    action=c["action"],
                    change="reversed",
                    note=f"{p['action']} → {c['action']}",
                )
            )
            continue
        changes: list[str] = []
        if p["action"] != c["action"]:
            changes.append(f"{p['action']} → {c['action']}")
        if _norm_size(p["size"]) != _norm_size(c["size"]):
            changes.append(f"size {p['size'] or '—'} → {c['size'] or '—'}")
        if not _same_level(p["level"], c["level"]):
            changes.append(f"level {_fmt_level(p['level'])} → {_fmt_level(c['level'])}")
        if p["horizon"] != c["horizon"]:
            changes.append(f"window {_fmt_window(p['horizon'])} → {_fmt_window(c['horizon'])}")
        if p.get("waits_for") != c.get("waits_for"):
            changes.append(
                f"waits for {_fmt_window(p.get('waits_for'))} → {_fmt_window(c.get('waits_for'))}"
            )
        if changes:
            items.append(
                CallDiffItem(ticker=ticker, action=c["action"], change="changed", note=", ".join(changes))
            )
        else:
            unchanged += 1
    for ticker, p in old.items():
        if p["action"] not in ACTIONS:
            continue
        c = cur.get(ticker)
        if c is not None and c["action"] in ACTIONS:
            continue  # judged above
        if c is None:
            items.append(
                CallDiffItem(ticker=ticker, action=p["action"], change="dropped", note="no longer listed")
            )
        else:
            items.append(
                CallDiffItem(
                    ticker=ticker,
                    action=p["action"],
                    change="stood_down",
                    note=f"{p['action']} → {c['action']}",
                )
            )
    items.sort(key=lambda i: _DIFF_ORDER.index(i.change))
    return items, unchanged


def diff_summary(items: list[CallDiffItem], unchanged: int) -> str:
    """The one-line changelog for the history picker: "NVDA buy → watch ·
    CSCO window 12 Sep → 18 Sep · HLT buy dropped · 4 unchanged"."""
    bits: list[str] = []
    for i in items:
        if i.change == "added":
            bits.append(f"{i.ticker} {i.action} new" + (f" ({i.note})" if i.note != "new" else ""))
        elif i.change == "dropped":
            bits.append(f"{i.ticker} {i.action} dropped")
        else:  # changed / stood_down / reversed carry their own wording
            bits.append(f"{i.ticker} {i.note}")
    if unchanged:
        bits.append(f"{unchanged} unchanged")
    return " · ".join(bits)


def diff_bottom_lines(prev: AdvisorReport, report: AdvisorReport) -> CallDiff | None:
    """The call diff of ``report`` against ``prev`` (the previous report of
    the same lens), or None when either bottom line is missing or prose —
    a diff against an unparseable side would list every call as new."""
    from app.services.advisor import _bottom_line  # late import: advisor calls back into this module

    prev_calls, _ = parse_bottom_line(_bottom_line(prev.content), local_date_of_utc(prev.created_at))
    new_calls, _ = parse_bottom_line(_bottom_line(report.content), local_date_of_utc(report.created_at))
    if not prev_calls or not new_calls:
        return None
    items, unchanged = diff_calls(prev_calls, new_calls)
    return CallDiff(
        prev_report_id=prev.id,
        prev_created_at=prev.created_at,
        items=items,
        unchanged=unchanged,
        summary=diff_summary(items, unchanged) or "no change",
    )


# What an answering report did with a disputed call, read from the record
# (WP5b): its own retirement stamps first (a reversal or a hold carries the
# report's created_at, so equality IS provenance), then the call diff of
# that report against its predecessor for re-sized vs restated. "withdrawn"
# also covers a call the report simply left out — under the contract that
# is a withdrawal, whatever the paragraph said.
DISPUTE_CHANGED_OUTCOMES = frozenset({"changed", "stood_down", "withdrawn"})
_DIFF_TO_DISPUTE_OUTCOME = {
    "changed": "changed",
    "stood_down": "stood_down",
    "dropped": "withdrawn",
    "reversed": "withdrawn",
}


def _dispute_outcomes(db: Session, rows: list[AdviceCallOut]) -> dict[int, str]:
    ids = sorted({r.dispute_answered_report_id for r in rows if r.dispute_answered_report_id})
    if not ids:
        return {}
    reports = {
        rep.id: rep
        for rep in db.scalars(select(AdvisorReport).where(AdvisorReport.id.in_(ids)))
    }
    diffs: dict[int, CallDiff | None] = {}
    out: dict[int, str] = {}
    for r in rows:
        rep = reports.get(r.dispute_answered_report_id)
        if rep is None:
            continue
        when = _naive_dt(rep.created_at)
        if r.reversed_at is not None and _naive_dt(r.reversed_at) == when:
            out[r.id] = "withdrawn"
            continue
        if r.superseded_at is not None and _naive_dt(r.superseded_at) == when:
            out[r.id] = "stood_down"
            continue
        if rep.id not in diffs:
            prev = db.scalars(
                select(AdvisorReport)
                .where(AdvisorReport.kind == rep.kind, AdvisorReport.id < rep.id)
                .order_by(AdvisorReport.id.desc())
                .limit(1)
            ).first()
            diffs[rep.id] = diff_bottom_lines(prev, rep) if prev is not None else None
        diff = diffs[rep.id]
        item = next((i for i in diff.items if i.ticker == r.ticker), None) if diff else None
        out[r.id] = _DIFF_TO_DISPUTE_OUTCOME.get(item.change, "kept") if item else "kept"
    return out


# ---------- anchor levels → price alerts (2026-09-06 review, M4) ----------


def sync_level_alerts(db: Session) -> dict[str, int]:
    """Keep the alert book in line with the open record: every open,
    level-anchored call inside its follow window carries one armed price
    alert on its anchor — the adviser reasons in levels and nobody was
    watching them — and a call that closed, lapsed, lost its anchor or ran
    out its window loses its still-armed alert. The same lifecycle the page
    shows (judged_offline), with the level as stored: sync_call_levels does
    the conversion, and must see a level whose unit is unknown to leave its
    alert alone. Runs after every extraction, at the end of a backfill or
    rebuild, and once a day for the time-driven closures."""
    today = date.today()
    rows = [
        SimpleNamespace(
            id=c.id, ticker=c.ticker, action=c.action, size_hint=c.size_hint,
            level=c.level, act_by=j.act_by,
            # A price reached before the date the call waits for is no offer.
            status="waiting" if is_waiting(c, today) else j.status,
        )
        for c, j in judged_offline(db)
    ]
    return alert_engine.sync_call_levels(db, rows)
