"""Where a new deposit would go, from the theme caps (stage 10, E6).

Arithmetic only: the themes with a cap are the targets, and the money fills
the ones furthest below their cap first, then the next as their gaps level
(water-filling), until it runs out or every capped theme is at its cap. What
is left over is reported, never forced somewhere. Not advice, no AI.

The "before" weights are the Risk page's own: they come from
`risk.priced_weights` and `risk.measure_themes`, so the denominator (priced
holdings, cash left out) and the base currency cannot differ from what the
Themes card shows.
"""
from __future__ import annotations

from typing import Any

from app.services import risk

MAX_AMOUNT = 1_000_000_000.0
EPS = 1e-9


def water_fill(gaps: list[float], amount: float) -> list[float]:
    """Split `amount` over targets with these gaps (room below the cap;
    values <= 0 are full): the biggest gaps are filled first and the gaps
    level as the money rises, and no target gets more than its gap. Returns
    the amount per target, summing to min(amount, total room)."""
    room = [max(g, 0.0) for g in gaps]
    if sum(room) <= amount:
        return room
    order = sorted(range(len(room)), key=lambda i: -room[i])
    level = room[order[0]]
    spent = 0.0
    active = 1
    for k in range(len(order)):
        active = k + 1
        nxt = room[order[k + 1]] if k + 1 < len(order) else 0.0
        cost = (level - nxt) * active  # lower the active gaps from level to nxt
        if spent + cost >= amount - EPS:
            level -= (amount - spent) / active
            break
        spent += cost
        level = nxt
    take = [0.0] * len(room)
    for i in order[:active]:
        take[i] = room[i] - level
    return take


def build_deposit_split(
    holdings, themes: dict[str, Any] | None, amount: float, base_currency: str
) -> dict[str, Any]:
    priced, weights = risk.priced_weights(holdings)
    themes_out, _ = risk.measure_themes(weights, holdings, themes)
    value = {h.ticker: h.market_value for h in priced}
    weight = {w["ticker"]: w["weight_pct"] for w in weights}
    total = sum(value.values())
    total_after = total + amount

    rows = [
        {"t": t, "value": sum(value[k] for k in t["tickers"]), "cap": t["cap_pct"], "amount": 0.0}
        for t in themes_out
    ]
    targets = [r for r in rows if r["cap"] is not None]
    gaps = [r["cap"] / 100.0 * total_after - r["value"] for r in targets]
    given = water_fill(gaps, amount) if targets else []
    exact_left = amount - sum(given)
    for r, g in zip(targets, given):
        r["amount"] = round(g, 2)
    funded = [r for r in targets if r["amount"] > 0]
    if funded and exact_left <= EPS:
        # Everything was placed: put the cent lost to rounding on the biggest
        # share, so the amounts add up to the deposit.
        biggest = max(funded, key=lambda r: r["amount"])
        biggest["amount"] = round(biggest["amount"] + amount - sum(r["amount"] for r in targets), 2)
    leftover = round(exact_left, 2) if exact_left > EPS else 0.0

    out = [
        {
            "id": r["t"]["id"],
            "name": r["t"]["name"],
            "color": r["t"]["color"],
            "cap_pct": r["cap"],
            "before_pct": r["t"]["pct"],
            "after_pct": round((r["value"] + r["amount"]) / total_after * 100.0, 2),
            "amount": r["amount"],
            "names": [{"ticker": k, "weight_pct": weight[k]} for k in r["t"]["tickers"]],
            "unpriced": r["t"]["unpriced"],
        }
        for r in rows
    ]
    out.sort(key=lambda r: -r["amount"])  # stable: the Risk page's order among equals
    return {
        "base_currency": base_currency,
        "amount": round(amount, 2),
        "total_before": round(total, 2),
        "total_after": round(total_after, 2),
        "has_caps": bool(targets),
        "themes": out,
        "leftover": leftover,
    }
