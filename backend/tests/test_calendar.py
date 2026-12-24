"""Calendar feed: window filtering, source flags, advisor deadlines."""
import json
from datetime import date, datetime, time, timedelta, timezone

from app.models import AdviceCall, Setting, Transaction, TxType, WatchlistItem
from app.services import calendar as cal
from app.services.clock import local_date_of_utc


def seed(db, cache: dict | None = None):
    db.add_all(
        [
            Transaction(ticker="AAPL", type=TxType.BUY, date=date(2025, 1, 2),
                        quantity=1, price=100),
            WatchlistItem(ticker="NVDA", target_price=None),
        ]
    )
    if cache is not None:
        db.add(Setting(key="earnings_calendar", value=json.dumps(cache)))
    db.commit()


def test_events_windowed_flagged_and_sorted(db_session):
    today = date.today()
    in_5 = (today + timedelta(days=5)).isoformat()
    in_10 = (today + timedelta(days=10)).isoformat()
    beyond = (today + timedelta(days=90)).isoformat()
    seed(
        db_session,
        cache={
            "fetched_at": "2000-01-01T00:00:00",
            "events": {
                "AAPL": [in_10, beyond],   # beyond the 60d window: dropped
                "NVDA": [in_5],
                "GHOST": [in_5],           # neither held nor watched: dropped
            },
            "dividends": {
                "AAPL": {"ex": in_5, "pay": beyond},
                "NVDA": {"ex": in_5},      # not held: dividends are held-only
            },
        },
    )
    out = cal.build_calendar(db_session)
    events = out["events"]

    earn = [e for e in events if e["kind"] == "earnings"]
    assert {(e["ticker"], e["date"], e["held"]) for e in earn} == {
        ("AAPL", in_10, True),
        ("NVDA", in_5, False),
    }
    div = [e for e in events if e["kind"] == "dividend"]
    assert len(div) == 1 and div[0]["ticker"] == "AAPL" and div[0]["est"] is True
    assert div[0]["date"] == in_5 and "ex-dividend" in div[0]["label"]
    # sorted by date
    assert [e["date"] for e in events] == sorted(e["date"] for e in events)


def test_macro_rows_only_inside_window(db_session):
    seed(db_session, cache=None)
    out = cal.build_calendar(db_session, days=3650, past_days=0)  # all future
    labels = {e["label"] for e in out["events"] if e["kind"] == "macro"}
    # Future entries appear; the table itself holds only published dates.
    future = {l for d, l in cal.MACRO_EVENTS if date.fromisoformat(d) >= date.today()}
    assert labels == future

    # The history leg surfaces already-released rows too.
    wide = cal.build_calendar(db_session, days=0, past_days=3650)
    released = {e["label"] for e in wide["events"] if e["kind"] == "macro"}
    assert released == {
        l for d, l in cal.MACRO_EVENTS if date.fromisoformat(d) <= date.today()
    }

    narrow = cal.build_calendar(db_session, days=0, past_days=0)
    assert all(
        e["date"] == date.today().isoformat()
        for e in narrow["events"]
        if e["kind"] == "macro"
    )


def _next_weekday(start: date, weekday: int) -> date:
    """First date on/after ``start`` falling on ``weekday`` (0 = Monday)."""
    return start + timedelta(days=(weekday - start.weekday()) % 7)


def _call(**kw) -> AdviceCall:
    base = dict(report_id=1, kind="moves", size_hint="", rationale="",
                times_affirmed=1, currency="USD")
    base.update(kw)
    if "last_affirmed_at" not in base:
        base["last_affirmed_at"] = base["created_at"]
    return AdviceCall(**base)


def test_advisor_rows_one_per_call_in_the_scorecards_states(db_session):
    """WP2 (2026-09-06 review, U8/E5): one row per call, in the very state
    the scorecard shows — an open call on its act-by day worded as the
    action, a resolved call on the day it resolved with the outcome. No
    more "stated event day" / "verdict freezes" pairs."""
    seed(db_session, cache=None)
    now = datetime.now(timezone.utc)
    affirmed = now - timedelta(days=1)
    open_call = _call(created_at=now - timedelta(days=3), last_affirmed_at=affirmed,
                      ticker="AAPL", action="trim", size_hint="to 3%", level=121.0,
                      times_affirmed=2)
    withdrawn = _call(created_at=now - timedelta(days=10), ticker="NVDA", action="buy",
                      reversed_at=now - timedelta(days=3))
    stood_down = _call(created_at=now - timedelta(days=12), ticker="MSFT", action="buy",
                       superseded_at=now - timedelta(days=5))
    db_session.add_all([open_call, withdrawn, stood_down])
    db_session.commit()

    events = cal.build_calendar(db_session)["events"]
    adv = {e["ticker"]: e for e in events if e["kind"] == "advisor"}
    assert set(adv) == {"AAPL", "NVDA", "MSFT"}
    assert not any("freezes" in e["label"] or "stated event" in e["label"] for e in events)

    act_by = local_date_of_utc(affirmed) + timedelta(days=14)  # 14 days from the LAST affirmation
    shown, stated = cal._trading_day(act_by)
    row = adv["AAPL"]
    assert row["date"] == shown.isoformat()
    assert row["label"] == f"AAPL trim to 3% ⚓ 121.00 — last day to act{stated}"
    assert row["status"] == "open" and row["act_by"] == act_by.isoformat()
    assert row["held"] is True and row["call_id"] == open_call.id
    assert (row["action"], row["size"], row["level"]) == ("trim", "to 3%", 121.0)

    shown, stated = cal._trading_day((now - timedelta(days=3)).date())
    assert adv["NVDA"]["date"] == shown.isoformat()
    assert adv["NVDA"]["label"] == (
        f"NVDA buy — withdrawn — the adviser called the other way{stated}"
    )
    assert adv["NVDA"]["status"] == "reversed"

    shown, stated = cal._trading_day((now - timedelta(days=5)).date())
    assert adv["MSFT"]["date"] == shown.isoformat()
    assert adv["MSFT"]["label"] == f"MSFT buy — stood down{stated}"
    assert adv["MSFT"]["status"] == "superseded"


def test_advisor_weekend_act_by_shows_on_the_preceding_friday(db_session):
    """The follow window can end on a Saturday; the calendar shows it on
    the Friday before, saying which day was stated. The stored call keeps
    its dates."""
    seed(db_session, cache=None)
    saturday = _next_weekday(date.today() + timedelta(days=7), 5)
    # Noon on the host's clock, so the local day is that day in any zone.
    affirmed = datetime.combine(saturday - timedelta(days=14), time(12)).astimezone(timezone.utc)
    call = _call(created_at=affirmed - timedelta(days=2), last_affirmed_at=affirmed,
                 ticker="AAPL", action="trim")
    db_session.add(call)
    db_session.commit()

    adv = [e for e in cal.build_calendar(db_session)["events"] if e["kind"] == "advisor"]
    assert len(adv) == 1
    assert adv[0]["date"] == (saturday - timedelta(days=1)).isoformat()
    assert adv[0]["label"] == f"AAPL trim — last day to act (stated {saturday:%a %-d %b})"
    assert adv[0]["act_by"] == saturday.isoformat()
    stored = db_session.query(AdviceCall).filter_by(ticker="AAPL").one()
    assert local_date_of_utc(stored.last_affirmed_at) == saturday - timedelta(days=14)


def test_advisor_followed_and_missed_rows(db_session):
    """A call followed while its act-by day is still ahead has no deadline
    left — no row; once the day passes it shows the outcome. An open call
    whose window closed unacted shows as missed on that day."""
    seed(db_session, cache=None)
    now = datetime.now(timezone.utc)
    today = date.today()
    fresh = _call(created_at=now - timedelta(days=2), ticker="NVDA", action="buy")
    old_affirmed = now - timedelta(days=20)
    done = _call(created_at=now - timedelta(days=25), last_affirmed_at=old_affirmed,
                 ticker="AAPL", action="trim", size_hint="half")
    missed = _call(created_at=now - timedelta(days=20), ticker="MSFT", action="exit")
    db_session.add_all([
        fresh, done, missed,
        Transaction(ticker="NVDA", type=TxType.BUY, date=today - timedelta(days=1),
                    quantity=1, price=100),
        Transaction(ticker="AAPL", type=TxType.SELL, date=today - timedelta(days=22),
                    quantity=0.5, price=100),
    ])
    db_session.commit()

    adv = {e["ticker"]: e for e in cal.build_calendar(db_session)["events"]
           if e["kind"] == "advisor"}
    assert "NVDA" not in adv

    act_by = local_date_of_utc(old_affirmed) + timedelta(days=14)
    shown, stated = cal._trading_day(act_by)
    assert adv["AAPL"]["date"] == shown.isoformat()
    assert adv["AAPL"]["label"] == f"AAPL trim half — followed ✓{stated}"
    assert adv["AAPL"]["status"] == "followed"

    act_by = local_date_of_utc(now - timedelta(days=20)) + timedelta(days=14)
    shown, stated = cal._trading_day(act_by)
    assert adv["MSFT"]["date"] == shown.isoformat()
    assert adv["MSFT"]["label"] == f"MSFT exit — follow window closed unacted{stated}"
    assert adv["MSFT"]["status"] == "missed"


def test_parse_day_defensive():
    assert cal._parse_day("nonsense") is None
    assert cal._parse_day(-5) is None
    assert cal._parse_day(0) is None
    epoch_tomorrow = int(
        datetime.now(tz=timezone.utc).timestamp()
    ) + 86_400
    assert cal._parse_day(epoch_tomorrow) is not None
    assert cal._parse_day("1999-01-01") is None  # far outside the reach


# --- the history leg and its tap-open earnings card ---


def test_past_events_inside_past_window(db_session):
    today = date.today()
    ago_5 = (today - timedelta(days=5)).isoformat()
    ago_90 = (today - timedelta(days=90)).isoformat()
    seed(
        db_session,
        cache={
            "fetched_at": "2000-01-01T00:00:00",
            "events": {"AAPL": [ago_5, ago_90]},  # 90d back: outside past_days
        },
    )
    out = cal.build_calendar(db_session)
    assert out["past_days"] == cal.PAST_DAYS
    assert out["today"] == today.isoformat()
    earn = [(e["ticker"], e["date"]) for e in out["events"] if e["kind"] == "earnings"]
    assert earn == [("AAPL", ago_5)]


def transcript_row(db, ticker="AAPL", quarter="2026Q2", day="2026-08-13",
                   summary="- Fine quarter."):
    from app.models import NewsArticle

    art = NewsArticle(
        ticker=ticker,
        url=f"av-transcript://{ticker}/{quarter}",
        title=f"{ticker} earnings call transcript — {quarter}",
        content="CEO: text",
        summary=summary,
        published_at=datetime.fromisoformat(day),
    )
    db.add(art)
    db.commit()
    return art


def test_earnings_detail_via_fiscal_quarter(db_session):
    seed(
        db_session,
        cache={
            "fetched_at": "2000-01-01T00:00:00",
            "events": {"AAPL": ["2026-08-13"]},
            "fiscal_ends": {"AAPL": {"2026-08-13": "2026-06-30"}},
        },
    )
    art = transcript_row(db_session)
    out = cal.earnings_detail(db_session, "aapl", "2026-08-13")
    assert out["has_transcript"] is True
    assert out["quarter"] == "2026Q2"
    assert out["summary"] == "- Fine quarter."
    assert out["article_id"] == art.id


def test_earnings_detail_falls_back_to_published_day(db_session):
    # Cache no longer knows the pair (pruned) — the stored transcript's own
    # publish date still resolves it.
    seed(db_session, cache=None)
    transcript_row(db_session, summary=None)
    out = cal.earnings_detail(db_session, "AAPL", "2026-08-13")
    assert out["has_transcript"] is True
    assert out["quarter"] == "2026Q2"
    assert out["summary"] is None  # stored but not summarized yet


def test_earnings_detail_honest_when_absent(db_session):
    seed(db_session, cache=None)
    out = cal.earnings_detail(db_session, "AAPL", "2026-05-01")
    assert out == {
        "ticker": "AAPL",
        "date": "2026-05-01",
        "quarter": None,
        "has_transcript": False,
        "summary": None,
        "article_id": None,
        "title": None,
    }


def test_the_page_gets_whole_months(db_session):
    seed(db_session, cache=None)
    out = cal.build_calendar(db_session, months=True)
    start, end = date.fromisoformat(out["start"]), date.fromisoformat(out["end"])
    today = date.today()
    assert start.day == 1 and start <= today - timedelta(days=cal.PAST_DAYS)
    assert (end + timedelta(days=1)).day == 1 and end >= today + timedelta(days=cal.WINDOW_DAYS)
    assert cal.whole_months(date(2024, 2, 9), date(2024, 12, 30)) == (date(2024, 2, 1), date(2024, 12, 31))
    assert cal.whole_months(date(2024, 1, 31), date(2024, 2, 1)) == (date(2024, 1, 1), date(2024, 2, 29))
