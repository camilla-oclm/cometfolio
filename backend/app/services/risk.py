"""Risk & concentration analytics over the portfolio's TWR series and
current holdings. Standard daily-return statistics, annualized with 252
trading days; risk-free rate is a fixed assumption surfaced in the payload.

A name that trades seven days a week (a coin) adds no days: its weekend moves
count in the next market day. A book of nothing else has 365 days a year.
"""
from __future__ import annotations

import math
from typing import Any

from app.models import Transaction
from app.services import portfolio as engine

TRADING_DAYS = 252
EVERY_DAY = 365
RISK_FREE_RATE_PCT = 2.0
MIN_POINTS = 20


def themes_config(db) -> dict[str, Any] | None:
    """The investor's themes (0033) as this report measures them, or None
    when there are none.

    Sector taxonomy can't see a cross-sector theme: laser/photonics names
    land in Technology while the defence names land in Industrials, so the
    book's real concentration hides in plain sight. The investor names the
    themes (each with an optional cap mirroring their policy) and every
    risk consumer — this page, the Dashboard and the advisor digest —
    measures the same thing. See app.services.themes."""
    from app.services import themes  # late: keeps this module import-light

    return themes.risk_config(db)


def priced_weights(holdings) -> tuple[list, list[dict[str, Any]]]:
    """The priced holdings (the denominator of every weight on the Risk page,
    cash excluded) and their weights, largest first. The deposit calculator
    reads the same list, so its "before" numbers cannot drift from the page."""
    priced = [h for h in holdings if h.market_value is not None and h.weight_pct is not None]
    weights = [
        {
            "ticker": h.ticker,
            "name": h.name,
            "weight_pct": round(h.weight_pct, 2),
            "sector": h.sector or "Other",
            "currency": h.currency,
        }
        for h in sorted(priced, key=lambda h: -(h.weight_pct or 0))
    ]
    return priced, weights


def measure_themes(
    weights: list[dict[str, Any]], holdings, themes: dict[str, Any] | None
) -> tuple[list[dict[str, Any]], list[str]]:
    """(the themes as the Risk page shows them, the unthemed priced tickers).
    The single place a theme's share of the book is measured."""
    themes_out: list[dict[str, Any]] = []
    unthemed: list[str] = []
    if themes is not None:
        held = {w["ticker"] for w in weights}  # priced positions only
        held_all = {h.ticker for h in holdings}
        watched = themes.get("watched") or set()
        themed: set[str] = set()
        for theme in themes["themes"]:
            members = [w for w in weights if w["ticker"] in theme["tickers"]]
            themed |= theme["tickers"]
            themes_out.append({
                "id": theme.get("id"),
                "name": theme["name"],
                "color": theme.get("color", 0),
                "pct": round(sum(w["weight_pct"] for w in members), 2),
                "cap_pct": theme["cap_pct"],
                "tickers": [w["ticker"] for w in members],  # held members, weight-desc
                # A held member the vendor can't price right now: real
                # exposure the sum can't count. Its own bucket — the dead-
                # entry label below would brand a live position "typo or
                # delisted?" over a quote hiccup, and with enough members
                # unpriced the shrunken sum could flip the cap flag off.
                "unpriced": sorted(t for t in theme["tickers"] if t in held_all - held),
                # Dead entries: silently contribute zero forever — surface them.
                "unmatched": sorted(
                    t for t in theme["tickers"] if t not in held_all and t not in watched
                ),
            })
        themes_out.sort(key=lambda t: (-t["pct"], t["name"].casefold()))
        # The other side of the split, weight-desc: lets the review lens
        # notice a newcomer that belongs to a theme the day it's bought.
        unthemed = [w["ticker"] for w in weights if w["ticker"] not in themed]

    return themes_out, unthemed


def build_risk(
    transactions: list[Transaction],
    base_currency: str = "USD",
    benchmark: str = "SPY",
    themes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    holdings = engine.build_holdings(transactions, base_currency)
    res = engine.twr_series(transactions, benchmark, base_currency)

    metrics: dict[str, Any] = {
        "sample_days": 0,
        "period_return_pct": None,
        "annualized_return_pct": None,
        "annualized_volatility_pct": None,
        "sharpe": None,
        "max_drawdown_pct": None,
        "beta": None,
        "correlation": None,
        "best_day_pct": None,
        "worst_day_pct": None,
        "risk_free_rate_pct": RISK_FREE_RATE_PCT,
        "benchmark": benchmark,
    }
    drawdown: list[dict[str, Any]] = []
    year_days = TRADING_DAYS

    market = res.on_market_days() if res is not None else None
    sample = market
    if res is not None and res.every_day:
        sample, year_days = res, EVERY_DAY
    if sample is not None and len(sample.returns) >= 2:
        r = sample.returns
        n = len(r)
        metrics["sample_days"] = n
        # The actual TWR over the sample — the annualized figure is this
        # compounded to a full year, which exaggerates short hot streaks.
        metrics["period_return_pct"] = round(float(res.twr.iloc[-1]) - 100.0, 2)

        running_max = sample.twr.cummax()
        dd = (sample.twr / running_max - 1) * 100
        drawdown = [
            {"date": ts.date().isoformat(), "dd_pct": round(float(dd.loc[ts]), 2)}
            for ts in sample.index
        ]
        metrics["max_drawdown_pct"] = round(float(dd.min()), 2)
        metrics["best_day_pct"] = round(float(r.max()) * 100, 2)
        metrics["worst_day_pct"] = round(float(r.min()) * 100, 2)

        if n >= MIN_POINTS:
            total_growth = float(res.twr.iloc[-1]) / 100.0
            if total_growth > 0:
                ann_return = total_growth ** (year_days / n) - 1
                metrics["annualized_return_pct"] = round(ann_return * 100, 2)
            vol = float(r.std()) * math.sqrt(year_days)
            metrics["annualized_volatility_pct"] = round(vol * 100, 2)
            if vol > 0 and metrics["annualized_return_pct"] is not None:
                metrics["sharpe"] = round(
                    (ann_return - RISK_FREE_RATE_PCT / 100) / vol, 2
                )
            if res.bench is not None and len(res.bench) >= MIN_POINTS:
                # Both over the same days, whichever of them trades on weekends.
                bench_r = res.bench[res.bench.index.isin(market.index)].pct_change()
                joined = (
                    market.returns.to_frame("p").join(bench_r.to_frame("b"), how="inner").dropna()
                )
                if len(joined) >= MIN_POINTS and float(joined["b"].var()) > 0:
                    beta = float(joined["p"].cov(joined["b"])) / float(joined["b"].var())
                    metrics["beta"] = round(beta, 2)
                    corr = float(joined["p"].corr(joined["b"]))
                    if not math.isnan(corr):
                        metrics["correlation"] = round(corr, 2)

    # ----- exposure & concentration from current holdings -----
    priced, weights = priced_weights(holdings)

    def bucket(key) -> list[dict[str, Any]]:
        agg: dict[str, float] = {}
        for h in priced:
            agg[key(h)] = agg.get(key(h), 0.0) + (h.weight_pct or 0.0)
        return [
            {"label": k, "pct": round(v, 2)}
            for k, v in sorted(agg.items(), key=lambda kv: -kv[1])
        ]

    sectors = bucket(lambda h: h.sector or "Other")
    currencies = bucket(lambda h: h.currency)

    hhi = sum((w["weight_pct"] / 100) ** 2 for w in weights)
    effective_n = round(1 / hhi, 1) if hhi > 0 else None

    # The investor's own themes, measured deterministically — the sharpest
    # concentration signal on the page, so a breached cap leads the flags.
    themes_out, unthemed = measure_themes(weights, holdings, themes)

    flags: list[dict[str, str]] = []
    over = [t for t in themes_out if t["cap_pct"] is not None and t["pct"] > t["cap_pct"]]
    for t in sorted(over, key=lambda t: t["cap_pct"] - t["pct"]):  # furthest over first
        flags.append({
            "level": "warn",
            "text": f"Theme '{t['name']}': {t['pct']:.0f}% of the portfolio — "
                    f"above your {t['cap_pct']:.0f}% cap.",
        })
    if weights:
        top = weights[0]
        if top["weight_pct"] > 25:
            flags.append({"level": "warn",
                          "text": f"{top['ticker']} is {top['weight_pct']:.0f}% of the "
                                  f"portfolio — a single-stock event hits hard."})
        elif top["weight_pct"] > 15:
            flags.append({"level": "info",
                          "text": f"Largest position {top['ticker']} is "
                                  f"{top['weight_pct']:.0f}% of the portfolio."})
        top3 = sum(w["weight_pct"] for w in weights[:3])
        if top3 > 50:
            flags.append({"level": "warn",
                          "text": f"Top 3 positions are {top3:.0f}% of the portfolio."})
    if sectors and sectors[0]["pct"] > 40:
        flags.append({"level": "warn",
                      "text": f"Sector concentration: {sectors[0]['label']} is "
                              f"{sectors[0]['pct']:.0f}% of the portfolio."})
    foreign = sum(c["pct"] for c in currencies if c["label"] != base_currency)
    if foreign > 30:
        flags.append({"level": "info",
                      "text": f"{foreign:.0f}% of the portfolio is quoted outside "
                              f"{base_currency} — FX moves will show up in your returns."})
    unpriced = [h.ticker for h in holdings if h.market_value is None]
    if unpriced:
        flags.append({"level": "info",
                      "text": f"No live price for {', '.join(unpriced)} — excluded "
                              f"from exposure figures."})
    if metrics["sample_days"] and metrics["sample_days"] < year_days:
        flags.append({"level": "info",
                      "text": f"Statistics are based on {metrics['sample_days']} trading days — "
                              f"annualized figures are rough until you have a full year of history."})

    return {
        "metrics": metrics,
        "drawdown": drawdown,
        "weights": weights,
        "sectors": sectors,
        "currencies": currencies,
        # The investor's themes, largest share first ([] when none exist).
        "themes": themes_out,
        # Held, priced positions in no theme, weight-desc — empty when no
        # theme exists, so "everything is unthemed" never reads as a signal.
        "unthemed": unthemed,
        "unthemed_pct": round(
            sum(w["weight_pct"] for w in weights if w["ticker"] in set(unthemed)), 2
        ),
        "hhi": round(hhi, 4) if weights else None,
        "effective_positions": effective_n,
        "flags": flags,
    }
