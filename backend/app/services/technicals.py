"""Technical indicators computed in pandas (no TA-Lib dependency) plus a
human-readable signal summary. Indicator math is standard: Wilder RSI,
MACD(12,26,9), Bollinger(20, 2σ), SMA 20/50/200.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.services import market_data


def sma(close: pd.Series, window: int) -> pd.Series:
    return close.rolling(window).mean()


def ema(close: pd.Series, span: int) -> pd.Series:
    return close.ewm(span=span, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    # Wilder's smoothing = EMA with alpha 1/period
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100 - 100 / (1 + rs)
    # Pure-gain window (avg_loss == 0 but some gain) → RSI pegs at 100. A flat
    # window (no gain and no loss) is neutral, not overbought — 50, not 100.
    warmed = avg_loss.notna()
    out = out.mask(warmed & (avg_loss == 0) & (avg_gain > 0), 100.0)
    out = out.mask(warmed & (avg_loss == 0) & (avg_gain == 0), 50.0)
    return out


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    """Nothing until each average has as many closes as it is long, like the
    SMAs and the RSI above: the line from the 26th close, the signal line 8
    later. An average started on six closes gives a figure all the same."""
    macd_line = ema(close, fast) - ema(close, slow)
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    closes = close.notna().cumsum()
    signal_line = signal_line.where(closes >= slow + signal - 1)
    macd_line = macd_line.where(closes >= slow)
    return macd_line, signal_line, macd_line - signal_line


def bollinger(close: pd.Series, window: int = 20, num_std: float = 2.0):
    mid = sma(close, window)
    std = close.rolling(window).std()
    return mid + num_std * std, mid, mid - num_std * std


# ---------- support / resistance ----------

# Fractal wing: a swing point must be the extreme of its ±SWING_WING bars.
SWING_WING = 3
# Swings within this relative distance of a zone's running mean merge into it.
SR_CLUSTER_TOL = 0.015
# Zones are built from the last trading year of swings.
SR_LOOKBACK = 252
# Nearest zones reported on each side of the current price.
SR_PER_SIDE = 3


def _swings(series: pd.Series, wing: int, find_low: bool) -> list[tuple[Any, float]]:
    """Fractal swing points: bars that are the extreme of their ±wing window."""
    vals = series.to_numpy(dtype=float)
    out: list[tuple[Any, float]] = []
    for i in range(wing, len(vals) - wing):
        window = vals[i - wing : i + wing + 1]
        if np.isnan(window).any():
            continue
        v = vals[i]
        if (find_low and v == window.min()) or (not find_low and v == window.max()):
            out.append((series.index[i], float(v)))
    return out


def sr_levels(
    df: pd.DataFrame,
    lookback: int = SR_LOOKBACK,
    wing: int = SWING_WING,
    tol: float = SR_CLUSTER_TOL,
) -> list[dict[str, Any]]:
    """Horizontal support/resistance zones from swing-point clustering.

    Swing lows (of Low) and swing highs (of High) over the lookback are
    pooled and greedily merged: sorted by value, a swing joins the running
    zone while it stays within ``tol`` of the zone's mean. A zone is
    side-agnostic — whether it acts as support or resistance is decided
    against the current price (old support becomes resistance once price
    trades below it). Returns zones sorted by level.
    """
    tail = df.tail(lookback)
    if len(tail) < 2 * wing + 1:
        return []
    pts = _swings(tail["Low"], wing, True) + _swings(tail["High"], wing, False)
    if not pts:
        return []
    pts.sort(key=lambda p: p[1])
    zones: list[list[tuple[Any, float]]] = [[pts[0]]]
    for p in pts[1:]:
        cur = zones[-1]
        mean = sum(x[1] for x in cur) / len(cur)
        if (p[1] - mean) / mean <= tol:  # ascending order: p is never below mean
            cur.append(p)
        else:
            zones.append([p])
    return [
        {
            "level": round(sum(x[1] for x in z) / len(z), 4),
            "touches": len(z),
            "last_touch": max(x[0] for x in z).strftime("%Y-%m-%d"),
        }
        for z in zones
    ]


def nearest_levels(
    levels: list[dict[str, Any]], price: float, per_side: int = SR_PER_SIDE
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split zones against the current price into (support, resistance),
    nearest first, each entry gaining ``distance_pct`` (negative below the
    price). A zone exactly at the price counts as support — the market is
    sitting on it, not fighting it."""
    if price <= 0:
        return [], []
    sup = sorted(
        (lv for lv in levels if lv["level"] <= price), key=lambda lv: price - lv["level"]
    )
    res = sorted(
        (lv for lv in levels if lv["level"] > price), key=lambda lv: lv["level"] - price
    )

    def _take(side: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {**lv, "distance_pct": round((lv["level"] / price - 1) * 100, 2)}
            for lv in side[:per_side]
        ]

    return _take(sup), _take(res)


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Add indicator columns to an OHLCV frame (expects a Close column)."""
    out = df.copy()
    close = out["Close"]
    out["sma20"] = sma(close, 20)
    out["sma50"] = sma(close, 50)
    out["sma200"] = sma(close, 200)
    out["rsi14"] = rsi(close)
    out["macd"], out["macd_signal"], out["macd_hist"] = macd(close)
    out["bb_upper"], out["bb_mid"], out["bb_lower"] = bollinger(close)
    return out


def _last(series: pd.Series) -> float | None:
    s = series.dropna()
    return float(s.iloc[-1]) if not s.empty else None


def build_signals(df: pd.DataFrame) -> list[dict[str, str]]:
    """Rule-based read of the indicators: list of {signal, tone, detail}.
    Tones: bullish / bearish / neutral. This is a screen, not advice.
    """
    signals: list[dict[str, str]] = []
    if df.empty or len(df) < 2:
        return signals
    close = df["Close"]
    price = float(close.iloc[-1])

    s50, s200 = _last(df["sma50"]), _last(df["sma200"])
    if s50 is not None and s200 is not None:
        if s50 > s200:
            tone, txt = "bullish", "Uptrend: 50-day SMA above 200-day SMA"
        else:
            tone, txt = "bearish", "Downtrend: 50-day SMA below 200-day SMA"
        signals.append({"signal": "Trend", "tone": tone, "detail": txt})
        # Cross within the last 10 sessions?
        recent = df[["sma50", "sma200"]].dropna().tail(10)
        if len(recent) >= 2:
            diff = recent["sma50"] - recent["sma200"]
            if (diff.iloc[0] < 0) and (diff.iloc[-1] > 0):
                signals.append({"signal": "Golden cross", "tone": "bullish",
                                "detail": "50-day SMA crossed above 200-day SMA recently"})
            elif (diff.iloc[0] > 0) and (diff.iloc[-1] < 0):
                signals.append({"signal": "Death cross", "tone": "bearish",
                                "detail": "50-day SMA crossed below 200-day SMA recently"})

    if s200 is not None:
        pct = (price / s200 - 1) * 100
        signals.append({
            "signal": "Price vs 200-day",
            "tone": "bullish" if pct > 0 else "bearish",
            "detail": f"Price is {pct:+.1f}% relative to the 200-day SMA",
        })

    r = _last(df["rsi14"])
    if r is not None:
        if r >= 70:
            signals.append({"signal": "RSI", "tone": "bearish",
                            "detail": f"RSI {r:.0f} — overbought territory"})
        elif r <= 30:
            signals.append({"signal": "RSI", "tone": "bullish",
                            "detail": f"RSI {r:.0f} — oversold territory"})
        else:
            signals.append({"signal": "RSI", "tone": "neutral",
                            "detail": f"RSI {r:.0f} — neutral zone"})

    m, ms = _last(df["macd"]), _last(df["macd_signal"])
    if m is not None and ms is not None:
        hist = df["macd_hist"].dropna().tail(5)
        crossed_up = len(hist) >= 2 and hist.iloc[-2] < 0 < hist.iloc[-1]
        crossed_dn = len(hist) >= 2 and hist.iloc[-2] > 0 > hist.iloc[-1]
        if crossed_up:
            detail = "MACD just crossed above its signal line"
            tone = "bullish"
        elif crossed_dn:
            detail = "MACD just crossed below its signal line"
            tone = "bearish"
        else:
            tone = "bullish" if m > ms else "bearish"
            detail = f"MACD {'above' if m > ms else 'below'} signal line"
        signals.append({"signal": "MACD", "tone": tone, "detail": detail})

    year = close.tail(252)
    hi, lo = float(year.max()), float(year.min())
    if hi > lo:
        pos = (price - lo) / (hi - lo) * 100
        signals.append({
            "signal": "52-week range",
            "tone": "neutral",
            "detail": f"Trading at {pos:.0f}% of the 52-week range "
                      f"({lo:,.2f} – {hi:,.2f})",
        })

    sup, res = nearest_levels(sr_levels(df), price, per_side=1)
    if sup or res:
        parts = []
        if sup:
            s = sup[0]
            parts.append(
                f"support ≈ {s['level']:,.2f} ({s['distance_pct']:+.1f}%, "
                f"tested {s['touches']}×)"
            )
        if res:
            r = res[0]
            parts.append(
                f"resistance ≈ {r['level']:,.2f} ({r['distance_pct']:+.1f}%, "
                f"tested {r['touches']}×)"
            )
        # Levels aren't directional by themselves — neutral keeps them out
        # of the overall-tone vote; the reader (or the advisor) interprets.
        signals.append({
            "signal": "Levels",
            "tone": "neutral",
            "detail": "Nearest " + " · ".join(parts),
        })
    return signals


def overall_tone(signals: list[dict[str, str]]) -> str:
    score = sum(1 if s["tone"] == "bullish" else -1 if s["tone"] == "bearish" else 0
                for s in signals)
    if score >= 2:
        return "bullish"
    if score <= -2:
        return "bearish"
    return "neutral"


def analyze(ticker: str, period: str = "1y") -> dict[str, Any]:
    """Full analysis payload for the frontend chart + signal panel."""
    # Always fetch enough history for a 200-day SMA, then trim for display.
    fetch_period = {"1mo": "1y", "3mo": "1y", "6mo": "2y", "1y": "2y",
                    "2y": "5y", "5y": "10y", "max": "max"}.get(period, "2y")
    df = market_data.get_history(ticker, period=fetch_period)
    if df.empty:
        return {"ticker": ticker, "candles": [], "signals": [], "overall": "neutral"}

    df = compute_indicators(df)
    display = df.tail(_period_rows(period))

    def col(name: str) -> list[float | None]:
        return [None if pd.isna(v) else round(float(v), 4) for v in display[name]]

    payload = {
        "ticker": ticker.upper(),
        "dates": [d.strftime("%Y-%m-%d") for d in display.index],
        "candles": [
            [round(float(o), 4), round(float(c), 4), round(float(lo), 4), round(float(h), 4)]
            for o, c, lo, h in zip(display["Open"], display["Close"],
                                   display["Low"], display["High"])
        ],
        "volume": [int(v) if not pd.isna(v) else 0 for v in display["Volume"]],
        "sma20": col("sma20"),
        "sma50": col("sma50"),
        "sma200": col("sma200"),
        "bb_upper": col("bb_upper"),
        "bb_lower": col("bb_lower"),
        "rsi14": col("rsi14"),
        "macd": col("macd"),
        "macd_signal": col("macd_signal"),
        "macd_hist": col("macd_hist"),
    }
    signals = build_signals(df)
    payload["signals"] = signals
    payload["overall"] = overall_tone(signals)
    # Full nearest-3-per-side sets for the chart's horizontal level lines
    # (computed on the full frame so levels don't vanish on short periods).
    price = float(df["Close"].iloc[-1])
    payload["support"], payload["resistance"] = nearest_levels(sr_levels(df), price)
    return payload


def _period_rows(period: str) -> int:
    return {"1mo": 21, "3mo": 63, "6mo": 126, "1y": 252, "2y": 504,
            "5y": 1260, "max": 10_000}.get(period, 252)


def quick_signals(ticker: str) -> dict[str, Any]:
    """Lightweight signal snapshot for watchlist rows."""
    df = market_data.get_history(ticker, period="1y")
    if df.empty or len(df) < 15:
        return {
            "rsi14": None, "trend": None, "vs_sma200_pct": None,
            "support": None, "resistance": None,
        }
    df = compute_indicators(df)
    price = float(df["Close"].iloc[-1])
    s50, s200 = _last(df["sma50"]), _last(df["sma200"])
    trend = None
    if s50 is not None and s200 is not None:
        trend = "up" if s50 > s200 else "down"
    sup, res = nearest_levels(sr_levels(df), price, per_side=1)
    return {
        "rsi14": _last(df["rsi14"]),
        "trend": trend,
        "vs_sma200_pct": (price / s200 - 1) * 100 if s200 else None,
        "support": sup[0] if sup else None,
        "resistance": res[0] if res else None,
    }
