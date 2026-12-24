"""Assets and debts outside the broker (stage 11, E4).

They count in the Goal's total wealth and nowhere else: not the Dashboard, not
returns, risk or the share card, not the advisor's digest. Each asset has a
currency and dated values (its worth on that day, in its own currency, always
a positive number). The latest value on or before a day is what counts on that
day. A debt's value is the amount owed and counts NEGATIVE.

Conversion follows the Goal's other money: today's figure at today's stored
rate (fx.get_rate, like the cash ledger's total); a past day at that day's
rate (like cash_series on the track chart), falling back to today's. A
currency with no rate is left out and named, never counted at 1:1.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import OtherAsset, OtherAssetValue
from app.services import fx


def sign_of(kind: str) -> int:
    """-1 for a debt (what is owed is subtracted), +1 for everything else."""
    return -1 if kind == "debt" else 1


def _values_by_asset(db: Session) -> dict[int, list[OtherAssetValue]]:
    out: dict[int, list[OtherAssetValue]] = defaultdict(list)
    for v in db.scalars(select(OtherAssetValue).order_by(OtherAssetValue.date)).all():
        out[v.asset_id].append(v)
    return out


def value_on(values: list[OtherAssetValue], day: date) -> OtherAssetValue | None:
    """The latest value dated on or before `day` (values sorted by date)."""
    found = None
    for v in values:
        if v.date > day:
            break
        found = v
    return found


def totals(db: Session, base_currency: str, today: date | None = None) -> dict[str, Any]:
    """Today's outside wealth in the base currency: the signed total (debts
    negative), one line per asset and the names left out for want of a rate."""
    today = today or date.today()
    values = _values_by_asset(db)
    items: list[dict[str, Any]] = []
    unconverted: list[str] = []
    total = 0.0
    for a in db.scalars(select(OtherAsset).order_by(OtherAsset.id)).all():
        series_ = values.get(a.id, [])
        latest = value_on(series_, today)
        ccy, _ = fx.normalize(a.currency, None)
        item: dict[str, Any] = {
            "id": a.id, "name": a.name, "kind": a.kind, "currency": ccy,
            "latest": (
                {"date": latest.date.isoformat(), "value": latest.value} if latest else None
            ),
            "values": [
                {"id": v.id, "date": v.date.isoformat(), "value": v.value} for v in series_
            ],
            "base_value": None,
        }
        if latest is not None:
            rate = 1.0 if ccy == base_currency.upper() else fx.get_rate(ccy, base_currency)
            if rate is None:
                unconverted.append(a.name)
            else:
                signed = sign_of(a.kind) * latest.value * rate
                item["base_value"] = round(signed, 2)
                total += signed
        items.append(item)
    return {
        "total": round(total, 2),
        "count": len(items),
        "assets": items,
        "unconverted": unconverted,
    }


def total_today(db: Session, base_currency: str) -> float:
    """The unrounded signed total today (what the Goal adds to broker wealth)."""
    return _signed_total(db, base_currency, [date.today()], past=False)[0]


def series(db: Session, base_currency: str, days: list[date]) -> list[float]:
    """Outside wealth at the end of each day, a past day at that day's
    rate like the cash series, falling back to today's. 0 before an asset's
    first value; an asset with no usable rate adds nothing."""
    return _signed_total(db, base_currency, days, past=True)


def _signed_total(db: Session, base_currency: str, days: list[date], past: bool) -> list[float]:
    assets = list(db.scalars(select(OtherAsset)).all())
    if not assets or not days:
        return [0.0] * len(days)
    values = _values_by_asset(db)
    start = (min(days) - timedelta(days=7)).isoformat()
    base = base_currency.upper()
    rate_series: dict[Any, Any] = {}

    def rate_on(ccy: str, day: date) -> float | None:
        if ccy == base:
            return 1.0
        if past:
            if ccy not in rate_series:
                rate_series[ccy] = fx.get_rate_series(ccy, base, start)
            s = rate_series[ccy]
            if s is not None and not s.dropna().empty:
                upto = s.loc[s.index <= pd.Timestamp(day)].dropna()
                return float(upto.iloc[-1]) if not upto.empty else float(s.dropna().iloc[0])
        if ("now", ccy) not in rate_series:
            rate_series[("now", ccy)] = fx.get_rate(ccy, base)
        return rate_series[("now", ccy)]

    out: list[float] = []
    for d in days:
        total = 0.0
        for a in assets:
            latest = value_on(values.get(a.id, []), d)
            if latest is None:
                continue
            ccy, _ = fx.normalize(a.currency, None)
            rate = rate_on(ccy, d)
            if rate is None:
                continue
            total += sign_of(a.kind) * latest.value * rate
        out.append(total)
    return out
