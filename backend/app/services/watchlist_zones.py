"""Zone / invalidation / next-event helpers for the watchlist (2026-09-06
review, U12).

The numbers the Moves lens keys on used to live inside machine-written
notes ("[review 2026-08-11] buy-dip zone 520-545 -> alert at 545.0 |
invalidation <505.5 | ATR 4.8% | … | event: Q4 FY2026 earnings ~Nov 18-19,
2026 …"), cut off mid-sentence in the table. They are columns now; this
module reads the live state of a row against its price (in the zone? zone
still ahead? invalidated?) for the page and the digest, and parses the
legacy note shape once for the seed script. Notes stay notes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

_ZONE = re.compile(
    r"\b(?:buy[- ]dip\s+zone|entry\s+zone|ref\s+zone|zone)\s*:?\s*"
    r"(\d[\d,]*(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d[\d,]*(?:\.\d+)?)",
    re.I,
)
_INVALIDATION = re.compile(
    r"\binvalidation\b[^|<\d]*?<?\s*(?:[A-Z]{3}|[$€£])?\s*(\d[\d,]*(?:\.\d+)?)",
    re.I,
)
_STOP = re.compile(r"\bstop\s+(\d[\d,]*(?:\.\d+)?)", re.I)
_EVENT = re.compile(r"\bevent\s*:\s*([^|]{3,160}?)\s*(?:\||$|\{)", re.I)


def _num(raw: str) -> float | None:
    try:
        value = float(raw.replace(",", ""))
    except ValueError:
        return None
    return value if value > 0 else None


@dataclass
class ParsedNote:
    zone_low: float | None = None
    zone_high: float | None = None
    invalidation: float | None = None
    next_event: str = ""
    next_event_date: date | None = None


def parse_zone_note(notes: str, today: date | None = None) -> ParsedNote:
    """Lift the entry numbers out of a legacy note. Best effort and
    conservative: a zone needs both ends in order, an invalidation is the
    first "invalidation <N" figure (a "stop N" is accepted as the same
    thing), the event is the text after "event:" up to the next separator,
    trimmed to one clause. Anything that does not parse stays None/"" —
    the seed script fills only empty columns, so nothing is invented."""
    out = ParsedNote()
    today = today or date.today()
    if not notes:
        return out
    head = notes.split("||")[0]  # the newest annotation leads; "|| old: …" trails
    m = _ZONE.search(head)
    if m:
        low, high = _num(m.group(1)), _num(m.group(2))
        if low is not None and high is not None and low <= high:
            out.zone_low, out.zone_high = low, high
    m = _INVALIDATION.search(head) or _STOP.search(head)
    if m:
        out.invalidation = _num(m.group(1))
    m = _EVENT.search(head)
    if m:
        text = " ".join(m.group(1).split())
        # One clause: cut at the first " - " / " — " aside or parenthesis,
        # keep it short; a dict-shaped note ("{'event': 'Meta trial…") and
        # an urgency prefix ("High near-term:") are trimmed off the label.
        text = re.split(r"\s+[-—]\s+|\s*\(", text, maxsplit=1)[0]
        text = re.sub(r"^\{?\s*['\"]?event['\"]?\s*:\s*['\"]?", "", text, flags=re.I)
        text = re.sub(r"^(?:very\s+)?(?:low|medium|high)\s+near[- ]term\s*:\s*", "", text, flags=re.I)
        text = text.strip(" .;,'\"{}")
        out.next_event = text[:120]
        # A date only counts as the NEXT event when it is still ahead — an
        # "already delivered Jul 28" note must not become a stale deadline.
        when = parse_event_date(text)
        out.next_event_date = when if when is not None and when >= today else None
    return out


_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for m in names
}
_ISO_DAY = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")
_MDY = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:\s*[-–]\s*\d{1,2})?,?\s+(20\d\d)\b")
_DMY = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(20\d\d)\b")
_NUMERIC = re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d\d)\b")


def parse_event_date(text: str) -> date | None:
    """An explicit day in the event text — "Nov 12-13, 2026" (the first
    day), "3 Nov 2026", "2026-11-03", "10/21/2026" — else None: "late
    October" or "mid-Q4" is a label, not a date, and stays text only."""
    m = _ISO_DAY.search(text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = _MDY.search(text)
    if m and m.group(1).lower() in _MONTHS:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            return None
    m = _DMY.search(text)
    if m and m.group(2).lower() in _MONTHS:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            return None
    m = _NUMERIC.search(text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    return None


def zone_state(
    price: float | None,
    zone_low: float | None,
    zone_high: float | None,
    invalidation: float | None,
) -> dict:
    """The row's live read: in_zone (price inside [low, high]), to_zone_pct
    (% move from the price to the zone's top — negative = the zone sits
    below, the dip has not come; positive = the price is already under the
    top; None when in the zone or no zone), invalidated (price below the
    invalidation level). Nulls when unpriced."""
    in_zone: bool | None = None
    to_zone: float | None = None
    invalidated: bool | None = None
    if price is not None and zone_low is not None and zone_high is not None:
        in_zone = zone_low <= price <= zone_high
        if not in_zone:
            edge = zone_high if price > zone_high else zone_low
            to_zone = round((edge / price - 1) * 100, 2)
    if price is not None and invalidation is not None:
        invalidated = price < invalidation
    return {"in_zone": in_zone, "to_zone_pct": to_zone, "invalidated": invalidated}


def is_past(day: date | None) -> bool:
    """The stated event day lies behind us (a row keeps it until it is edited)."""
    return day is not None and day < date.today()


def digest_bit(
    price: float | None,
    zone_low: float | None,
    zone_high: float | None,
    invalidation: float | None,
    next_event: str,
    next_event_date: date | None,
) -> str:
    """The stored entry discipline as one digest fragment: ' | zone
    520.00-545.00 (price in the zone) | invalidation <505.50 | next event:
    Q4 earnings (2026-11-12)'. An event whose day has passed is not the next
    one and is left out. Empty when the row carries none of it."""
    parts: list[str] = []
    state = zone_state(price, zone_low, zone_high, invalidation)
    if zone_low is not None and zone_high is not None:
        bit = f"zone {zone_low:,.2f}-{zone_high:,.2f}"
        if state["in_zone"]:
            bit += " (price IN THE ZONE)"
        elif state["to_zone_pct"] is not None:
            if state["to_zone_pct"] < 0:
                bit += f" ({abs(state['to_zone_pct']):.1f}% below the price — not offered)"
            else:
                bit += f" (price {abs(state['to_zone_pct']):.1f}% BELOW the zone)"
        parts.append(bit)
    if invalidation is not None:
        bit = f"invalidation <{invalidation:,.2f}"
        if state["invalidated"]:
            bit += " (BREACHED — thesis void until reassessed)"
        parts.append(bit)
    if not is_past(next_event_date) and (next_event or next_event_date is not None):
        when = f" ({next_event_date.isoformat()})" if next_event_date is not None else ""
        parts.append(f"next event: {next_event or 'stated'}{when}")
    return "".join(f" | {p}" for p in parts)
