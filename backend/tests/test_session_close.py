"""The extended-hours layer: session + last-completed-close per quote.

_session_and_close derives the market session ("pre"/"regular"/"post"/
"closed") and the official close without exchange calendars — from the gap
between the prepost and regular-hours minute frames, the bar's age, and the
daily frame — plus the print's RAW label (the same minus the freshness
rule). close_state pence-normalizes it, holdings and watchlist rows carry
it along with the "extended" badge (extended_state: the raw label, even
stale), the day change switches to the official close once the session is
closed (day_reference_price), and the digests label extended prints so the
advisor never reads a pre-market move as a regular-session one.
"""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.models import NewsArticle, Transaction, TxType, WatchlistItem
from app.services import daily_brief, market_data
from app.services import portfolio as engine
from app.services.advisor import build_digest
from app.services.quotes import close_state, day_reference_price, extended_state, quote_state

TZ = "America/New_York"


def series(*pairs: tuple[str, float]) -> pd.Series:
    idx = pd.DatetimeIndex([pd.Timestamp(ts, tz=TZ) for ts, _ in pairs])
    return pd.Series([v for _, v in pairs], index=idx)


def daily(*pairs: tuple[str, float]) -> pd.Series:
    idx = pd.DatetimeIndex([pd.Timestamp(ts, tz=TZ) for ts, _ in pairs])
    return pd.Series([v for _, v in pairs], index=idx)


def test_premarket_of_a_new_day():
    """Minute frame opens a newer date than the regular frame -> pre (while
    the print is fresh); the close is yesterday's final daily bar."""
    m = series(("2026-07-30 08:10", 437.6))
    r = series(("2026-07-29 15:59", 412.1))
    d = daily(("2026-07-28", 408.0), ("2026-07-29", 412.35))
    session, close, raw = market_data._session_and_close(
        m, r, d, now=pd.Timestamp("2026-07-30 08:11", tz=TZ)
    )
    assert session == "pre"
    assert raw == "pre"
    assert close == pytest.approx(412.35)


def test_after_hours_same_date():
    """Prepost prints past the regular frame on the same date -> post (while
    the print is fresh); the close is TODAY's final bar (differs from the
    prev_close day anchor)."""
    m = series(("2026-07-29 17:30", 411.0))
    r = series(("2026-07-29 15:59", 412.1))
    d = daily(("2026-07-28", 408.0), ("2026-07-29", 412.35))
    session, close, raw = market_data._session_and_close(
        m, r, d, now=pd.Timestamp("2026-07-29 17:31", tz=TZ)
    )
    assert session == "post"
    assert raw == "post"
    assert close == pytest.approx(412.35)


def test_overnight_and_weekend_read_closed_not_post():
    """Hours after close (or all weekend) the prepost frame still ends with
    the last session's final post print — but that print is STALE, and
    labeling it "post" told resting market orders the open had happened
    all night and all weekend. Stale prints read closed; the close is
    still that session's daily bar. The RAW label keeps saying what the
    print is (post), which is what the rows badge — the freshness rule
    only governs `session`."""
    m = series(("2026-07-24 19:59", 600.0))  # Friday's final AH print
    r = series(("2026-07-24 15:59", 412.1))
    d = daily(("2026-07-23", 408.0), ("2026-07-24", 412.35))
    for when in ("2026-07-24 23:00", "2026-07-25 10:00", "2026-07-26 18:00"):
        session, close, raw = market_data._session_and_close(
            m, r, d, now=pd.Timestamp(when, tz=TZ)
        )
        assert session == "closed", when
        assert raw == "post", when
        assert close == pytest.approx(412.35)


def test_live_regular_session_uses_the_prior_daily_bar_as_close():
    now = pd.Timestamp.now(tz=TZ)
    ts = now.strftime("%Y-%m-%d %H:%M")
    m = series((ts, 100.5))
    r = series((ts, 100.5))
    d = daily(
        ((now - pd.Timedelta(days=1)).strftime("%Y-%m-%d"), 99.0),
        (now.strftime("%Y-%m-%d"), 100.5),  # today, in progress
    )
    session, close, raw = market_data._session_and_close(m, r, d)
    assert session == "regular"
    assert raw == "regular"
    assert close == pytest.approx(99.0)


def test_one_bar_fetch_skew_is_not_after_hours():
    """The prepost batch lands seconds after the regular one and may carry
    one extra in-progress bar — inside EXT_MIN_GAP that stays regular."""
    now = pd.Timestamp.now(tz=TZ)
    m = series((now.strftime("%Y-%m-%d %H:%M"), 100.6))
    r = series(((now - pd.Timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M"), 100.5))
    d = daily((now.strftime("%Y-%m-%d"), 100.6))
    session, _, raw = market_data._session_and_close(m, r, d)
    assert session == "regular"
    assert raw == "regular"


def test_stale_bars_read_closed_with_the_final_close():
    """An EU name in the evening: both frames end at the (same) last regular
    bar, hours old -> closed; the daily bar is final, so it IS the close."""
    m = series(("2026-07-29 11:29", 1138.6))
    r = series(("2026-07-29 11:29", 1138.6))
    d = daily(("2026-07-28", 1120.0), ("2026-07-29", 1138.6))
    session, close, raw = market_data._session_and_close(m, r, d)
    assert session == "closed"
    assert raw == "regular"  # a stale regular-hours print is no extended print
    assert close == pytest.approx(1138.6)


def test_no_minute_data_is_underivable():
    d = daily(("2026-07-29", 100.0))
    assert market_data._session_and_close(None, None, d) == (None, None, None)


def test_missing_regular_frame_still_yields_a_close():
    m = series(("2026-07-29 11:29", 1138.6))
    d = daily(("2026-07-28", 1120.0), ("2026-07-29", 1138.6))
    session, close, raw = market_data._session_and_close(m, None, d)
    assert session is None
    assert raw is None
    assert close == pytest.approx(1138.6)


# ---------- the extended badge and the closed-session day change ----------


def test_extended_state_is_the_raw_label_even_when_stale():
    """The badge says what the print IS, stale or not — a weekend still
    shows Friday's after-hours print — and nothing for a regular print, a
    missing price, or an extended print equal to the close."""
    weekend = {"price": 600.0, "close": 412.35, "session": "closed",
               "print_session": "post"}
    assert extended_state(weekend) == "post"
    live_pre = {"price": 437.6, "close": 412.35, "session": "pre",
                "print_session": "pre"}
    assert extended_state(live_pre) == "pre"
    assert extended_state({**live_pre, "price": 412.35}) is None  # == close
    # Yahoo's daily closes are float32-noisy (703.28 comes back as
    # 703.280029296875) while the print is a decimal: the same print, not
    # an after-hours move; one real tick away still flags.
    assert extended_state({**live_pre, "price": 703.28, "close": 703.280029296875}) is None
    assert extended_state({**live_pre, "price": 703.27, "close": 703.280029296875}) == "pre"
    assert extended_state({**live_pre, "close": None}) == "pre"    # close unknown
    assert extended_state({**live_pre, "price": None}) is None
    assert extended_state({"price": 100.0, "close": 99.0, "session": "closed",
                           "print_session": "regular"}) is None
    assert extended_state({"price": 100.0, "prev_close": 99.0}) is None  # old entry


def test_closed_session_day_change_is_the_official_move():
    """Once the session is closed the day change is close vs prev_close —
    the last completed session's official move — not the stale after-hours
    print against it (the weekend showed Friday's AH print vs Thursday's
    close). Live prints keep measuring the print itself."""
    assert day_reference_price("closed", 412.35, 600.0) == 412.35
    assert day_reference_price("closed", None, 600.0) == 600.0
    for live in ("pre", "regular", "post", None):
        assert day_reference_price(live, 412.35, 600.0) == 600.0

    weekend = {"price": 600.0, "prev_close": 408.0, "close": 412.35,
               "session": "closed", "print_session": "post"}
    _, price, day_pct = quote_state("AAPL", weekend)
    assert price == pytest.approx(600.0)
    assert day_pct == pytest.approx((412.35 / 408.0 - 1) * 100)
    _, _, live_pct = quote_state("AAPL", {**weekend, "session": "post"})
    assert live_pct == pytest.approx((600.0 / 408.0 - 1) * 100)
    # Pence names normalize both sides the same way.
    _, _, pence = quote_state(
        "VOD.L", {"price": 2600.0, "prev_close": 2500.0, "close": 2650.0,
                  "session": "closed"}, {"currency": "GBp"},
    )
    assert pence == pytest.approx(6.0)


def test_close_state_normalizes_pence_and_tolerates_old_entries():
    close, session = close_state(
        "VOD.L", {"close": 2650.0, "session": "post"}, {"currency": "GBp"}
    )
    assert close == pytest.approx(26.50)
    assert session == "post"
    # Pre-upgrade cache entries / test stubs lack the keys entirely.
    assert close_state("AAPL", {"price": 1.0, "prev_close": 1.0}) == (None, None)


# ---------- the fields ride the APIs and digests ----------


def _buy(ticker: str) -> Transaction:
    return Transaction(ticker=ticker, type=TxType.BUY, date=date(2025, 1, 10),
                       quantity=10, price=100, fees=1)


def test_holdings_carry_close_and_session(db_session, stub_market):
    stub_market["quotes"] = {
        "AAPL": {"price": 180.0, "prev_close": 178.0, "close": 178.0,
                 "session": "pre", "print_session": "pre"},
    }
    stub_market["info"] = {"AAPL": {"shortName": "Apple", "sector": "Technology",
                                    "currency": "USD"}}
    holdings = engine.build_holdings([_buy("AAPL")], "USD")
    assert holdings[0].last_close == pytest.approx(178.0)
    assert holdings[0].session == "pre"
    assert holdings[0].extended == "pre"


def test_holdings_and_card_agree_on_a_closed_session(db_session, stub_market):
    """Weekend: AAPL's Friday AH print sits below Friday's close. The row's
    day change is Friday's official move, the badge still says post, and
    the Today card's amount is qty x (close - prev) — not the AH drift —
    while a name without a close keeps measuring its print."""
    stub_market["quotes"] = {
        "AAPL": {"price": 100.0, "prev_close": 98.0, "close": 102.0,
                 "session": "closed", "print_session": "post"},
        "MSFT": {"price": 210.0, "prev_close": 200.0},  # daily-only fallback
    }
    stub_market["info"] = {
        "AAPL": {"shortName": "Apple", "sector": "Technology", "currency": "USD"},
        "MSFT": {"shortName": "Microsoft", "sector": "Technology", "currency": "USD"},
    }
    txs = [_buy("AAPL"), _buy("MSFT")]
    holdings = {h.ticker: h for h in engine.build_holdings(txs, "USD")}
    assert holdings["AAPL"].day_change_pct == pytest.approx((102 / 98 - 1) * 100)
    assert holdings["AAPL"].extended == "post"
    assert holdings["AAPL"].last_price == pytest.approx(100.0)  # the print itself
    assert holdings["MSFT"].day_change_pct == pytest.approx(5.0)
    assert holdings["MSFT"].extended is None

    s = engine.build_summary(txs, "USD")
    # AAPL 10 x (102 - 98) = 40; MSFT 10 x (210 - 200) = 100.
    assert s.day_change == pytest.approx(140.0)
    assert s.day_change_pct == pytest.approx(140 / (980 + 2000) * 100, abs=0.01)
    assert s.total_value == pytest.approx(1000 + 2100)  # still valued at the print


def test_watchlist_rows_carry_close_and_session(db_session, stub_market, stub_signals):
    from app.routers.watchlist import quotes as watchlist_quotes

    db_session.add(WatchlistItem(ticker="NVDA", target_price=100))
    db_session.commit()
    stub_market["quotes"] = {
        "NVDA": {"price": 121.0, "prev_close": 119.0, "close": 119.0,
                 "session": "closed", "print_session": "post"},  # stale AH print
    }
    row = watchlist_quotes(db_session)[0]
    assert row["last_close"] == pytest.approx(119.0)
    assert row["session"] == "closed"
    assert row["extended"] == "post"
    assert row["day_change_pct"] == pytest.approx(0.0)  # close vs prev_close


def test_digest_labels_extended_prints(db_session, stub_market):
    db_session.add(WatchlistItem(ticker="NVDA", target_price=100))
    db_session.commit()
    stub_market["quotes"] = {
        "AAPL": {"price": 185.0, "prev_close": 178.0, "close": 178.0,
                 "session": "pre"},
        "NVDA": {"price": 121.0, "prev_close": 119.0, "close": 119.0,
                 "session": "post"},
    }
    stub_market["info"] = {"AAPL": {"shortName": "Apple", "sector": "Technology",
                                    "currency": "USD"}}
    db_session.add(_buy("AAPL"))
    db_session.commit()

    digest = build_digest(db_session)

    assert "last 185.00 (pre-market print; last close 178.00)" in digest
    assert "last 121.00 USD (after-hours print; last close 119.00)" in digest


def test_digest_regular_session_stays_unlabeled(db_session, stub_market):
    stub_market["quotes"] = {
        "AAPL": {"price": 180.0, "prev_close": 178.0, "close": 178.0,
                 "session": "regular"},
    }
    stub_market["info"] = {"AAPL": {"shortName": "Apple", "sector": "Technology",
                                    "currency": "USD"}}
    db_session.add(_buy("AAPL"))
    db_session.commit()
    digest = build_digest(db_session)
    assert "print; last close" not in digest
    assert "last 180.00 | value" in digest


def test_daily_brief_tape_notes_premarket(db_session, stub_market):
    db_session.add_all([
        _buy("AAPL"),
        NewsArticle(
            ticker="MARKET", url="https://m.example/1", title="Fed holds",
            content="macro", sentiment="neutral", sentiment_score=0.0,
            analyzed_at=datetime.now(timezone.utc),
        ),
        NewsArticle(
            ticker="AAPL", url="https://a.example/1", title="Chips rally",
            content="c", sentiment="bullish", sentiment_score=0.6,
            fetched_at=datetime.now(timezone.utc) - timedelta(hours=3),
        ),
    ])
    db_session.commit()
    stub_market["quotes"] = {
        "AAPL": {"price": 185.0, "prev_close": 178.0, "close": 178.0,
                 "session": "pre"},
    }
    stub_market["info"] = {"AAPL": {"shortName": "Apple", "sector": "Technology",
                                    "currency": "USD"}}

    pack = daily_brief.compose(db_session)

    assert "TODAY'S TAPE" in pack
    assert "some moves are live pre-market prints" in pack
