"""Stock insights: fundamentals snapshot, analyst view, news, and a simple
transparent 0-100 heuristic score across valuation / quality / momentum.

The score is a screening aid with fixed thresholds, not investment advice;
every contributing check is returned so the UI can show its reasoning.
"""
from __future__ import annotations

from typing import Any

from app.services import fx, market_data, technicals


def _pct(v: Any) -> float | None:
    return round(v * 100, 2) if isinstance(v, (int, float)) else None


def _num(v: Any) -> float | None:
    return round(float(v), 4) if isinstance(v, (int, float)) else None


def _dividend_yield(info: dict[str, Any]) -> float | None:
    """Yahoo's ``dividendYield`` in percent. Its quote sends a percentage
    (4.34), its company summary the same yield as a fraction (0.0434), and
    the merged info holds the summary's one whenever the quote did not answer:
    a yield of 4% then read 0.04%. Only the quote carries ``marketState``; the
    trailing yield, a fraction in both, catches a quote without a yield."""
    raw, trailing = _num(info.get("dividendYield")), info.get("trailingAnnualDividendYield")
    if raw is None:
        return None
    if raw >= 1:  # as a fraction, over 100% a year
        return raw
    fraction = "marketState" not in info or (
        isinstance(trailing, (int, float)) and trailing > 0 and raw / trailing < 10
    )
    return round(raw * 100, 4) if fraction else raw


def _money(info: dict[str, Any], v: Any) -> float | None:
    """A price-like field in the display currency: Yahoo quotes London
    listings in pence ('GBp'), and the UI formats whatever it gets as pounds."""
    return fx.normalize(info.get("currency"), _num(v))[1]


def fundamentals(ticker: str) -> dict[str, Any]:
    info = market_data.get_info(ticker)
    return {
        "name": info.get("shortName") or info.get("longName") or ticker.upper(),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        # The whole business summary: it used to be cut at 600 characters
        # with no way to read the rest, and the page dressed every cut with an
        # ellipsis. Yahoo's summaries run one to three paragraphs; the panel
        # collapses them itself.
        "summary": info.get("longBusinessSummary") or "",
        "market_cap": info.get("marketCap"),
        "currency": fx.normalize(info.get("currency"), None)[0] if info.get("currency") else None,
        "trailing_pe": _num(info.get("trailingPE")),
        "forward_pe": _num(info.get("forwardPE")),
        "peg_ratio": _num(info.get("trailingPegRatio") or info.get("pegRatio")),
        "price_to_book": _num(info.get("priceToBook")),
        "profit_margin_pct": _pct(info.get("profitMargins")),
        "operating_margin_pct": _pct(info.get("operatingMargins")),
        "roe_pct": _pct(info.get("returnOnEquity")),
        "revenue_growth_pct": _pct(info.get("revenueGrowth")),
        "earnings_growth_pct": _pct(info.get("earningsGrowth")),
        "debt_to_equity": _num(info.get("debtToEquity")),
        # Out of the statements, so in their currency: an ADR quoted in dollars
        # can report in another one.
        "free_cash_flow": info.get("freeCashflow"),
        "free_cash_flow_currency": (
            fx.normalize(info.get("financialCurrency") or info.get("currency"), None)[0]
            if info.get("financialCurrency") or info.get("currency")
            else None
        ),
        "dividend_yield_pct": _dividend_yield(info),
        "beta": _num(info.get("beta")),
        "fifty_two_week_low": _money(info, info.get("fiftyTwoWeekLow")),
        "fifty_two_week_high": _money(info, info.get("fiftyTwoWeekHigh")),
    }


def analyst_view(ticker: str) -> dict[str, Any]:
    info = market_data.get_info(ticker)
    return {
        "recommendation": info.get("recommendationKey"),
        "analyst_count": info.get("numberOfAnalystOpinions"),
        "target_low": _money(info, info.get("targetLowPrice")),
        "target_mean": _money(info, info.get("targetMeanPrice")),
        "target_high": _money(info, info.get("targetHighPrice")),
        "current_price": _money(info, info.get("currentPrice") or info.get("regularMarketPrice")),
    }


def _check(name: str, passed: bool | None, detail: str) -> dict[str, Any]:
    return {"check": name, "passed": passed, "detail": detail}


def score(ticker: str) -> dict[str, Any]:
    """Heuristic screen. Each bucket lists pass/fail checks; score = passed/applicable."""
    f = fundamentals(ticker)
    tech = technicals.quick_signals(ticker)

    valuation = []
    pe = f["forward_pe"] or f["trailing_pe"]
    if pe is not None:
        valuation.append(_check("P/E below 25", 0 < pe < 25, f"P/E {pe:.1f}"))
    if f["peg_ratio"] is not None:
        valuation.append(_check("PEG below 2", 0 < f["peg_ratio"] < 2,
                                f"PEG {f['peg_ratio']:.2f}"))

    quality = []
    if f["profit_margin_pct"] is not None:
        quality.append(_check("Profit margin above 10%", f["profit_margin_pct"] > 10,
                              f"Margin {f['profit_margin_pct']:.1f}%"))
    if f["roe_pct"] is not None:
        quality.append(_check("Return on equity above 15%", f["roe_pct"] > 15,
                              f"ROE {f['roe_pct']:.1f}%"))
    if f["revenue_growth_pct"] is not None:
        quality.append(_check("Revenue growing", f["revenue_growth_pct"] > 0,
                              f"Revenue growth {f['revenue_growth_pct']:.1f}%"))
    if f["debt_to_equity"] is not None:
        quality.append(_check("Debt/equity below 150", f["debt_to_equity"] < 150,
                              f"D/E {f['debt_to_equity']:.0f}"))

    momentum = []
    if tech["trend"] is not None:
        momentum.append(_check("50-day SMA above 200-day", tech["trend"] == "up",
                               f"Trend {tech['trend']}"))
    if tech["vs_sma200_pct"] is not None:
        momentum.append(_check("Price above 200-day SMA", tech["vs_sma200_pct"] > 0,
                               f"{tech['vs_sma200_pct']:+.1f}% vs 200-day"))
    if tech["rsi14"] is not None:
        momentum.append(_check("RSI not overbought", tech["rsi14"] < 70,
                               f"RSI {tech['rsi14']:.0f}"))

    def bucket_score(checks: list[dict[str, Any]]) -> float | None:
        applicable = [c for c in checks if c["passed"] is not None]
        if not applicable:
            return None
        return sum(1 for c in applicable if c["passed"]) / len(applicable) * 100

    buckets = {"valuation": valuation, "quality": quality, "momentum": momentum}
    bucket_scores = {k: bucket_score(v) for k, v in buckets.items()}
    valid = [s for s in bucket_scores.values() if s is not None]
    total = round(sum(valid) / len(valid)) if valid else None

    return {
        "ticker": ticker.upper(),
        "total": total,
        "buckets": [
            {"name": k, "score": None if bucket_scores[k] is None else round(bucket_scores[k]),
             "checks": v}
            for k, v in buckets.items()
        ],
    }


def full_insights(ticker: str) -> dict[str, Any]:
    return {
        "ticker": ticker.upper(),
        "fundamentals": fundamentals(ticker),
        "analyst": analyst_view(ticker),
        "score": score(ticker),
        "news": market_data.get_news(ticker),
    }
