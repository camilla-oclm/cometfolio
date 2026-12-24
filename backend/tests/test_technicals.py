import numpy as np
import pandas as pd
import pytest

from app.services.technicals import (
    analyze,
    bollinger,
    build_signals,
    compute_indicators,
    ema,
    macd,
    nearest_levels,
    overall_tone,
    quick_signals,
    rsi,
    sma,
    sr_levels,
)


def make_ohlcv(closes):
    closes = pd.Series(closes, index=pd.date_range("2023-01-01", periods=len(closes)))
    return pd.DataFrame({
        "Open": closes.shift(1).fillna(closes.iloc[0]),
        "High": closes * 1.01,
        "Low": closes * 0.99,
        "Close": closes,
        "Volume": 1_000_000,
    })


def test_sma_basic():
    s = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    out = sma(s, 3)
    assert np.isnan(out.iloc[1])
    assert out.iloc[2] == pytest.approx(2.0)
    assert out.iloc[4] == pytest.approx(4.0)


def test_ema_converges_toward_constant():
    s = pd.Series([10.0] * 50)
    assert ema(s, 12).iloc[-1] == pytest.approx(10.0)


def test_rsi_bounds_and_direction():
    up = rsi(pd.Series(np.linspace(100, 200, 60)))
    down = rsi(pd.Series(np.linspace(200, 100, 60)))
    assert up.iloc[-1] == pytest.approx(100.0)
    assert down.iloc[-1] == pytest.approx(0.0, abs=1e-6)
    mixed = rsi(pd.Series(100 + np.sin(np.arange(100)) * 5))
    valid = mixed.dropna()
    assert ((valid >= 0) & (valid <= 100)).all()


def test_rsi_warmup_is_nan():
    out = rsi(pd.Series(np.linspace(100, 110, 20)), period=14)
    assert out.iloc[:13].isna().all()
    assert not np.isnan(out.iloc[-1])


def test_macd_sign_follows_trend():
    rising = pd.Series(np.linspace(100, 300, 120))
    line, signal, hist = macd(rising)
    assert line.iloc[-1] > 0
    falling = pd.Series(np.linspace(300, 100, 120))
    line, _, _ = macd(falling)
    assert line.iloc[-1] < 0


def test_bollinger_brackets_price():
    closes = pd.Series(100 + np.random.default_rng(7).normal(0, 2, 100))
    upper, mid, lower = bollinger(closes)
    tail_u, tail_m, tail_l = upper.iloc[-1], mid.iloc[-1], lower.iloc[-1]
    assert tail_l < tail_m < tail_u


def test_compute_indicators_adds_columns():
    df = compute_indicators(make_ohlcv(np.linspace(100, 150, 250)))
    for colname in ("sma20", "sma50", "sma200", "rsi14",
                    "macd", "macd_signal", "macd_hist", "bb_upper", "bb_lower"):
        assert colname in df.columns
        assert not df[colname].dropna().empty


def test_signals_bullish_in_clear_uptrend():
    df = compute_indicators(make_ohlcv(np.linspace(100, 200, 300)))
    signals = build_signals(df)
    names = {s["signal"] for s in signals}
    assert "Trend" in names
    trend = next(s for s in signals if s["signal"] == "Trend")
    assert trend["tone"] == "bullish"
    assert overall_tone(signals) in ("bullish", "neutral")


def test_signals_bearish_in_clear_downtrend():
    df = compute_indicators(make_ohlcv(np.linspace(200, 100, 300)))
    trend = next(s for s in build_signals(df) if s["signal"] == "Trend")
    assert trend["tone"] == "bearish"


def test_signals_empty_for_empty_frame():
    assert build_signals(pd.DataFrame()) == []


def test_rsi_flat_window_is_neutral_not_overbought():
    """A perfectly flat window (no gains, no losses) is neutral (50), not pegged
    at 100 — 100 would read as overbought on a ticker that simply didn't move."""
    rsi_flat = rsi(pd.Series([100.0] * 30), period=14)
    assert rsi_flat.iloc[-1] == 50.0


def test_fallback_sector_distinguishes_crypto_from_share_class():
    from app.services.portfolio import _fallback_sector

    assert _fallback_sector("BTC-USD") == "Crypto"
    assert _fallback_sector("SOL-USDT") == "Crypto"
    # Share classes end in dash + 1-2 letters — must not be labeled Crypto.
    assert _fallback_sector("BRK-B") == "Other"
    assert _fallback_sector("BF-B") == "Other"
    assert _fallback_sector("AAPL") == "Other"


# --- analyze / quick_signals (review T4: previously only ever stubbed out) ----


def _stub_history(monkeypatch, df):
    from app.services import market_data

    monkeypatch.setattr(market_data, "get_history", lambda ticker, period="1y": df)


def test_analyze_payload_shape_and_no_nan_leak(monkeypatch):
    _stub_history(monkeypatch, make_ohlcv(np.linspace(100, 200, 300)))
    payload = analyze("aapl", period="1y")

    assert payload["ticker"] == "AAPL"
    n = len(payload["candles"])
    assert n > 0
    for key in ("dates", "volume", "sma20", "sma50", "sma200", "rsi14",
                "macd", "macd_signal", "macd_hist", "bb_upper", "bb_lower"):
        assert len(payload[key]) == n  # every series aligns with the candles
    # NaN must never reach the JSON payload — warm-up rows become None, not NaN.
    for v in payload["rsi14"] + payload["sma200"]:
        assert v is None or isinstance(v, float)
    assert payload["overall"] in ("bullish", "bearish", "neutral")
    assert payload["signals"]


def test_analyze_empty_history_returns_empty_payload(monkeypatch):
    _stub_history(monkeypatch, pd.DataFrame())
    assert analyze("ZZZZ") == {
        "ticker": "ZZZZ", "candles": [], "signals": [], "overall": "neutral"
    }


def test_quick_signals_reads_trend_rsi_and_vs_sma200(monkeypatch):
    _stub_history(monkeypatch, make_ohlcv(np.linspace(100, 200, 300)))  # uptrend
    sig = quick_signals("aapl")
    assert sig["trend"] == "up"           # sma50 > sma200 in a clear uptrend
    assert 0 <= sig["rsi14"] <= 100
    assert sig["vs_sma200_pct"] > 0       # price well above the 200-day


def test_quick_signals_short_history_is_all_none(monkeypatch):
    _stub_history(monkeypatch, make_ohlcv(np.linspace(100, 110, 10)))  # < 15 rows
    assert quick_signals("aapl") == {
        "rsi14": None, "trend": None, "vs_sma200_pct": None,
        "support": None, "resistance": None,
    }


# A double bottom at ~100 (bounces at 100 and 101 — within cluster tolerance
# on the Low series), peaks at 120 and 118 (1.7% apart — beyond tolerance, so
# they stay separate zones). Price ends at 110, between the two sides.
DOUBLE_BOTTOM = [110.0, 106, 103, 100, 103, 107, 112, 116, 120, 117,
                 113, 108, 104, 101, 104, 109, 114, 118, 115, 111, 110]


def test_sr_levels_cluster_and_sides():
    df = make_ohlcv(DOUBLE_BOTTOM)
    sup, res = nearest_levels(sr_levels(df, wing=2), 110.0)
    assert sup[0]["touches"] == 2                            # double bottom merged
    assert sup[0]["level"] == pytest.approx(99.5, abs=0.1)   # mean of 99.00/99.99
    assert sup[0]["distance_pct"] < 0
    assert [r["touches"] for r in res] == [1, 1]             # 1.7%-apart highs split
    assert res[0]["level"] == pytest.approx(119.18, abs=0.1)
    assert res[0]["level"] < res[1]["level"]                 # nearest first
    assert res[0]["distance_pct"] > 0


def test_sr_levels_short_series_empty():
    assert sr_levels(make_ohlcv([100.0, 101.0, 102.0])) == []


def test_build_signals_reports_nearest_levels_row():
    df = compute_indicators(make_ohlcv(DOUBLE_BOTTOM))
    rows = [s for s in build_signals(df) if s["signal"] == "Levels"]
    assert len(rows) == 1 and rows[0]["tone"] == "neutral"
    assert "support" in rows[0]["detail"] and "resistance" in rows[0]["detail"]


def test_quick_signals_carries_nearest_levels(monkeypatch):
    _stub_history(monkeypatch, make_ohlcv(DOUBLE_BOTTOM))
    sig = quick_signals("aapl")
    assert sig["support"]["touches"] == 2
    assert sig["resistance"]["level"] == pytest.approx(119.18, abs=0.1)


def test_analyze_carries_support_resistance(monkeypatch):
    _stub_history(monkeypatch, make_ohlcv(np.linspace(100, 200, 300)))
    payload = analyze("AAPL")
    assert "support" in payload and "resistance" in payload
    for lv in payload["support"] + payload["resistance"]:
        assert {"level", "touches", "last_touch", "distance_pct"} <= set(lv)
