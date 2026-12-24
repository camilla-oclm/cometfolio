"""WP4 — cadence and noise (2026-09-06 Advisor review U5 / U11 / U17 / E8 /
E9 / E11 / E14, decisions D1 and D4).

D1: one lens pass per MARKET day plus triggers — a weekend press after
Friday's report skips (a trade, a dispute, a note, a flip or a big move
still wake a lens), Monday runs; a quiet lens says what still stands; a
weekend run is the plan for the next session. U11: the review desk's
verdict is a badge on the call, read from its bottom line. D4: discovery
runs weekly in the chain and "not now" rides back as a soft pattern.
"""
from datetime import date, datetime, timedelta, timezone

import pytest

from app.models import Candidate, Transaction, TxType, WatchlistItem
from app.routers.advisor import get_material
from app.services import advice, advisor, discovery, market_data, orchestrator
from app.services.clock import local_date_of_utc
from tests.test_advisor import seed_portfolio, seed_prev_report
from tests.test_decide_act import _call, closes_frame, hold, stub_closes
from tests.test_orchestrator import factory, stages  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


def _freeze(monkeypatch, day: date) -> None:
    class Frozen(date):
        @classmethod
        def today(cls):
            return day

    monkeypatch.setattr(advisor, "date", Frozen)


# ---------- D1: a new MARKET day, not a new calendar day ----------


def test_trading_day_helpers():
    thu, fri, sat, sun, mon = (date(2026, 9, d) for d in (3, 4, 5, 6, 7))
    assert advisor._trading_day_between(fri, sat) is False
    assert advisor._trading_day_between(fri, sun) is False
    assert advisor._trading_day_between(fri, mon) is True
    assert advisor._trading_day_between(thu, sat) is True  # Friday's session is unseen
    assert advisor._trading_day_between(mon, mon) is False
    assert advisor.last_trading_day(sun) == fri and advisor.last_trading_day(mon) == mon
    assert advisor.next_trading_day(fri) == mon and advisor.next_trading_day(sat) == mon


def test_weekend_after_fridays_report_skips_unless_a_trigger(db_session, stub_market, monkeypatch):
    seed_portfolio(db_session, stub_market)
    # The seeds are recorded "now": pin their stamps before the Friday
    # report below, or the test rots once the real calendar passes it (it
    # did on 2026-09-14 — "3 trade(s) recorded since 2026-09-11", then the
    # watchlist row).
    pinned = datetime(2026, 9, 1, 10, 0)
    db_session.query(Transaction).update({Transaction.created_at: pinned})
    db_session.query(WatchlistItem).update({WatchlistItem.added_at: pinned})
    db_session.commit()
    prev_at = datetime(2026, 9, 11, 18, 0, tzinfo=timezone.utc)  # a Friday evening (after the seeds)
    seed_prev_report(db_session, "moves", prev_at)
    seed_prev_report(db_session, "review", prev_at)
    _freeze(monkeypatch, date(2026, 9, 13))  # Sunday
    assert advisor.material_change(db_session, "moves") is None
    assert advisor.material_change(db_session, "review") is None

    # The skip note says why and what still stands (U5's one-line outcome).
    _call(db_session, "MSFT", "trim", days_ago=5, size_hint="to 2%")
    note = advisor.skip_note(db_session, "moves")
    assert note.startswith("Weekend — markets are closed, nothing material since 2026-09-11 · open: MSFT trim (")
    assert note.endswith("sessions left)")

    # A trade recorded on Saturday wakes the lens on the weekend all the same.
    db_session.add(Transaction(ticker="AAPL", type=TxType.BUY, date=date(2026, 9, 12), quantity=1,
                               price=1, created_at=datetime(2026, 9, 12, 10, 0)))
    db_session.commit()
    assert "trade(s) recorded" in advisor.material_change(db_session, "moves")
    db_session.query(Transaction).filter(Transaction.date == date(2026, 9, 12)).delete()
    db_session.commit()
    assert advisor.material_change(db_session, "moves") is None

    # Monday brings a session.
    _freeze(monkeypatch, date(2026, 9, 14))
    assert advisor.material_change(db_session, "review") == (
        "a new market day since the last review report (2026-09-11)"
    )
    # A Thursday report pressed on Saturday: Friday's close is unseen — runs.
    seed_prev_report(db_session, "review", datetime(2026, 9, 17, 18, 0, tzinfo=timezone.utc))
    _freeze(monkeypatch, date(2026, 9, 19))
    assert "new market day" in advisor.material_change(db_session, "review")


def test_open_book_line_names_the_calls_most_urgent_first(db_session, monkeypatch):
    assert advisor.open_book_line(db_session) == ""
    hold(db_session, "MRK")
    hold(db_session, "MSFT")
    _call(db_session, "MSFT", "trim", days_ago=2)
    _call(db_session, "MRK", "exit", days_ago=8)
    today = date.today()
    line = advisor.open_book_line(db_session, today)
    assert line.startswith("MRK exit (") and ", MSFT trim (" in line
    # Sessions count weekdays strictly after today up to the act-by day.
    # Anchored to this week's Monday, not a fixed date: the act-by day can't
    # fall before the call's created_at (now), so a fixed Monday drifts once
    # it is more than 14 days old.
    monday = today - timedelta(days=today.weekday())
    call = _call(db_session, "AAPL", "trim", days_ago=0)
    # Noon on the host's clock (stored as naive UTC): Monday in any zone.
    call.last_affirmed_at = (
        datetime(monday.year, monday.month, monday.day, 12, 0).astimezone(timezone.utc).replace(tzinfo=None)
    )
    db_session.commit()
    hold(db_session, "AAPL")
    line = advisor.open_book_line(db_session, monday)
    assert "AAPL trim (10 sessions left)" in line  # 14 days → the Monday two weeks on, 10 weekdays after


def test_weekend_digest_opens_with_the_plan_line(db_session, stub_market, monkeypatch):
    seed_portfolio(db_session, stub_market)
    _freeze(monkeypatch, date(2026, 9, 6))  # Sunday
    digest = advisor.build_digest(db_session, "moves")
    head = digest.splitlines()
    assert head[0].startswith("PORTFOLIO DIGEST — 2026-09-06")
    assert head[1] == (
        "WEEKEND — Sunday 2026-09-06: markets are closed; the newest closes are Friday "
        "2026-09-04's. This report is the plan for the next session, Monday 2026-09-07: "
        "state every order for that open and date every window from it."
    )
    assert advisor.digest_context(digest)["digest_as_of"] == "2026-09-06"
    assert "When the digest opens with a WEEKEND line" in advisor._SHARED_RULES
    _freeze(monkeypatch, date(2026, 9, 8))  # Tuesday
    assert "WEEKEND —" not in advisor.build_digest(db_session, "moves")


def test_material_endpoint_words_run_or_skip(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    out = get_material(db_session)
    assert {l.kind for l in out.lenses} == {"review", "moves", "journal"}
    assert all(l.material == f"first {l.kind} report" and l.note == "" for l in out.lenses)
    now = datetime.now(timezone.utc)
    for kind in ("review", "moves", "journal"):
        seed_prev_report(db_session, kind, now)
    out = get_material(db_session)
    by = {l.kind: l for l in out.lenses}
    assert by["review"].material is None
    assert by["review"].note.startswith(("Nothing material since", "Weekend"))
    assert by["journal"].material is None
    assert by["journal"].note.startswith("Quarterly letter - next due")
    assert out.weekend == (date.today().weekday() >= 5)


# ---------- U11: the review desk's verdict as a badge ----------

REVIEW = """## Read
prose

## Bottom line
Thirty-second read: quiet.

agree: MRK (Merck) exit — window ends Thursday; still unexecuted.

**dispute:** Adidas (ADS.DE) — the level is stale; re-examine the size.

- agree: MSFT trim
watch: SBUX's Wednesday print — a miss re-prices the sleeve.
agree: THE — nonsense
agree: MRK — a second line is ignored
"""


def test_parse_review_verdicts():
    v = advice.parse_review_verdicts(REVIEW)
    assert v["MRK"] == ("agree", "MRK (Merck) exit — window ends Thursday; still unexecuted.")
    assert v["ADS.DE"] == ("dispute", "Adidas (ADS.DE) — the level is stale; re-examine the size.")
    assert v["MSFT"] == ("agree", "MSFT trim")
    assert "SBUX" not in v and "THE" not in v
    assert advice.parse_review_verdicts("## Bottom line\nNothing to flag.") == {}
    assert advice.parse_review_verdicts("no bottom line at all") == {}


def test_open_rows_wear_the_latest_reviews_verdict(db_session, monkeypatch):
    hold(db_session, "MRK")
    hold(db_session, "MSFT")
    stub_closes(monkeypatch, closes_frame(10, {"MRK": (30.0, 28.0), "MSFT": (300.0, 310.0)}))
    _call(db_session, "MRK", "exit", days_ago=5)
    review = seed_prev_report(
        db_session, "review", datetime.now(timezone.utc) - timedelta(days=1), content=REVIEW
    )
    _call(db_session, "MSFT", "trim", days_ago=0)  # made after the review — not judged by it
    rows, _, _ = advice.scorecard(db_session)
    by = {r.ticker: r for r in rows}
    assert by["MRK"].review_verdict == "agree"
    assert by["MRK"].review_verdict_text.startswith("MRK (Merck) exit")
    assert by["MRK"].review_report_id == review.id and by["MRK"].reviewed_at == review.created_at
    assert by["MSFT"].review_verdict is None and by["MSFT"].review_report_id is None


def test_review_verdict_section_dates_by_local_day(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    stamp = datetime(2026, 9, 4, 23, 30, tzinfo=timezone.utc)
    seed_prev_report(db_session, "review", stamp, content="## Bottom line\nagree: AAPL hold")
    section = advisor._review_verdict_sections(db_session)
    assert section[1].startswith(
        f"REVIEW DESK VERDICT ({local_date_of_utc(datetime(2026, 9, 4, 23, 30)).isoformat()} —"
    )


# ---------- E11: the run summary words each skip ----------


def test_skip_tags():
    assert orchestrator._skip_tag("Nothing material since 2026-09-07 · open: MRK exit") == "nothing material"
    assert orchestrator._skip_tag("Weekend — markets are closed, nothing material since 2026-09-04") == "weekend, nothing material"
    assert orchestrator._skip_tag("Quarterly letter - next due 2026-10-01") == "journal not due"
    assert orchestrator._skip_tag("Sentiment flips already re-ran this lens today") == "flip re-run spent"
    assert orchestrator._skip_tag("Today's brief is 1.2h old — rewritten after 4h") == "brief still fresh"
    assert orchestrator._skip_tag("Last scan was 2.1 days ago — one scan per week in the chain") == "discovery not due"
    assert orchestrator._skip_tag(None) == "skipped"


def test_run_summary_names_every_skip_reason(factory, stages, monkeypatch):  # noqa: F811
    notes = {
        "journal": "Quarterly letter - next due 2026-10-01",
        "review": "Nothing material since 2026-09-07 · open: MRK exit (2 sessions left)",
    }
    monkeypatch.setattr(
        advisor, "material_change", lambda db, kind: None if kind in notes else "go"
    )
    monkeypatch.setattr(advisor, "skip_note", lambda db, kind: notes[kind])
    orchestrator._init_state()
    orchestrator._process(factory)
    snap = orchestrator.snapshot()
    assert snap["state"] == "done"
    assert snap["message"] == "Done — 4 of 6 steps ran, 2 skipped (nothing material, journal not due)."


# ---------- D4: weekly discovery, "not now" as a soft pattern ----------


def test_discovery_cadence_is_weekly_and_worded_in_days(factory, stages, monkeypatch):  # noqa: F811
    assert orchestrator.DISCOVERY_COOLDOWN_HOURS == 24 * 7
    monkeypatch.setattr(
        discovery, "last_scan_at",
        lambda db: datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=3),
    )
    orchestrator._init_state()
    orchestrator._process(factory)
    by_key = {s["key"]: s for s in orchestrator.snapshot()["steps"]}
    assert by_key["discovery"]["status"] == "skipped"
    assert by_key["discovery"]["detail"].startswith("Last scan was 3.0 days ago — one scan per week")
    assert "discovery not due" in orchestrator.snapshot()["message"]


def test_not_now_rides_back_as_a_soft_pattern_for_six_weeks(db_session):
    now = datetime.now(timezone.utc)
    stale = now - timedelta(days=discovery.NOT_NOW_MEMORY_DAYS + 1)
    db_session.add_all(
        [
            Candidate(ticker="RECENT", source="gap", status="dismissed", dismiss_reason="not_now", resolved_at=now),
            Candidate(ticker="STALE", source="gap", status="dismissed", dismiss_reason="not_now", resolved_at=stale),
            Candidate(ticker="HARD", source="gap", status="dismissed", dismiss_reason="weak_thesis", resolved_at=stale),
        ]
    )
    db_session.commit()
    lines = "\n".join(discovery.dismissed_patterns(db_session))
    assert "the thesis didn't convince: HARD" in lines
    assert f"passed on for now (in the last {discovery.NOT_NOW_MEMORY_DAYS} days" in lines
    assert "RECENT" in lines and "STALE" not in lines  # the memory has a horizon
