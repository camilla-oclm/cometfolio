"""One clock for the app's "day".

The app's notion of *today* is the host's local calendar day
(``date.today()``: the daily brief, the maintenance day, calendar windows),
while its stored stamps are naive UTC (``datetime.now(timezone.utc)``).
Comparing a UTC stamp's date with the local day disagrees for the first
one or two hours after local midnight in Europe, which made the
once-per-day Alpha Vantage jobs re-run on every 15-minute tick in that
window and the lens skip gate misjudge "a new day". Convert stamps to the
local day before comparing.
"""
from __future__ import annotations

from datetime import date, datetime, timezone


def local_date_of_utc(stamp: datetime | str | None) -> date | None:
    """Local calendar day of a naive-UTC datetime or ISO string; None when
    the stamp is missing or unparseable."""
    if stamp is None:
        return None
    if isinstance(stamp, str):
        raw = stamp.strip()
        if not raw:
            return None
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone().date()


def local_time_of_utc(stamp: datetime) -> datetime:
    """A naive-UTC (or aware) stamp as an aware datetime on the host's local
    clock, for showing when something happened."""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone()
