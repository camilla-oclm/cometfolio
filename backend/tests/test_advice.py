import re
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.models import (
    AdviceCall,
    AdvisorReport,
    Alert,
    AlertRule,
    Candidate,
    PriceBar,
    Setting,
    Transaction,
    TxType,
    WatchlistItem,
)
from app.routers.advisor import get_scorecard
from app.services import advice, fx, llm_providers, market_data
from app.services.clock import local_date_of_utc


def enable_llm(db):
    db.add(Setting(key="llm_enabled", value="1"))
    db.commit()


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    """Storing a call may look its company name up via market_data.get_info
    (text, then pool, then provider) — keep that offline here; tests that
    want a lookup hit re-patch it."""
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


@pytest.fixture
def stub_chat(monkeypatch):
    """Scripted model answers. The extractor reads the full response
    (``chat_full``): an entry may be a plain string (a clean "stop"
    answer), a ``ChatResult`` (to script a truncated or reasoning-only
    reply) or an exception."""
    state = {"answers": [], "calls": [], "kwargs": []}

    def fake_chat_full(db, model, system, user, schema=None, **kwargs):
        llm_providers.require_llm(db)
        state["calls"].append((system, user))
        state["kwargs"].append(kwargs)
        answer = state["answers"].pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, llm_providers.ChatResult):
            return answer
        return llm_providers.ChatResult(content=answer, done_reason="stop")

    def fake_chat(db, model, system, user, schema=None, **kwargs):
        return fake_chat_full(db, model, system, user, schema=schema, **kwargs).content

    monkeypatch.setattr(llm_providers, "chat_full", fake_chat_full)
    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    return state


def stub_closes(monkeypatch, frame: pd.DataFrame):
    monkeypatch.setattr(market_data, "get_close_series", lambda tickers, start: frame)


def make_report(db, kind="moves", days_ago=0, content="## Bottom line\ncalls"):
    report = AdvisorReport(
        kind=kind,
        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        model="m",
        digest="d",
        content=content,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def hold(db, ticker: str, quantity: float = 10):
    """Give the investor a position — sell-side calls only exist for
    tickers actually held."""
    db.add(
        Transaction(ticker=ticker, type=TxType.BUY, date=date(2025, 1, 1),
                    quantity=quantity, price=10)
    )
    db.commit()


def closes_frame(days: int, series: dict[str, tuple[float, float]]) -> pd.DataFrame:
    """Linear price paths over `days` days ending today: {ticker: (start, end)}."""
    idx = pd.date_range(end=pd.Timestamp(date.today()), periods=days, freq="D")
    return pd.DataFrame(
        {
            t: [a + (b - a) * i / (days - 1) for i in range(days)]
            for t, (a, b) in series.items()
        },
        index=idx,
    )


def one_call(ticker: str, action: str, size: str = "", rationale: str = "r") -> str:
    return (
        '{"calls": [{"ticker": "%s", "action": "%s", "size": "%s", "rationale": "%s"}]}'
        % (ticker, action, size, rationale)
    )


# ---------- extraction ----------


def test_extraction_parses_stores_and_stamps(db_session, stub_chat, monkeypatch):
    """Commitments only, read from the bottom line: junk symbols, unknown
    actions (watch and hold are unknown now) and a within-report same-side
    duplicate are all dropped."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    db_session.add(WatchlistItem(ticker="AAA"))  # buys need a held/watched name
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    report = make_report(db_session, kind="moves")
    stub_chat["answers"] = [
        """{"calls": [
          {"ticker": "amgn", "action": "trim", "size": "~1/3", "rationale": "stretched"},
          {"ticker": "AMGN", "action": "exit", "size": "dup", "rationale": "same side dup"},
          {"ticker": "not a ticker", "action": "buy", "size": "", "rationale": "junk"},
          {"ticker": "HON", "action": "watch", "size": "", "rationale": "not a commitment"},
          {"ticker": "HON", "action": "hold", "size": "", "rationale": "not a commitment"},
          {"ticker": "AAA", "action": "buy", "size": "2%", "rationale": "entry"}
        ]}"""
    ]

    n = advice.extract_for_report(db_session, report)

    assert n == 2  # AMGN trim (first same-side wording wins) + AAA buy
    calls = {c.ticker: c for c in db_session.query(AdviceCall).all()}
    assert set(calls) == {"AMGN", "AAA"}
    assert calls["AMGN"].action == "trim" and calls["AMGN"].size_hint == "~1/3"
    assert calls["AMGN"].price_at_call is not None  # close on/before the call day
    assert calls["AMGN"].times_affirmed == 1
    assert calls["AAA"].action == "buy"
    db_session.refresh(report)
    assert report.calls_extracted_at is not None
    # The extractor saw ONLY the bottom-line text (dated so a stated
    # horizon's year resolves), not the whole report.
    assert stub_chat["calls"][0][1] == (
        f"Report dated {local_date_of_utc(report.created_at).isoformat()}:\ncalls"
    )


def test_empty_extractor_answer_is_retryable_not_zero_commitments(
    db_session, stub_chat, monkeypatch
):
    """A thinking model that burns its whole token budget reasoning returns
    empty content. That is a transport-shaped flake, NOT 'nothing
    committed': the report must stay unstamped so the backfill retries it.
    Stamping it lost the affirmation folds of two reports
    (2026-08-07/09) and cascaded into false lapses."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    report = make_report(db_session, kind="moves")
    stub_chat["answers"] = [""]

    with pytest.raises(llm_providers.ProviderError):
        advice.extract_for_report(db_session, report)
    db_session.refresh(report)
    assert report.calls_extracted_at is None
    assert db_session.query(AdviceCall).count() == 0

    # The backfill's next pass over the still-unstamped report succeeds.
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    assert advice.extract_for_report(db_session, report) == 1
    db_session.refresh(report)
    assert report.calls_extracted_at is not None


def test_extraction_forces_model_thinking_off(db_session, stub_chat, monkeypatch):
    """The extractor is mechanical transcription: a configured reasoning
    level (news scope) is forced OFF for this call, while a non-thinking
    config passes through unchanged."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    monkeypatch.setattr(advice.news, "llm_config", lambda db: ("m", "max"))
    report = make_report(db_session, kind="moves")
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    advice.extract_for_report(db_session, report)
    assert stub_chat["kwargs"][0].get("think") is False

    monkeypatch.setattr(advice.news, "llm_config", lambda db: ("m", False))
    report2 = make_report(db_session, kind="moves")
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    advice.extract_for_report(db_session, report2)
    assert stub_chat["kwargs"][1].get("think") is False


def test_extraction_skips_reports_without_a_bottom_line(db_session, stub_chat):
    """No '## Bottom line' heading -> stamped at zero calls with NO LLM call
    (the stub would raise on an unexpected pop)."""
    enable_llm(db_session)
    report = make_report(db_session, content="prose with no heading at all")
    assert advice.extract_for_report(db_session, report) == 0
    assert stub_chat["calls"] == []
    db_session.refresh(report)
    assert report.calls_extracted_at is not None
    assert advice.remaining_unextracted(db_session) == 0


def test_extraction_drops_core_holding_calls(db_session, stub_chat, monkeypatch):
    """A CORE HOLD leak must not reach the scorecard — matched under both
    the pair and bare base symbol."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    db_session.add(Setting(key="core_holdings", value="BTC-USD"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    report = make_report(db_session)  # a sizing kind — review isn't extracted
    stub_chat["answers"] = [
        """{"calls": [
          {"ticker": "BTC", "action": "exit", "size": "", "rationale": "core leak"},
          {"ticker": "BTC-USD", "action": "trim", "size": "half", "rationale": "concentration"},
          {"ticker": "AMGN", "action": "trim", "size": "~1/3", "rationale": "stretched"}
        ]}"""
    ]

    assert advice.extract_for_report(db_session, report) == 1
    call = db_session.query(AdviceCall).one()
    assert call.ticker == "AMGN"
    db_session.refresh(report)
    assert report.calls_extracted_at is not None


def test_extraction_drops_buys_on_unlisted_names(db_session, stub_chat, monkeypatch):
    """A buy on a name neither held nor watchlisted (a pool candidate the
    investor never promoted, or a hallucinated ticker) must not become a
    standing call — an adviser's idea about a pool name. Buys on held or watchlisted
    names pass through."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    db_session.add(WatchlistItem(ticker="NVDA"))
    db_session.commit()
    stub_closes(
        monkeypatch,
        closes_frame(10, {"AMGN": (300.0, 320.0), "NVDA": (100.0, 110.0)}),
    )
    report = make_report(db_session, kind="moves")
    stub_chat["answers"] = [
        """{"calls": [
          {"ticker": "SYY", "action": "buy", "size": "~$100", "rationale": "pool candidate"},
          {"ticker": "NVDA", "action": "buy", "size": "~$200", "rationale": "watchlisted"},
          {"ticker": "AMGN", "action": "buy", "size": "add", "rationale": "held"}
        ]}"""
    ]

    assert advice.extract_for_report(db_session, report) == 2
    calls = {c.ticker for c in db_session.query(AdviceCall).all()}
    assert calls == {"NVDA", "AMGN"}
    # The extractor prompt also treats promote/dismiss verdicts as
    # non-commitments, so a compliant report extracts nothing for a candidate.
    assert "promote/dismiss lines" in advice.EXTRACT_SYSTEM


def test_extraction_stamps_zero_call_reports(db_session, stub_chat):
    enable_llm(db_session)
    report = make_report(db_session, kind="journal", content="## Bottom line\nno calls")
    stub_chat["answers"] = ['{"calls": []}']
    assert advice.extract_for_report(db_session, report) == 0
    db_session.refresh(report)
    assert report.calls_extracted_at is not None  # never reprocessed
    assert advice.remaining_unextracted(db_session) == 0


# ---------- folding: a call is a standing opinion, not a mention ----------


def test_reaffirmation_folds_into_the_standing_call(db_session, stub_chat, monkeypatch):
    """The same side restated (here escalated trim -> exit) updates the one
    standing row — wording moves to the latest report, the anchor date and
    origin report stay put, and no new call is counted."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("AMGN", "trim", "~1/3", "stretched")]
    assert advice.extract_for_report(db_session, r1) == 1

    r2 = make_report(db_session, days_ago=3)
    stub_chat["answers"] = [one_call("AMGN", "exit", "all", "thesis broke")]
    assert advice.extract_for_report(db_session, r2) == 0  # affirmation, not new

    call = db_session.query(AdviceCall).one()
    assert call.report_id == r1.id  # anchored to the first report
    assert call.created_at.date() == r1.created_at.date()
    assert call.action == "exit" and call.size_hint == "all"  # latest wording
    assert call.rationale == "thesis broke"
    assert call.times_affirmed == 2
    assert call.last_affirmed_at.date() == r2.created_at.date()
    assert call.reversed_at is None


def test_opposite_side_reverses_the_standing_call(db_session, stub_chat, monkeypatch):
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=2)
    stub_chat["answers"] = [one_call("AMGN", "buy", "2%", "changed my mind")]
    assert advice.extract_for_report(db_session, r2) == 1  # the buy is a new call

    calls = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert len(calls) == 2
    old, new = calls
    assert old.action == "trim" and old.reversed_at is not None
    assert old.reversed_at.date() == r2.created_at.date()
    assert old.times_affirmed == 1
    assert new.action == "buy" and new.reversed_at is None


def test_recall_of_a_followed_call_folds_as_an_acknowledgement(
    db_session, stub_chat, monkeypatch
):
    """Once the investor acted on it, the lens restating the call is
    acknowledging the execution, not opening a new opinion (2026-09-06
    review E6 — three CAT trim rows in five days, each stood down apart):
    it folds into the followed row until that row expires."""
    enable_llm(db_session)
    stub_closes(monkeypatch, closes_frame(40, {"AMGN": (300.0, 320.0)}))
    # The position predates the first call (sell-side calls need one).
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.BUY,
                    date=date.today() - timedelta(days=200),
                    quantity=10, price=100)
    )
    db_session.commit()
    r1 = make_report(db_session, days_ago=20)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    advice.extract_for_report(db_session, r1)
    # The trim was followed within its 14-day window (position not emptied).
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.SELL,
                    date=date.today() - timedelta(days=18),
                    quantity=3, price=120)
    )
    db_session.commit()

    r2 = make_report(db_session, days_ago=2)
    stub_chat["answers"] = [one_call("AMGN", "trim", "", "still stretched")]
    assert advice.extract_for_report(db_session, r2) == 0  # a fold, not a row

    calls = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert len(calls) == 1
    assert calls[0].times_affirmed == 2
    assert calls[0].rationale == "still stretched"
    stub_closes(monkeypatch, closes_frame(40, {"AMGN": (300.0, 320.0)}))
    rows, _, _ = advice.scorecard(db_session)
    assert rows[0].status == "followed"


def test_same_day_follow_then_recall_is_an_echo_not_a_new_row(
    db_session, stub_chat, monkeypatch
):
    """A trim call, the investor executes it,
    and a later same-day report keeps only the funding annotation
    ("UNH — buy (funded by AMGN trim)") — which the extractor dutifully
    returns as a trim again. Without the guard that row is born already
    "followed" by a trade that predates the report, double-counting one
    opinion and one trade as two followed calls."""
    enable_llm(db_session)
    stub_closes(monkeypatch, closes_frame(40, {"AMGN": (300.0, 320.0)}))
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.BUY,
                    date=date.today() - timedelta(days=200),
                    quantity=10, price=100)
    )
    db_session.commit()
    r1 = make_report(db_session)
    stub_chat["answers"] = [one_call("AMGN", "trim", "to ~8%")]
    advice.extract_for_report(db_session, r1)
    # The investor executes the trim the same day...
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.SELL, date=date.today(),
                    quantity=3, price=120)
    )
    db_session.commit()

    # ...and a later same-day report echoes it via the funding annotation.
    r2 = make_report(db_session)
    stub_chat["answers"] = [one_call("AMGN", "trim", "", "funds UNH buy")]
    assert advice.extract_for_report(db_session, r2) == 0

    calls = db_session.query(AdviceCall).all()
    assert len(calls) == 1
    # The echo neither affirmed nor reworded the executed call.
    assert calls[0].times_affirmed == 1
    assert calls[0].size_hint == "to ~8%"


def test_fresh_pitch_beside_a_same_day_trade_still_opens(
    db_session, stub_chat, monkeypatch
):
    """Tight scope: the echo guard needs a standing same-side call the
    trade closed. A first-ever pitch on a ticker the investor happened
    to trade today is stored, not suppressed."""
    enable_llm(db_session)
    stub_closes(monkeypatch, closes_frame(40, {"AMGN": (300.0, 320.0)}))
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.BUY,
                    date=date.today() - timedelta(days=200),
                    quantity=10, price=100)
    )
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.SELL, date=date.today(),
                    quantity=3, price=120)
    )
    db_session.commit()

    r = make_report(db_session)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    assert advice.extract_for_report(db_session, r) == 1


def test_echo_guard_leaves_reversals_alone(db_session, stub_chat, monkeypatch):
    """An opposite-side call beside a same-day trade is a real change of
    mind: the standing buy is reversed and the sell-side row opens."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(40, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=5)
    stub_chat["answers"] = [one_call("AMGN", "buy")]
    advice.extract_for_report(db_session, r1)
    db_session.add(
        Transaction(ticker="AMGN", type=TxType.SELL, date=date.today(),
                    quantity=3, price=120)
    )
    db_session.commit()

    r2 = make_report(db_session)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    assert advice.extract_for_report(db_session, r2) == 1

    calls = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert len(calls) == 2
    assert calls[0].reversed_at is not None


def test_expired_call_is_closed_so_a_recall_starts_fresh(
    db_session, stub_chat, monkeypatch
):
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(150, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=120)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    assert advice.extract_for_report(db_session, r2) == 1  # 90d window long gone

    assert db_session.query(AdviceCall).count() == 2


def test_hold_stands_down_the_standing_sell_call(db_session, stub_chat, monkeypatch):
    """An exit call, then an explicit bottom-line hold. The
    hold stores no row but stamps superseded_at — the call is out of the
    ignored bucket forever and judged only while it stood."""
    enable_llm(db_session)
    hold(db_session, "PAYX")
    stub_closes(monkeypatch, closes_frame(40, {"PAYX": (40.0, 44.0)}))
    r1 = make_report(db_session, days_ago=20)
    stub_chat["answers"] = [one_call("PAYX", "exit", "full position")]
    assert advice.extract_for_report(db_session, r1) == 1

    r2 = make_report(db_session, days_ago=2)
    stub_chat["answers"] = [one_call("PAYX", "hold", "", "earnings beat")]
    assert advice.extract_for_report(db_session, r2) == 0  # no row stored

    calls = db_session.query(AdviceCall).all()
    assert len(calls) == 1
    assert calls[0].action == "exit"
    assert calls[0].superseded_at is not None
    assert calls[0].superseded_at.date() == r2.created_at.date()
    assert calls[0].times_affirmed == 1  # a hold never affirms

    res = get_scorecard(db_session)
    row = res.calls[0]
    assert row.status == "superseded"
    # Follow window (14d) closed unacted — but the adviser walked away, the
    # investor didn't ignore it.
    assert res.overall.ignored_calls == 0
    assert res.overall.superseded_calls == 1


def test_hold_stands_down_a_standing_buy_proposal(db_session, stub_chat, monkeypatch):
    """Buy-side gets the same explicit walk-away, ahead of its silence
    lapse (one hold beats two silent reports)."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="NVDA", notes=""))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(20, {"NVDA": (200.0, 210.0)}))
    r1 = make_report(db_session, days_ago=5)
    stub_chat["answers"] = [one_call("NVDA", "buy", "2%")]
    assert advice.extract_for_report(db_session, r1) == 1

    r2 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [one_call("NVDA", "hold")]
    assert advice.extract_for_report(db_session, r2) == 0

    call = db_session.query(AdviceCall).one()
    assert call.superseded_at is not None
    assert get_scorecard(db_session).calls[0].status == "superseded"


def test_hold_without_a_standing_call_is_a_no_op(db_session, stub_chat):
    enable_llm(db_session)
    report = make_report(db_session)
    stub_chat["answers"] = [one_call("AAPL", "hold")]
    assert advice.extract_for_report(db_session, report) == 0
    assert db_session.query(AdviceCall).count() == 0
    assert report.calls_extracted_at is not None  # stamped, never reprocessed


def test_hold_beside_a_commitment_on_the_same_ticker_is_dropped(
    db_session, stub_chat, monkeypatch
):
    """A report that both commits on a ticker and holds it is contradictory
    — the commitment wins, nothing gets stood down."""
    enable_llm(db_session)
    hold(db_session, "PAYX")
    stub_closes(monkeypatch, closes_frame(10, {"PAYX": (40.0, 41.0)}))
    report = make_report(db_session)
    stub_chat["answers"] = [
        '{"calls": [{"ticker": "PAYX", "action": "exit", "size": "", '
        '"rationale": "r"}, {"ticker": "PAYX", "action": "hold", "size": "", '
        '"rationale": "r"}]}'
    ]
    assert advice.extract_for_report(db_session, report) == 1

    call = db_session.query(AdviceCall).one()
    assert call.action == "exit" and call.superseded_at is None


def test_repitch_after_a_stand_down_opens_a_new_row(
    db_session, stub_chat, monkeypatch
):
    """A superseded call is closed for folding — the lens changing its mind
    back is a NEW opinion with its own anchor, not affirmation ×N."""
    enable_llm(db_session)
    hold(db_session, "PAYX")
    stub_closes(monkeypatch, closes_frame(20, {"PAYX": (40.0, 44.0)}))
    r1 = make_report(db_session, days_ago=8)
    stub_chat["answers"] = [one_call("PAYX", "exit")]
    advice.extract_for_report(db_session, r1)
    r2 = make_report(db_session, days_ago=4)
    stub_chat["answers"] = [one_call("PAYX", "hold")]
    advice.extract_for_report(db_session, r2)

    r3 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [one_call("PAYX", "exit", "", "thesis back on")]
    assert advice.extract_for_report(db_session, r3) == 1

    calls = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert len(calls) == 2
    assert calls[0].superseded_at is not None
    assert calls[1].superseded_at is None and calls[1].times_affirmed == 1


def test_deleting_a_report_reverts_the_stand_down_it_made(
    db_session, stub_chat, monkeypatch
):
    """The 2026-08-06 PAYX ghost: a hold report stood a ×8 exit call down,
    the investor rejected and DELETED that report — but the stamp survived
    it, so the next report's re-affirmation minted a duplicate call with a
    reset anchor. Deleting a report must take its retirements with it: the
    stood-down call re-opens, and the next same-side extraction folds into
    the original row again."""
    from app.services import advisor

    enable_llm(db_session)
    hold(db_session, "PAYX")
    stub_closes(monkeypatch, closes_frame(20, {"PAYX": (40.0, 44.0)}))
    r1 = make_report(db_session, days_ago=8)
    stub_chat["answers"] = [one_call("PAYX", "exit", "full position")]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=4)
    stub_chat["answers"] = [one_call("PAYX", "hold")]
    advice.extract_for_report(db_session, r2)
    assert db_session.query(AdviceCall).one().superseded_at is not None

    assert advisor.delete_report(db_session, r2.id)

    call = db_session.query(AdviceCall).one()
    assert call.superseded_at is None  # the stand-down died with its report

    r3 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [one_call("PAYX", "exit")]
    assert advice.extract_for_report(db_session, r3) == 0  # fold, no new row

    call = db_session.query(AdviceCall).one()  # folded — no duplicate row
    assert call.times_affirmed == 2
    assert call.created_at == r1.created_at  # anchor kept
    assert call.size_hint == "full position"  # adopt-if-present held


def test_deleting_a_report_reverts_the_reversal_it_made(
    db_session, stub_chat, monkeypatch
):
    """Same provenance rule for reversed_at: deleting the reversing report
    takes its own opposite-side call (existing behavior) AND re-opens the
    call it withdrew."""
    from app.services import advisor

    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(20, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=8)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=2)
    stub_chat["answers"] = [one_call("AMGN", "buy")]
    advice.extract_for_report(db_session, r2)
    calls = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert len(calls) == 2
    assert calls[0].reversed_at is not None and calls[1].action == "buy"

    assert advisor.delete_report(db_session, r2.id)

    call = db_session.query(AdviceCall).one()
    assert call.action == "trim" and call.reversed_at is None


# ---------- scoring ----------


def test_followed_matching_against_trade_log(db_session):
    """buy needs a BUY, exit needs the position emptied (else partial),
    trim must NOT empty it — all inside the 14-day window."""
    when = datetime.now(timezone.utc) - timedelta(days=20)
    txs = [
        Transaction(ticker="AAA", type=TxType.BUY, date=when.date() + timedelta(days=2),
                    quantity=5, price=10),
        Transaction(ticker="BBB", type=TxType.BUY, date=date(2025, 1, 1),
                    quantity=4, price=10),
        Transaction(ticker="BBB", type=TxType.SELL, date=when.date() + timedelta(days=3),
                    quantity=4, price=12),
        Transaction(ticker="CCC", type=TxType.BUY, date=date(2025, 1, 1),
                    quantity=10, price=10),
        Transaction(ticker="CCC", type=TxType.SELL, date=when.date() + timedelta(days=1),
                    quantity=3, price=12),
        # DDD: no activity at all. EEE: sell far outside the window.
        Transaction(ticker="EEE", type=TxType.BUY, date=date(2025, 1, 1),
                    quantity=2, price=10),
        Transaction(ticker="EEE", type=TxType.SELL, date=when.date() + timedelta(days=40),
                    quantity=2, price=12),
    ]
    db_session.add_all(txs)
    db_session.commit()
    all_txs = db_session.query(Transaction).order_by(Transaction.date).all()

    def call(ticker, action):
        return AdviceCall(
            report_id=1, kind="moves", created_at=when, ticker=ticker, action=action
        )

    assert advice._followed(call("AAA", "buy"), all_txs) == "yes"
    assert advice._followed(call("BBB", "exit"), all_txs) == "yes"
    assert advice._followed(call("BBB", "trim"), all_txs) == "partial"  # emptied
    assert advice._followed(call("CCC", "trim"), all_txs) == "yes"
    assert advice._followed(call("CCC", "exit"), all_txs) == "partial"
    assert advice._followed(call("DDD", "buy"), all_txs) == "no"
    assert advice._followed(call("EEE", "exit"), all_txs) == "no"  # too late


def test_scorecard_scores_direction_aware(db_session, monkeypatch):
    """A riser is a hit for buy and a miss for exit; sell-side average return
    is the move avoided. GBp-style unit quirks cancel (ratios in-series)."""
    when = datetime.now(timezone.utc) - timedelta(days=100)
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="review", created_at=when,
                       ticker="UP", action="buy"),
            AdviceCall(report_id=2, kind="moves", created_at=when,
                       ticker="UP", action="exit"),
            AdviceCall(report_id=2, kind="moves", created_at=when,
                       ticker="DOWN", action="exit"),
            AdviceCall(report_id=2, kind="moves", created_at=when,
                       ticker="GONE", action="buy"),  # no closes -> unjudged
        ]
    )
    db_session.commit()
    stub_closes(
        monkeypatch,
        closes_frame(120, {"UP": (100.0, 150.0), "DOWN": (100.0, 60.0)}),
    )

    res = get_scorecard(db_session)
    by = {(c.ticker, c.action): c for c in res.calls}
    assert by[("UP", "buy")].hit is True
    assert by[("UP", "exit")].hit is False
    assert by[("DOWN", "exit")].hit is True
    assert by[("GONE", "buy")].hit is None
    # Base = first close on/after the call day (20 days into the 120-day
    # path, ~108) — so the move since is ~+39%, not the whole path's +50%.
    assert by[("UP", "buy")].ret_now_pct == pytest.approx(38.9, abs=1.0)
    assert by[("DOWN", "exit")].ret_now_pct < -30
    assert by[("UP", "buy")].ret_90_pct is not None  # window elapsed
    # 100 days old, never acted on, never reversed -> expired, not open.
    assert by[("UP", "buy")].status == "expired"

    moves = next(s for s in res.summary if s.kind == "moves")
    assert moves.calls == 3
    assert moves.sell_calls == 2 and moves.buy_calls == 1
    assert moves.sell_hit_rate == pytest.approx(50.0)
    # The rate's denominator is the scored calls; GONE stays out of it.
    assert moves.sell_scored == 2 and moves.sell_hits == 1
    assert moves.buy_scored == 0 and moves.buy_hits == 0
    assert moves.buy_hit_rate is None
    assert res.remaining_unextracted == 0

    assert res.overall is not None
    assert res.overall.calls == 4 and res.overall.open_calls == 0
    assert res.overall.followed_calls == 0 and res.overall.ignored_calls == 4
    assert res.overall.scored == 3 and res.overall.hits == 2
    assert res.overall.hit_rate == pytest.approx(66.7, abs=0.1)


def test_overall_splits_followed_vs_ignored_aligned(db_session, monkeypatch):
    """The headline pair: what following was worth vs what ignoring left
    behind — an ignored sell-side call on a faller counts POSITIVE (the
    avoided move)."""
    when = datetime.now(timezone.utc) - timedelta(days=100)
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="RISE", action="buy"),
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="FALL", action="exit"),
            Transaction(ticker="RISE", type=TxType.BUY,
                        date=when.date() + timedelta(days=2),
                        quantity=5, price=10),
        ]
    )
    db_session.commit()
    stub_closes(
        monkeypatch,
        closes_frame(120, {"RISE": (100.0, 130.0), "FALL": (100.0, 70.0)}),
    )

    res = get_scorecard(db_session)
    by = {c.ticker: c for c in res.calls}
    assert by["RISE"].status == "followed"
    assert by["FALL"].status == "expired"
    o = res.overall
    assert o.followed_calls == 1 and o.ignored_calls == 1
    assert o.followed_avg_aligned_pct > 0  # the buy you made rose
    assert o.ignored_avg_aligned_pct > 0  # the fall you didn't sell into, aligned


def test_reversed_call_is_scored_only_while_it_stood(db_session, monkeypatch):
    """A buy the adviser later withdrew is judged to the reversal day —
    the collapse afterwards belongs to the reversal, not the call."""
    call_day = date.today() - timedelta(days=60)
    reversal = datetime.now(timezone.utc) - timedelta(days=30)
    db_session.add(
        AdviceCall(report_id=1, kind="moves",
                   created_at=datetime.now(timezone.utc) - timedelta(days=60),
                   ticker="PIVO", action="buy", reversed_at=reversal)
    )
    db_session.commit()
    # Rose 100 -> 120 into the reversal, then collapsed to 40 afterwards.
    up = pd.date_range(pd.Timestamp(call_day), pd.Timestamp(reversal.date()), freq="D")
    down = pd.date_range(
        pd.Timestamp(reversal.date() + timedelta(days=1)),
        pd.Timestamp(date.today()),
        freq="D",
    )
    series = pd.concat(
        [
            pd.Series(
                [100 + 20 * i / max(1, len(up) - 1) for i in range(len(up))], index=up
            ),
            pd.Series(
                [40.0] * len(down), index=down
            ),
        ]
    )
    stub_closes(monkeypatch, pd.DataFrame({"PIVO": series}))

    res = get_scorecard(db_session)
    call = res.calls[0]
    assert call.status == "reversed"
    assert call.ret_now_pct == pytest.approx(20.0, abs=1.0)  # capped at reversal
    assert call.ret_90_pct is None  # the 90d window never completed while it stood
    assert call.hit is True  # judged on the move while the advice stood


def test_day_zero_call_is_pending_not_a_miss(db_session, monkeypatch):
    """A call whose only close is its own base (made today, or before the
    next close lands) has no move to judge — it must surface as pending
    (None), not as a 0.00% definitive miss."""
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="review",
                       created_at=datetime.now(timezone.utc),
                       ticker="FRESH", action="buy"),
            AdviceCall(report_id=1, kind="review",
                       created_at=datetime.now(timezone.utc) - timedelta(days=1),
                       ticker="AGED", action="buy"),
        ]
    )
    db_session.commit()
    # The store ends yesterday (a session's bar lands only once complete):
    # FRESH's base IS yesterday's close (nothing after); AGED's base is the
    # day before, so yesterday's close scores it.
    stub_closes(monkeypatch, closes_frame(10, {"FRESH": (100.0, 90.0),
                                               "AGED": (100.0, 110.0)}).iloc[:-1])

    res = get_scorecard(db_session)
    by = {c.ticker: c for c in res.calls}
    assert by["FRESH"].ret_now_pct is None
    assert by["FRESH"].hit is None
    assert by["FRESH"].status == "open"
    assert by["AGED"].ret_now_pct is not None
    assert by["AGED"].hit is True

    summary = next(s for s in res.summary if s.kind == "review")
    assert summary.buy_calls == 2
    assert summary.buy_scored == 1 and summary.buy_hits == 1
    assert summary.buy_hit_rate == pytest.approx(100.0)


def test_ret90_needs_a_post_base_close_in_window(db_session, monkeypatch):
    """A series with no close between the base and the 90-day mark (e.g. a
    long price-store gap) must leave ret_90 unset — the verdict then rides
    the to-date move instead of a bogus base-vs-base 0%."""
    when = datetime.now(timezone.utc) - timedelta(days=120)
    db_session.add(
        AdviceCall(report_id=1, kind="moves", created_at=when,
                   ticker="GAPPY", action="buy")
    )
    db_session.commit()
    # Exactly two closes: the base on the call day and one well past the
    # 90-day window.
    idx = [pd.Timestamp(when.date()), pd.Timestamp(date.today())]
    stub_closes(monkeypatch, pd.DataFrame({"GAPPY": [100.0, 130.0]}, index=idx))

    res = get_scorecard(db_session)
    call = res.calls[0]
    assert call.ret_90_pct is None
    assert call.ret_now_pct == pytest.approx(30.0)
    assert call.hit is True  # falls back to the to-date move


def test_scorecard_ignores_legacy_actions(db_session, monkeypatch):
    """A not-yet-wiped v1 table still holds watch/hold rows — they are
    ignored rather than mis-scored under the commitments-only rules."""
    when = datetime.now(timezone.utc) - timedelta(days=10)
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="OLD", action="watch"),
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="NEW", action="buy"),
        ]
    )
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(20, {"NEW": (100.0, 110.0)}))

    res = get_scorecard(db_session)
    assert [c.ticker for c in res.calls] == ["NEW"]
    assert res.overall.calls == 1


# ---------- horizons: an event call is judged to its own stated date ----------


def test_extraction_captures_and_validates_horizons(db_session, stub_chat, monkeypatch):
    """A stated date is stored — including the report's own day ("trim
    before today's print" is a real event call); junk, past and absurdly
    far dates fall back to the 90d backstop (None)."""
    enable_llm(db_session)
    hold(db_session, "AAA")
    hold(db_session, "BBB")
    hold(db_session, "EEE")
    db_session.add_all([WatchlistItem(ticker="CCC"), WatchlistItem(ticker="DDD")])
    db_session.commit()
    stub_closes(monkeypatch, pd.DataFrame())
    report = make_report(db_session)
    rd = local_date_of_utc(report.created_at)  # the report's own (local) day
    good = (rd + timedelta(days=13)).isoformat()
    past = (rd - timedelta(days=2)).isoformat()
    far = (rd + timedelta(days=400)).isoformat()
    stub_chat["answers"] = [
        '{"calls": ['
        f'{{"ticker": "AAA", "action": "trim", "size": "", "rationale": "before the print", "horizon": "{good}"}},'
        f'{{"ticker": "BBB", "action": "exit", "size": "", "rationale": "r", "horizon": "{past}"}},'
        f'{{"ticker": "CCC", "action": "buy", "size": "", "rationale": "r", "horizon": "{far}"}},'
        '{"ticker": "DDD", "action": "buy", "size": "", "rationale": "r", "horizon": "soon"},'
        f'{{"ticker": "EEE", "action": "trim", "size": "", "rationale": "before today\'s print", "horizon": "{rd.isoformat()}"}}'
        "]}"
    ]
    assert advice.extract_for_report(db_session, report) == 5
    by = {c.ticker: c for c in db_session.query(AdviceCall).all()}
    assert by["AAA"].horizon_date == rd + timedelta(days=13)
    assert by["BBB"].horizon_date is None  # in the past
    assert by["CCC"].horizon_date is None  # absurdly far
    assert by["DDD"].horizon_date is None  # not a date
    # Same-day horizon stands, and caps both windows to the event.
    assert by["EEE"].horizon_date == rd
    assert advice._follow_end(by["EEE"]) == rd
    assert advice._window_end(by["EEE"]) == rd + timedelta(days=advice.HORIZON_BUFFER_DAYS)


def test_extract_prompt_example_dates_are_inert():
    """The worked example inside EXTRACT_SYSTEM keeps its dates decades in
    the past: a model that echoes the example instead of extracting must
    store nothing — an echoed plausible date is indistinguishable from a
    stated deadline (2026-08-11 panel finding)."""
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", advice.EXTRACT_SYSTEM)
    assert dates, "the worked example should show a concrete date"
    for token in dates:
        assert token < "2000-01-01", token


def test_fold_with_a_new_horizon_updates_it(db_session, stub_chat, monkeypatch):
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=10)
    h1 = (r1.created_at.date() + timedelta(days=20)).isoformat()
    stub_chat["answers"] = [
        f'{{"calls": [{{"ticker": "AMGN", "action": "trim", "size": "", '
        f'"rationale": "before the print", "horizon": "{h1}"}}]}}'
    ]
    advice.extract_for_report(db_session, r1)
    assert db_session.query(AdviceCall).one().horizon_date is not None

    r2 = make_report(db_session, days_ago=3)
    h2 = (r2.created_at.date() + timedelta(days=25)).isoformat()
    stub_chat["answers"] = [
        f'{{"calls": [{{"ticker": "AMGN", "action": "trim", "size": "", '
        f'"rationale": "print moved", "horizon": "{h2}"}}]}}'
    ]
    assert advice.extract_for_report(db_session, r2) == 0  # folds
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2
    assert call.horizon_date.isoformat() == h2  # newly stated date adopted
    assert call.rationale == "print moved"


def test_fold_without_horizon_or_rationale_keeps_the_standing_ones(
    db_session, stub_chat, monkeypatch
):
    """A weaker extraction (no event date, empty why, no size) folds the
    affirmation but must not erase the standing anchor — the known horizon,
    the last real rationale and the standing size survive until a fold
    states new ones (size joined the adopt-if-present set in audit #4)."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=10)
    h1 = (r1.created_at.date() + timedelta(days=20)).isoformat()
    stub_chat["answers"] = [
        f'{{"calls": [{{"ticker": "AMGN", "action": "trim", "size": "1/3", '
        f'"rationale": "before the print", "horizon": "{h1}"}}]}}'
    ]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=3)
    stub_chat["answers"] = [one_call("AMGN", "trim", "", "")]  # weak pass
    assert advice.extract_for_report(db_session, r2) == 0  # still folds
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2
    assert call.last_affirmed_at.date() == r2.created_at.date()
    assert call.horizon_date.isoformat() == h1  # anchor survives
    assert call.rationale == "before the print"  # last real why survives
    assert call.size_hint == "1/3"  # a sizeless pass keeps the standing size


# ---------- one sizing voice: review is never extracted ----------


def test_review_reports_are_never_extracted(db_session, stub_chat):
    """The review lens writes agree/dispute/watch verdicts, not orders — a
    'dispute: trim deeper' line would false-extract as exactly the
    re-sizing the one-voice split removed, so the kind is guarded out
    before the extractor ever runs: zero LLM spend, zero rows, stamped so
    the backfill never re-queues it."""
    enable_llm(db_session)
    report = make_report(
        db_session, kind="review",
        content="## Bottom line\ndispute: CAT (Caterpillar) — trim deeper, evidence moved.",
    )

    assert advice.extract_for_report(db_session, report) == 0
    assert stub_chat["calls"] == []  # the extractor was never invoked
    assert db_session.query(AdviceCall).count() == 0
    assert report.calls_extracted_at is not None


# ---------- names: the look-alike ticker guard ----------


def test_extraction_returns_bare_ticker_and_name_from_adorned_line(
    db_session, stub_chat, monkeypatch
):
    """A bottom line written "KDP (Keurig Dr Pepper)" yields the bare ticker
    with the parenthetical as the name — whether the model splits them into
    the name field or copies the adorned line verbatim into ticker."""
    enable_llm(db_session)
    db_session.add_all([WatchlistItem(ticker="KDP"), WatchlistItem(ticker="AAA")])
    db_session.commit()
    stub_closes(monkeypatch, pd.DataFrame())
    report = make_report(db_session)
    stub_chat["answers"] = [
        '{"calls": ['
        '{"ticker": "KDP", "name": "Keurig Dr Pepper", "action": "buy",'
        ' "size": "~$100", "rationale": "r", "horizon": ""},'
        '{"ticker": "AAA (Alpha Co)", "action": "buy", "size": "",'
        ' "rationale": "r", "horizon": ""}'
        "]}"
    ]

    assert advice.extract_for_report(db_session, report) == 2
    by = {c.ticker: c for c in db_session.query(AdviceCall).all()}
    assert set(by) == {"KDP", "AAA"}
    assert by["KDP"].name == "Keurig Dr Pepper"
    assert by["AAA"].name == "Alpha Co"  # verbatim-copy fallback


def test_adorned_ticker_reversed_order_swaps_and_prose_stays_junk(
    db_session, stub_chat, monkeypatch
):
    """The verbatim slip can also come reversed — "Adidas (ADS.DE)"
    must store ADS.DE with Adidas as the name, never a Adidas
    fake symbol; and a mixed-case word with a prose parenthetical
    ("Nvidia (great chips)") is junk to drop, not a call."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="ADS.DE"))
    db_session.commit()
    stub_closes(monkeypatch, pd.DataFrame())
    report = make_report(db_session)
    stub_chat["answers"] = [
        '{"calls": ['
        '{"ticker": "Adidas (ADS.DE)", "action": "buy", "size": "",'
        ' "rationale": "r", "horizon": ""},'
        '{"ticker": "Nvidia (great chips)", "action": "buy", "size": "",'
        ' "rationale": "r", "horizon": ""}'
        "]}"
    ]

    assert advice.extract_for_report(db_session, report) == 1
    call = db_session.query(AdviceCall).one()
    assert call.ticker == "ADS.DE"
    assert call.name == "Adidas"


def test_new_call_name_falls_back_to_pool_then_provider(
    db_session, stub_chat, monkeypatch
):
    """No name in the text: the discovery pool answers first
    (case-insensitively), then the provider info lookup — and a name known
    nowhere stores NULL rather than blocking the call."""
    enable_llm(db_session)
    db_session.add(Candidate(ticker="bbb", name="Bravo Industries", source="gap"))
    db_session.add_all(
        [WatchlistItem(ticker=t) for t in ("BBB", "DDD", "EEE")]
    )
    db_session.commit()
    stub_closes(monkeypatch, pd.DataFrame())
    monkeypatch.setattr(
        market_data,
        "get_info",
        lambda ticker: {"shortName": "Delta Corp"} if ticker == "DDD" else {},
    )
    report = make_report(db_session)
    stub_chat["answers"] = [
        '{"calls": ['
        '{"ticker": "BBB", "action": "buy", "size": "", "rationale": "r", "horizon": ""},'
        '{"ticker": "DDD", "action": "buy", "size": "", "rationale": "r", "horizon": ""},'
        '{"ticker": "EEE", "action": "buy", "size": "", "rationale": "r", "horizon": ""}'
        "]}"
    ]

    assert advice.extract_for_report(db_session, report) == 3
    by = {c.ticker: c for c in db_session.query(AdviceCall).all()}
    assert by["BBB"].name == "Bravo Industries"  # pool, case-insensitive
    assert by["DDD"].name == "Delta Corp"        # provider lookup
    assert by["EEE"].name is None                # known nowhere — stays NULL


def test_name_lookup_swallows_provider_blowups(db_session, monkeypatch):
    """The extraction-time lookup is guarded: a raising provider yields
    None, never an error that could fail a report over a cosmetic field."""

    def _boom(ticker):
        raise RuntimeError("provider down")

    monkeypatch.setattr(market_data, "get_info", _boom)
    assert advice._resolve_name(db_session, "EEE") is None


def test_fold_adopts_a_new_name_and_keeps_the_standing_one(
    db_session, stub_chat, monkeypatch
):
    """Name follows the horizon/rationale fold doctrine: a stated name moves
    the row, a nameless pass leaves the standing one alone."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="KDP"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(30, {"KDP": (70.0, 75.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [
        '{"calls": [{"ticker": "KDP", "name": "Keurig Dr Pepper",'
        ' "action": "buy", "size": "", "rationale": "r", "horizon": ""}]}'
    ]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=3)
    stub_chat["answers"] = [one_call("KDP", "buy", "", "")]  # nameless pass
    assert advice.extract_for_report(db_session, r2) == 0  # folds
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2
    assert call.name == "Keurig Dr Pepper"  # standing name survives

    r3 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [
        '{"calls": [{"ticker": "KDP", "name": "Keurig Dr Pepper, Inc.",'
        ' "action": "buy", "size": "", "rationale": "r", "horizon": ""}]}'
    ]
    assert advice.extract_for_report(db_session, r3) == 0
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 3
    assert call.name == "Keurig Dr Pepper, Inc."  # newly stated name adopted


def test_fold_fills_a_null_name_from_the_pool(db_session, stub_chat, monkeypatch):
    """A pre-0019 row folding with a nameless extraction runs the fallback
    lookups, so daily re-affirmations fill legacy rows organically (the
    chosen design over a backfill script)."""
    enable_llm(db_session)
    db_session.add(
        AdviceCall(
            report_id=1, kind="moves",
            created_at=datetime.now(timezone.utc) - timedelta(days=5),
            ticker="LEG", action="buy",
        )
    )
    db_session.add(Candidate(ticker="LEG", name="Legacy Corp", source="gap"))
    db_session.add(WatchlistItem(ticker="LEG"))
    db_session.commit()
    stub_closes(monkeypatch, pd.DataFrame())

    report = make_report(db_session)
    stub_chat["answers"] = [one_call("LEG", "buy", "", "")]
    assert advice.extract_for_report(db_session, report) == 0  # folds
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2
    assert call.name == "Legacy Corp"


def test_scorecard_returns_names_and_borrows_pool_names_on_read(
    db_session, monkeypatch
):
    """Rows carry their stored name; a NULL-name row is patched for display
    from the discovery pool without any write or provider call — reads stay
    offline."""
    when = datetime.now(timezone.utc) - timedelta(days=10)
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="NAMED", action="buy", name="Named Corp"),
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="POOLED", action="buy"),
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="BARE", action="buy"),
            Candidate(ticker="POOLED", name="Pooled Industries", source="gap"),
        ]
    )
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(20, {"NAMED": (10.0, 11.0)}))

    def _bomb(ticker):
        raise AssertionError("scorecard read must not hit the info provider")

    monkeypatch.setattr(market_data, "get_info", _bomb)

    res = get_scorecard(db_session)
    by = {c.ticker: c for c in res.calls}
    assert by["NAMED"].name == "Named Corp"
    assert by["POOLED"].name == "Pooled Industries"  # display-only borrow
    assert by["BARE"].name is None
    # The borrow never landed in the table.
    assert (
        db_session.query(AdviceCall).filter_by(ticker="POOLED").one().name is None
    )


def test_horizon_caps_verdict_and_expires_early(db_session, monkeypatch):
    """A buy judged to its event: the price rose into the event then
    collapsed after — a hit on its own window, expired well before 90 days."""
    now = datetime.now(timezone.utc)
    call_day = date.today() - timedelta(days=30)
    event = date.today() - timedelta(days=20)
    db_session.add(
        AdviceCall(report_id=1, kind="moves", created_at=now - timedelta(days=30),
                   ticker="EVNT", action="buy", horizon_date=event)
    )
    db_session.commit()
    upto = pd.date_range(
        pd.Timestamp(call_day), pd.Timestamp(event + timedelta(days=3)), freq="D"
    )
    after = pd.date_range(
        pd.Timestamp(event + timedelta(days=4)), pd.Timestamp(date.today()), freq="D"
    )
    series = pd.concat(
        [
            pd.Series(
                [100 + 20 * i / max(1, len(upto) - 1) for i in range(len(upto))],
                index=upto,
            ),
            pd.Series([40.0] * len(after), index=after),
        ]
    )
    stub_closes(monkeypatch, pd.DataFrame({"EVNT": series}))

    res = get_scorecard(db_session)
    c = res.calls[0]
    assert c.status == "expired"  # the event ended the window, not the 90 days
    assert c.ret_90_pct is None
    assert c.ret_now_pct == pytest.approx(20.0, abs=1.5)  # capped at event+buffer
    assert c.hit is True  # the collapse after the event doesn't count


def test_follow_window_ends_at_the_event(db_session):
    """'Trim before the print': selling after the print is not following."""
    when = datetime.now(timezone.utc) - timedelta(days=30)
    event = when.date() + timedelta(days=5)
    db_session.add_all(
        [
            Transaction(ticker="EARLY", type=TxType.BUY, date=date(2025, 1, 1),
                        quantity=10, price=10),
            Transaction(ticker="EARLY", type=TxType.SELL,
                        date=when.date() + timedelta(days=4), quantity=3, price=12),
            Transaction(ticker="LATE", type=TxType.BUY, date=date(2025, 1, 1),
                        quantity=10, price=10),
            Transaction(ticker="LATE", type=TxType.SELL,
                        date=when.date() + timedelta(days=9), quantity=3, price=12),
        ]
    )
    db_session.commit()
    all_txs = db_session.query(Transaction).order_by(Transaction.date).all()

    def call(ticker):
        return AdviceCall(report_id=1, kind="moves", created_at=when,
                          ticker=ticker, action="trim", horizon_date=event)

    assert advice._followed(call("EARLY"), all_txs) == "yes"  # before the event
    assert advice._followed(call("LATE"), all_txs) == "no"  # in 14d, past the event


def test_recall_after_the_event_opens_a_new_call(db_session, stub_chat, monkeypatch):
    """The event chapter closes at its horizon: a later re-affirmation is a
    NEW call even though 90 days haven't passed."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(40, {"AMGN": (300.0, 320.0)}))
    r1 = make_report(db_session, days_ago=20)
    h = (r1.created_at.date() + timedelta(days=5)).isoformat()  # event 15d ago
    stub_chat["answers"] = [
        f'{{"calls": [{{"ticker": "AMGN", "action": "trim", "size": "", '
        f'"rationale": "before the print", "horizon": "{h}"}}]}}'
    ]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=1)
    stub_chat["answers"] = [one_call("AMGN", "trim")]
    assert advice.extract_for_report(db_session, r2) == 1  # not a fold
    assert db_session.query(AdviceCall).count() == 2


def test_far_horizon_never_extends_the_window(db_session, monkeypatch):
    """A stated date beyond the 90-day backstop leaves the window at 90."""
    when = datetime.now(timezone.utc) - timedelta(days=100)
    db_session.add(
        AdviceCall(report_id=1, kind="moves", created_at=when, ticker="FARH",
                   action="buy", horizon_date=date.today() + timedelta(days=30))
    )
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(120, {"FARH": (100.0, 130.0)}))

    res = get_scorecard(db_session)
    c = res.calls[0]
    assert c.status == "expired"  # the 90d backstop still ends it
    assert c.ret_90_pct is not None  # the full 90d window completed normally


def test_scorecard_benchmark_excess_verdicts(db_session, monkeypatch):
    """The second verdict strips beta (audit #6): a buy that rose 10% while
    the benchmark rose 20% is an absolute hit but an excess MISS — it lost
    to just holding the market; a trim whose ticker then lagged the market
    is an excess hit (the freed capital earned the benchmark instead). Both
    ride one closes fetch — the benchmark is just another column — and a
    frame without the benchmark degrades to None, never a crash."""
    when = datetime.now(timezone.utc) - timedelta(days=10)
    hold(db_session, "LAG")
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="RIDE", action="buy"),
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="LAG", action="trim"),
        ]
    )
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(20, {
        "RIDE": (100.0, 110.0),   # +10% — but the market did +20%
        "LAG": (100.0, 95.0),     # -5% while the market rose +20%
        "SPY": (100.0, 120.0),    # the default benchmark
    }))

    calls, _, overall = advice.scorecard(db_session)
    by = {c.ticker: c for c in calls}
    assert by["RIDE"].hit is True and by["RIDE"].hit_excess is False
    assert by["RIDE"].excess_now_pct is not None
    assert by["RIDE"].excess_now_pct < 0
    # Trim: price fell -5% (absolute hit) but lagged the +20% market by -25%
    # — for a sell-side call LAGGING the benchmark is the excess HIT.
    assert by["LAG"].hit is True and by["LAG"].hit_excess is True
    assert overall.benchmark == "SPY"
    assert overall.scored_excess == 2 and overall.hits_excess == 1
    assert overall.hit_rate_excess == 50.0

    # No benchmark column stored -> excess is honestly unknowable.
    stub_closes(monkeypatch, closes_frame(20, {"RIDE": (100.0, 110.0)}))
    calls, _, overall = advice.scorecard(db_session)
    by = {c.ticker: c for c in calls}
    assert by["RIDE"].hit is True and by["RIDE"].hit_excess is None
    assert overall.hit_rate_excess is None and overall.scored_excess == 0


def _extracted_report(db, kind: str, days_ago: float) -> AdvisorReport:
    """A stored report that already had its extraction pass — the silence
    stream the lapse check counts."""
    now = datetime.now(timezone.utc)
    r = AdvisorReport(
        kind=kind, created_at=now - timedelta(days=days_ago), model="m",
        digest="d", content="## Bottom line\nnothing new",
        calls_extracted_at=now,
    )
    db.add(r)
    db.commit()
    return r


def test_lapse_abandoned_entry_proposals(db_session, monkeypatch):
    """A buy proposal its own lens stops repeating LAPSES (audit #3): after
    LAPSE_SILENT_REPORTS extracted same-kind reports without a re-pitch it
    leaves the open list, is judged only to the first silent report's date,
    and stays OUT of the ignored bucket. One silent report isn't enough,
    other kinds' reports don't count, unextracted reports don't count, and
    sell-side calls never lapse."""
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=20)  # follow window closed 6 days ago
    hold(db_session, "HELD")
    db_session.add_all(
        [
            # The abandoned proposal: two extracted moves reports since.
            AdviceCall(report_id=1, kind="moves", created_at=made,
                       ticker="GONE", action="buy"),
            # Identical twin, affirmed after those reports -> zero silents.
            AdviceCall(report_id=1, kind="moves", created_at=made,
                       ticker="TWIN", action="buy",
                       last_affirmed_at=now - timedelta(days=1)),
            # Sell-side with the same silence: held positions never lapse.
            AdviceCall(report_id=1, kind="moves", created_at=made,
                       ticker="HELD", action="trim"),
        ]
    )
    db_session.commit()
    r1 = _extracted_report(db_session, "moves", 7)
    _extracted_report(db_session, "moves", 5)
    _extracted_report(db_session, "review", 6)  # other kind — never counts
    stub_closes(monkeypatch, closes_frame(30, {
        "GONE": (100.0, 130.0), "TWIN": (100.0, 130.0), "HELD": (100.0, 130.0),
    }))

    calls, _, overall = advice.scorecard(db_session)
    by = {c.ticker: c for c in calls}
    assert by["GONE"].status == "lapsed"
    assert by["GONE"].lapsed_on == r1.created_at.date()
    assert by["TWIN"].status == "open" and by["TWIN"].lapsed_on is None
    assert by["HELD"].status == "open"  # sell-side: silence keeps it live
    # Judged only to the first silent report — the twin rode the full path.
    assert by["GONE"].ret_now_pct is not None
    assert by["GONE"].ret_now_pct < by["TWIN"].ret_now_pct
    # Abandoned, not ignored: HELD closed its window unacted (genuinely
    # ignored); TWIN's window runs from its affirmation yesterday, so it is
    # still pending; GONE is counted apart.
    assert overall.lapsed_calls == 1
    assert overall.ignored_calls == 1

    # One silent report only -> still open.
    db_session.query(AdviceCall).filter_by(ticker="GONE").update(
        {"last_affirmed_at": now - timedelta(days=6)}
    )
    db_session.commit()
    calls, _, overall = advice.scorecard(db_session)
    assert {c.ticker: c.status for c in calls}["GONE"] == "open"

    # An unextracted report is not silence — it never had its chance.
    db_session.query(AdviceCall).filter_by(ticker="GONE").update(
        {"last_affirmed_at": None}
    )
    db_session.query(AdvisorReport).update({"calls_extracted_at": None})
    db_session.commit()
    calls, _, overall = advice.scorecard(db_session)
    assert {c.ticker: c.status for c in calls}["GONE"] == "open"


def test_lapsed_call_is_not_folded_into_by_a_repitch(
    db_session, stub_chat, monkeypatch
):
    """A re-pitch after a lapse is a NEW opinion: it must open its own row
    with a fresh anchor date, not fold affirmation xN into the abandoned
    one."""
    enable_llm(db_session)
    now = datetime.now(timezone.utc)
    db_session.add(AdviceCall(report_id=1, kind="moves",
                              created_at=now - timedelta(days=20),
                              ticker="AGN", action="buy"))
    db_session.add(WatchlistItem(ticker="AGN"))
    db_session.commit()
    _extracted_report(db_session, "moves", 7)
    _extracted_report(db_session, "moves", 5)
    stub_closes(monkeypatch, pd.DataFrame())
    report = make_report(db_session)  # moves, today — the re-pitch
    stub_chat["answers"] = [one_call("AGN", "buy")]

    assert advice.extract_for_report(db_session, report) == 1  # NEW row
    rows = db_session.query(AdviceCall).filter_by(ticker="AGN").all()
    assert len(rows) == 2
    assert all(r.times_affirmed == 1 for r in rows)


@pytest.mark.parametrize("action", ["buy", "trim"])
def test_repitch_of_an_executed_call_after_silence_opens_a_new_row(
    db_session, stub_chat, monkeypatch, action
):
    """The investor bought on the call, the
    desk dropped the name for four trading days, then pitched a "second
    buy" funded by the next deposit — and the registry folded that add into
    the row already marked followed, so the Today box and the Open list
    stayed empty. An executed call its lens fell silent on for
    LAPSE_SILENT_TRADING_DAYS trading days is closed for folding: the
    re-pitch opens its own row, open and unacted, while the followed row
    keeps its record untouched. Same rule on the sell side — a followed
    trim re-pitched a week later is a second trim."""
    enable_llm(db_session)
    if action == "buy":
        db_session.add(WatchlistItem(ticker="ADD"))  # the fill is the only holding
        db_session.commit()
    else:
        hold(db_session, "ADD")
    stub_closes(monkeypatch, closes_frame(30, {"ADD": (100.0, 110.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("ADD", action, "~$100", "first tranche")]
    assert advice.extract_for_report(db_session, r1) == 1
    # Executed the next day, inside the follow window.
    db_session.add(
        Transaction(ticker="ADD", type=TxType.BUY if action == "buy" else TxType.SELL,
                    date=date.today() - timedelta(days=9), quantity=1, price=100)
    )
    db_session.commit()
    # The desk then dropped the name: silent extracted reports spanning
    # well over three trading days, whatever today's weekday.
    for days_ago in (7, 5, 3):
        _extracted_report(db_session, "moves", days_ago)

    r2 = make_report(db_session)  # today: the re-pitch
    stub_chat["answers"] = [one_call("ADD", action, "~$100", "a second tranche")]
    assert advice.extract_for_report(db_session, r2) == 1  # a NEW row, not a fold

    old, new = db_session.query(AdviceCall).order_by(AdviceCall.id).all()
    assert old.report_id == r1.id and old.times_affirmed == 1
    assert old.last_affirmed_at.date() == r1.created_at.date()
    assert old.rationale == "first tranche"
    assert new.report_id == r2.id and new.times_affirmed == 1
    assert local_date_of_utc(new.created_at) == date.today()
    rows, _, _ = advice.scorecard(db_session)
    by = {r.id: r for r in rows}
    assert by[old.id].status == "followed"
    assert by[new.id].status == "open"


def test_recall_of_an_executed_call_folds_until_the_silence_threshold(
    db_session, stub_chat, monkeypatch
):
    """E6 stands: the desk restating an executed call in the days right
    after the fill (one silent report between, a single trading day) is
    acknowledging it — a fold. Only silence spanning
    LAPSE_SILENT_TRADING_DAYS trading days, counted from the LAST
    affirmation, turns the next restatement into a new row."""
    enable_llm(db_session)
    now = datetime.now(timezone.utc)
    # Anchor two Mondays back so every weekday below is in the past.
    monday = (now - timedelta(days=now.weekday() + 14)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )

    def ago(stamp: datetime) -> float:
        return (now - stamp).total_seconds() / 86400

    db_session.add(WatchlistItem(ticker="ADD"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(30, {"ADD": (100.0, 110.0)}))
    r1 = make_report(db_session, days_ago=ago(monday))
    stub_chat["answers"] = [one_call("ADD", "buy", "~$100")]
    assert advice.extract_for_report(db_session, r1) == 1
    db_session.add(Transaction(ticker="ADD", type=TxType.BUY, date=local_date_of_utc(monday),
                               quantity=1, price=100))
    db_session.commit()
    _extracted_report(db_session, "moves", ago(monday + timedelta(days=1)))  # Tue: silent
    wed = make_report(db_session, days_ago=ago(monday + timedelta(days=2)))
    stub_chat["answers"] = [one_call("ADD", "buy", "~$100", "still adding")]
    assert advice.extract_for_report(db_session, wed) == 0  # one trading day: a fold
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2 and call.rationale == "still adding"
    # Thu, Fri, Mon silent: three trading days after the Wednesday fold.
    for days in (3, 4, 7):
        _extracted_report(db_session, "moves", ago(monday + timedelta(days=days)))
    tue = make_report(db_session, days_ago=ago(monday + timedelta(days=8)))
    stub_chat["answers"] = [one_call("ADD", "buy", "~$100", "a second tranche")]
    assert advice.extract_for_report(db_session, tue) == 1  # a new row
    assert db_session.query(AdviceCall).count() == 2


def test_unacted_add_on_a_held_name_keeps_folding_through_silence(
    db_session, stub_chat, monkeypatch
):
    """The boundary of the rule: a buy on a name the investor already held
    that they did NOT act on neither lapses (held, so not an abandoned
    pick) nor closes for folding after silence — the re-pitch folds into
    the one open row, so a ticker never carries two open calls."""
    enable_llm(db_session)
    hold(db_session, "ADD")
    stub_closes(monkeypatch, closes_frame(30, {"ADD": (100.0, 110.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("ADD", "buy", "~$100")]
    assert advice.extract_for_report(db_session, r1) == 1
    for days_ago in (7, 5, 3):
        _extracted_report(db_session, "moves", days_ago)
    r2 = make_report(db_session)
    stub_chat["answers"] = [one_call("ADD", "buy", "~$100", "again")]
    assert advice.extract_for_report(db_session, r2) == 0  # a fold
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2
    rows, _, _ = advice.scorecard(db_session)
    assert [r.status for r in rows] == ["open"]


def test_scorecard_routes_win_over_the_report_id_catchall(monkeypatch):
    """Real HTTP routing, not direct function calls: /api/advisor/scorecard
    is one route-reorder away from being swallowed by /api/advisor/{report_id}
    (which would 422 trying to parse "scorecard" as an int). Locks in the
    registration order — and that numeric ids still reach the report route.
    TestClient is used without its context manager on purpose: no lifespan,
    so no migrations or background maintenance run against the real DB. It
    serves sync endpoints from a worker thread, so this test brings its own
    thread-safe in-memory engine instead of the shared db_session fixture."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.database import Base, get_db
    from app.main import app
    from app.services import advice_backfill, llm_gate

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    session = factory()
    app.dependency_overrides[get_db] = lambda: session
    # The backfill launcher opens its own sessions — point it at this DB, not
    # the app's real one.
    monkeypatch.setattr(advice_backfill, "SessionLocal", factory)
    try:
        client = TestClient(app)

        res = client.get("/api/advisor/scorecard")
        assert res.status_code == 200  # not 422 from the int parser
        assert res.json() == {
            "calls": [],
            "summary": [],
            "overall": None,
            "remaining_unextracted": 0,
        }

        res = client.post("/api/advisor/scorecard/extract", json={"limit": 5})
        assert res.status_code == 200  # resolves; nothing pending -> no-op
        body = res.json()
        assert body["running"] is False
        assert body["remaining_unextracted"] == 0
        assert llm_gate.current() is None  # the no-op never touched the gate

        res = client.get("/api/advisor/scorecard/extract")
        assert res.status_code == 200  # the status route resolves too
        assert res.json()["running"] is False

        # The Monday recap resolves too (and reads an empty record honestly).
        res = client.get("/api/advisor/recap")
        assert res.status_code == 200
        assert res.json()["summary"].endswith("no calls on record yet.")
        assert res.json()["items"] == [] and res.json()["counts"] == {}
        res = client.get("/api/advisor/recap?week=2026-09-02")
        assert (res.json()["week_start"], res.json()["week_end"]) == ("2026-08-31", "2026-09-06")

        # Numeric ids still take the catch-all to the report route.
        assert client.get("/api/advisor/999").status_code == 404

        # The call-delete route resolves (404 = reached the handler, not
        # swallowed by the DELETE /{report_id} catch-all).
        assert client.delete("/api/advisor/scorecard/calls/999").status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)
        session.close()
        advice_backfill._state = advice_backfill.BackfillState()


def test_deleting_report_removes_its_calls(db_session, stub_chat, monkeypatch):
    from app.services import advisor

    enable_llm(db_session)
    hold(db_session, "XXX")
    stub_closes(monkeypatch, pd.DataFrame())
    report = make_report(db_session, kind="moves")
    stub_chat["answers"] = [one_call("XXX", "exit")]
    advice.extract_for_report(db_session, report)
    assert db_session.query(AdviceCall).count() == 1

    assert advisor.delete_report(db_session, report.id) is True
    assert db_session.query(AdviceCall).count() == 0


def test_delete_call_removes_one_row(db_session):
    """The API-only escape hatch for bug-born rows: deletes exactly the one
    call, idempotence signalled by False."""
    when = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.add_all([
        AdviceCall(report_id=1, kind="moves", created_at=when,
                   ticker="SYY", action="buy"),
        AdviceCall(report_id=1, kind="moves", created_at=when,
                   ticker="KEEP", action="buy"),
    ])
    db_session.commit()
    fms = db_session.query(AdviceCall).filter_by(ticker="SYY").one()

    assert advice.delete_call(db_session, fms.id) is True
    assert advice.delete_call(db_session, fms.id) is False  # already gone
    assert {c.ticker for c in db_session.query(AdviceCall).all()} == {"KEEP"}


def test_positionless_sell_calls_are_rejections_not_calls(
    db_session, stub_chat, monkeypatch
):
    """'Exit ROST' about a name never owned is the adviser rejecting a
    candidate, not a call anyone can act on — nothing is stored."""
    enable_llm(db_session)
    stub_closes(monkeypatch, pd.DataFrame())
    report = make_report(db_session)
    stub_chat["answers"] = [one_call("ROST", "exit", "", "NKE is the better vehicle")]
    assert advice.extract_for_report(db_session, report) == 0
    assert db_session.query(AdviceCall).count() == 0
    db_session.refresh(report)
    assert report.calls_extracted_at is not None


def test_positionless_sell_still_reverses_a_standing_entry(
    db_session, stub_chat, monkeypatch
):
    """The adviser proposes an entry, then rejects the name before the
    investor ever buys: the entry call is REVERSED (real signal), but no
    bogus exit row appears."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="DAU0.F"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(30, {"DAU0.F": (100.0, 110.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("DAU0.F", "buy", "2%", "fortress balance sheet")]
    advice.extract_for_report(db_session, r1)

    r2 = make_report(db_session, days_ago=2)
    stub_chat["answers"] = [one_call("DAU0.F", "exit", "", "quality concerns")]
    assert advice.extract_for_report(db_session, r2) == 0

    call = db_session.query(AdviceCall).one()
    assert call.action == "buy"
    assert call.reversed_at is not None
    assert call.reversed_at.date() == r2.created_at.date()


def test_future_trade_does_not_split_the_standing_call(
    db_session, stub_chat, monkeypatch
):
    """The six-SRG.MI-rows bug: during chronological re-extraction, a trade
    that hadn't happened yet at a report's date must not close the standing
    call — the re-affirmation folds, and the eventual single purchase marks
    ONE call followed, not a pile."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="SRG.MI"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(30, {"SRG.MI": (14.0, 15.0)}))
    r1 = make_report(db_session, days_ago=10)
    stub_chat["answers"] = [one_call("SRG.MI", "buy", "small", "sector diversification")]
    advice.extract_for_report(db_session, r1)

    # The purchase lands on day -3 — AFTER the second report's date (day -5)
    # but inside the first call's follow window.
    db_session.add(
        Transaction(ticker="SRG.MI", type=TxType.BUY,
                    date=date.today() - timedelta(days=3), quantity=5, price=14)
    )
    db_session.commit()

    r2 = make_report(db_session, days_ago=5)
    stub_chat["answers"] = [one_call("SRG.MI", "buy", "", "still compelling")]
    assert advice.extract_for_report(db_session, r2) == 0  # folds, no new row

    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 2
    # And on read, the merged call is followed by that single purchase.
    res = get_scorecard(db_session)
    assert res.calls[0].status == "followed"


def test_pending_calls_sit_in_neither_followed_nor_ignored_bucket(
    db_session, monkeypatch
):
    """A call still inside its 14-day follow window is a pending decision —
    only a window that closed without action counts as ignored."""
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="moves",
                       created_at=datetime.now(timezone.utc) - timedelta(days=3),
                       ticker="PEND", action="buy"),
            AdviceCall(report_id=1, kind="moves",
                       created_at=datetime.now(timezone.utc) - timedelta(days=30),
                       ticker="MISSED", action="buy"),
        ]
    )
    db_session.commit()
    stub_closes(
        monkeypatch,
        closes_frame(40, {"PEND": (100.0, 105.0), "MISSED": (100.0, 110.0)}),
    )
    res = get_scorecard(db_session)
    o = res.overall
    assert o.calls == 2
    assert o.followed_calls == 0
    assert o.ignored_calls == 1  # only MISSED — PEND is still decidable


def test_overall_buckets_survive_multiple_kinds(db_session, monkeypatch):
    """Regression: the per-kind summary loop's local `followed_rows`
    comprehension used to shadow the whole-record accumulator, so with more
    than one kind the overall reported the LAST lens's followed count."""
    when = datetime.now(timezone.utc) - timedelta(days=30)
    db_session.add_all(
        [
            AdviceCall(report_id=1, kind="moves", created_at=when,
                       ticker="AAA", action="buy"),
            # A second kind sorting AFTER "moves" with nothing followed.
            AdviceCall(report_id=2, kind="review", created_at=when,
                       ticker="BBB", action="buy"),
            Transaction(ticker="AAA", type=TxType.BUY,
                        date=when.date() + timedelta(days=1),
                        quantity=1, price=10),
        ]
    )
    db_session.commit()
    stub_closes(
        monkeypatch, closes_frame(40, {"AAA": (100.0, 110.0), "BBB": (100.0, 90.0)})
    )
    res = get_scorecard(db_session)
    assert res.overall.followed_calls == 1  # AAA, despite review coming last
    assert res.overall.ignored_calls == 1  # BBB's window closed unacted


# ---------- anchor levels: provenance at extraction, offered on read ----------


def _stub_levels(monkeypatch, zones):
    """Give the provenance check a deterministic S/R recompute."""
    monkeypatch.setattr(
        market_data,
        "get_history",
        lambda ticker, period="1y": pd.DataFrame(
            {"Low": [1.0, 1.0], "High": [2.0, 2.0], "Close": [1.5, 1.5]}
        ),
    )
    monkeypatch.setattr(
        advice.technicals,
        "sr_levels",
        lambda df, **k: [{"level": z, "touches": 1, "last_touch": ""} for z in zones],
    )


def _level_call(ticker: str, action: str, level: str) -> str:
    return (
        '{"calls": [{"ticker": "%s", "action": "%s", "size": "", '
        '"rationale": "r", "horizon": "", "level": "%s"}]}' % (ticker, action, level)
    )


def test_level_stored_only_with_provenance(db_session, stub_chat, monkeypatch):
    """A stated anchor is kept when it matches a computed S/R zone; a number
    matching none is dropped while the call itself survives."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="ENEL.MI", target_price=None))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"ENEL.MI": (80.0, 82.0)}))
    _stub_levels(monkeypatch, [78.4])

    stub_chat["answers"] = [_level_call("ENEL.MI", "buy", "78.40")]
    advice.extract_for_report(db_session, make_report(db_session))
    call = db_session.query(AdviceCall).one()
    assert call.level == pytest.approx(78.4)

    # Second ticker, invented number: no zone within tolerance -> level None.
    db_session.add(WatchlistItem(ticker="UNH", target_price=None))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"UNH": (270.0, 275.0)}))
    _stub_levels(monkeypatch, [250.0])
    stub_chat["answers"] = [_level_call("UNH", "buy", "271.00")]
    advice.extract_for_report(db_session, make_report(db_session))
    unh = db_session.query(AdviceCall).filter_by(ticker="UNH").one()
    assert unh.level is None  # dropped, not stored
    assert unh.action == "buy"  # the call itself survived


def test_level_sanity_band_when_sr_unavailable(db_session, stub_chat, monkeypatch):
    """Network-degraded fallback: with no S/R recompute the level must at
    least sit near the call-day price; far-off numbers are dropped."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="AAPL", target_price=None))
    db_session.add(WatchlistItem(ticker="MSFT", target_price=None))
    db_session.commit()

    def boom(ticker, period="1y"):
        raise RuntimeError("yahoo down")

    monkeypatch.setattr(market_data, "get_history", boom)
    stub_closes(
        monkeypatch, closes_frame(10, {"AAPL": (100.0, 102.0), "MSFT": (300.0, 310.0)})
    )

    stub_chat["answers"] = [_level_call("AAPL", "buy", "95.00")]  # within ±30%
    advice.extract_for_report(db_session, make_report(db_session))
    assert db_session.query(AdviceCall).filter_by(
        ticker="AAPL"
    ).one().level == pytest.approx(95.0)

    stub_chat["answers"] = [_level_call("MSFT", "buy", "12.00")]  # nonsense
    advice.extract_for_report(db_session, make_report(db_session))
    assert db_session.query(AdviceCall).filter_by(ticker="MSFT").one().level is None


def test_level_fold_is_adopt_if_present(db_session, stub_chat, monkeypatch):
    """A fold with a newly stated anchor adopts it; a fold without one keeps
    the standing anchor — same rule as horizon/rationale."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="ENEL.MI", target_price=None))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"ENEL.MI": (80.0, 82.0)}))
    _stub_levels(monkeypatch, [78.4, 76.0])

    stub_chat["answers"] = [_level_call("ENEL.MI", "buy", "78.40")]
    advice.extract_for_report(db_session, make_report(db_session, days_ago=2))

    stub_chat["answers"] = [one_call("ENEL.MI", "buy")]  # no level field at all
    advice.extract_for_report(db_session, make_report(db_session, days_ago=1))
    call = db_session.query(AdviceCall).one()
    assert call.level == pytest.approx(78.4)  # kept
    assert call.times_affirmed == 2

    stub_chat["answers"] = [_level_call("ENEL.MI", "buy", "76.00")]
    advice.extract_for_report(db_session, make_report(db_session))
    db_session.refresh(call)
    assert call.level == pytest.approx(76.0)  # adopted
    assert call.times_affirmed == 3


def _seed_level_call(db, ticker, action, level, days_ago_made=20, **bar_kw):
    made = datetime.now(timezone.utc) - timedelta(days=days_ago_made)
    db.add(
        AdviceCall(
            report_id=1,
            kind="moves",
            created_at=made,
            ticker=ticker,
            action=action,
            size_hint="",
            rationale="",
            level=level,
            last_affirmed_at=made,
            times_affirmed=1,
            price_at_call=100.0,
            currency="USD",
        )
    )
    for i in range(days_ago_made + 1):
        day = (made + timedelta(days=i)).date()
        db.add(PriceBar(ticker=ticker, date=day, close=100.0, **bar_kw))
    db.commit()
    return made


def test_never_offered_leaves_the_ignored_bucket(db_session, monkeypatch):
    """Follow window closed, unacted, and the anchor never printed: the call
    resolves never-offered — out of ignored and the averages, direction still
    graded — while an open call's unoffered anchor stays just 'not yet'."""
    _seed_level_call(db_session, "AAPL", "buy", 90.0, low=95.0, high=105.0)
    stub_closes(monkeypatch, closes_frame(20, {"AAPL": (100.0, 110.0)}))

    rows, _, overall = advice.scorecard(db_session)
    row = rows[0]
    assert row.level_offered is False
    assert row.never_offered is True
    assert overall.never_offered_calls == 1
    assert overall.ignored_calls == 0
    assert row.hit is not None  # direction still graded from the call date

    # A fresh call (window open) is pending, not excused.
    db_session.query(AdviceCall).delete()
    db_session.query(PriceBar).delete()
    db_session.commit()
    _seed_level_call(db_session, "AAPL", "buy", 90.0, days_ago_made=2, low=95.0, high=105.0)
    rows, _, overall = advice.scorecard(db_session)
    assert rows[0].level_offered is False
    assert rows[0].never_offered is False
    assert overall.never_offered_calls == 0
    assert rows[0].status == "open"


def test_offered_level_scores_normally_and_close_falls_back(db_session, monkeypatch):
    """An anchor the market DID trade at keeps the call in the normal
    buckets; rows without stored ranges judge on the close (sell-side here:
    a close through the level counts as offered)."""
    # Buy whose low touched the anchor once -> offered -> plain ignored.
    made = _seed_level_call(db_session, "AAPL", "buy", 90.0, low=95.0, high=105.0)
    touch_day = (made + timedelta(days=3)).date()
    bar = db_session.query(PriceBar).filter_by(ticker="AAPL", date=touch_day).one()
    bar.low = 89.5
    # Sell-side on a close-only history (pre-0023 rows): close >= level.
    hold(db_session, "MSFT")
    made2 = datetime.now(timezone.utc) - timedelta(days=20)
    db_session.add(
        AdviceCall(
            report_id=1,
            kind="moves",
            created_at=made2,
            ticker="MSFT",
            action="exit",
            size_hint="",
            rationale="",
            level=104.0,
            last_affirmed_at=made2,
            times_affirmed=1,
            price_at_call=100.0,
            currency="USD",
        )
    )
    for i in range(21):
        day = (made2 + timedelta(days=i)).date()
        db_session.add(
            PriceBar(ticker="MSFT", date=day, close=105.0 if i == 4 else 100.0)
        )
    db_session.commit()
    stub_closes(
        monkeypatch, closes_frame(20, {"AAPL": (100.0, 110.0), "MSFT": (100.0, 95.0)})
    )

    rows, _, overall = advice.scorecard(db_session)
    by_ticker = {r.ticker: r for r in rows}
    assert by_ticker["AAPL"].level_offered is True
    assert by_ticker["AAPL"].never_offered is False
    assert by_ticker["MSFT"].level_offered is True  # close fallback saw 105
    assert overall.never_offered_calls == 0
    assert overall.ignored_calls == 2  # both offered, both unacted, windows closed


def test_held_on_counts_rsu_shares(db_session, stub_chat, monkeypatch):
    """A sell-side call on a position held via RSU vest must survive the
    position-less-sell guard — vested shares are real shares."""
    enable_llm(db_session)
    db_session.add(Transaction(ticker="AMZN", type=TxType.RSU,
                               date=date(2026, 2, 9), quantity=3.75, price=200.0))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"AMZN": (220.0, 225.0)}))
    report = make_report(db_session)
    stub_chat["answers"] = [one_call("AMZN", "trim")]
    assert advice.extract_for_report(db_session, report) == 1
    call = db_session.query(AdviceCall).one()
    assert call.ticker == "AMZN" and call.action == "trim"


# ---------------------------------------------------------------------------
# 2026-09-02 review fixes: chronology, followed-call caps, RSU shape, coda
# ---------------------------------------------------------------------------

TRIM_AMGN = """{"calls": [{"ticker": "AMGN", "action": "trim", "size": "~1/3", "rationale": "stretched"}]}"""


def test_new_report_extracts_older_unstamped_reports_first(db_session, stub_chat, monkeypatch):
    """A report whose extraction flaked must be extracted BEFORE a newer one:
    the fold logic judges the ticker's newest row, so the reverse order
    stored a duplicate open call (or left an opposite side unreversed)."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    older = make_report(db_session, days_ago=5)  # its extraction flaked: unstamped
    newer = make_report(db_session, days_ago=0)
    stub_chat["answers"] = [TRIM_AMGN, TRIM_AMGN]

    assert advice.extract_in_order(db_session, newer) is True
    # The older report went to the extractor first.
    assert local_date_of_utc(older.created_at).isoformat() in stub_chat["calls"][0][1]
    assert local_date_of_utc(newer.created_at).isoformat() in stub_chat["calls"][1][1]
    for r in (older, newer):
        db_session.refresh(r)
        assert r.calls_extracted_at is not None
    call = db_session.query(AdviceCall).one()  # folded, not duplicated
    assert call.times_affirmed == 2
    assert call.created_at.date() == older.created_at.date()


def test_new_report_stays_unstamped_while_an_older_one_still_fails(db_session, stub_chat, monkeypatch):
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    older = make_report(db_session, days_ago=5)
    newer = make_report(db_session, days_ago=0)
    stub_chat["answers"] = [llm_providers.ProviderError("flake"), TRIM_AMGN]

    assert advice.extract_in_order(db_session, newer) is False
    assert len(stub_chat["calls"]) == 1  # the newer report was not attempted
    for r in (older, newer):
        db_session.refresh(r)
        assert r.calls_extracted_at is None
    assert db_session.query(AdviceCall).count() == 0


def test_followed_call_is_judged_on_its_real_path_despite_an_earlier_lapse(db_session, monkeypatch):
    """The lens went quiet on day 2 (lapse), the investor bought on day 8
    inside the follow window: the call is followed and its return must run
    the full path, not stop at the lapse day that preceded the trade."""
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=20)
    db_session.add_all([
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="LATE", action="buy"),
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="TWIN", action="buy",
                   last_affirmed_at=now - timedelta(days=1)),  # never lapsed
        Transaction(ticker="LATE", type=TxType.BUY, date=(made + timedelta(days=8)).date(),
                    quantity=1, price=100),
        Transaction(ticker="TWIN", type=TxType.BUY, date=(made + timedelta(days=8)).date(),
                    quantity=1, price=100),
    ])
    db_session.commit()
    _extracted_report(db_session, "moves", 18)
    _extracted_report(db_session, "moves", 16)
    stub_closes(monkeypatch, closes_frame(30, {"LATE": (100.0, 130.0), "TWIN": (100.0, 130.0)}))

    calls, _, _ = advice.scorecard(db_session)
    by = {c.ticker: c for c in calls}
    assert by["LATE"].status == "followed"
    assert by["LATE"].lapsed_on is None
    assert by["LATE"].ret_now_pct == pytest.approx(by["TWIN"].ret_now_pct)


def test_followed_call_is_judged_on_its_real_path_despite_a_stand_down(db_session, monkeypatch):
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=20)
    hold(db_session, "GONE")
    hold(db_session, "TWIN")
    db_session.add_all([
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="GONE", action="exit",
                   superseded_at=made + timedelta(days=3)),  # a hold stood it down on day 3
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="TWIN", action="exit"),
        Transaction(ticker="GONE", type=TxType.SELL, date=(made + timedelta(days=5)).date(),
                    quantity=10, price=100),
        Transaction(ticker="TWIN", type=TxType.SELL, date=(made + timedelta(days=5)).date(),
                    quantity=10, price=100),
    ])
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(30, {"GONE": (100.0, 70.0), "TWIN": (100.0, 70.0)}))

    calls, _, _ = advice.scorecard(db_session)
    by = {c.ticker: c for c in calls}
    assert by["GONE"].status == "followed"
    assert by["GONE"].ret_now_pct == pytest.approx(by["TWIN"].ret_now_pct)


def test_rsu_shares_count_as_held_in_the_follow_shape(db_session, monkeypatch):
    """Vested shares are real shares (as _held_on already knows): a 30-share
    sale out of a 100-share RSU position is a trim done right, not an
    overshoot to zero — and not a completed exit."""
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=10)
    db_session.add_all([
        Transaction(ticker="EMP", type=TxType.RSU, date=date(2025, 1, 1), quantity=100, price=10),
        Transaction(ticker="EMP", type=TxType.SELL, date=(made + timedelta(days=2)).date(),
                    quantity=30, price=12),
        AdviceCall(report_id=1, kind="moves", created_at=made, ticker="EMP", action="trim"),
    ])
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(20, {"EMP": (10.0, 12.0)}))
    (call,), _, _ = advice.scorecard(db_session)
    assert call.followed == "yes"

    call_row = db_session.query(AdviceCall).one()
    call_row.action = "exit"
    db_session.commit()
    (call,), _, _ = advice.scorecard(db_session)
    assert call.followed == "partial"


def test_stood_down_calls_appear_in_the_digest_coda(db_session, monkeypatch):
    from app.services import advisor

    now = datetime.now(timezone.utc)
    hold(db_session, "HELD")
    db_session.add(AdviceCall(report_id=1, kind="moves", created_at=now - timedelta(days=6),
                              ticker="HELD", action="trim",
                              superseded_at=now - timedelta(days=2)))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(20, {"HELD": (100.0, 110.0)}))
    text = "\n".join(advisor._standing_calls_sections(db_session, "moves"))
    assert "Recently resolved:" in text
    assert "HELD" in text and "stood down by a hold" in text


# ---------- 2026-09-06 review: deterministic parser, retryable model reads ----------


SHAPED_BOTTOM_LINE = """\
- MRK (Merck.) — exit full position (~$340) at market; window to 2026-09-08.
- HON (Honeywell.) — exit full position (~$415) at market; last session 2026-09-09.
- CSCO (CSCO Holding) — buy ~$240 staged, in two parts, one at 1,352 and one toward sup 1,318.40, funded by the MRK/HON exit proceeds; window to 2026-09-22.
- MCD (McDonalds) — trim to 4% (≈$130 sale) on a rally toward res 91.60, ahead of earnings 2026-10-28; window to 2026-09-17.
- SBUX (Starbucks) — hold; nothing to add before the results on 2026-09-16.
- UPS (United Parcel.) — watch; not above the 4.60 target; earnings 2026-09-08.
- NVDA (NVIDIA) — watch; the ~$100 buy is off for now.
- CAT (Caterpillar) — trim to ~7.5% before the Aug 12 print.
- Adidas (ADS.DE) — sell half into res 1,650.00.
- INTU (Intuit) — buy ~$95, toward sup 71.50, from cash.
- UNH (UnitedHealth) — buy ~$160, now; the Aug 18 buy stands, add on weakness.
No reductions beyond these today. Ranked calls:
Fund the CSCO tranches from the MRK proceeds first.
"""


def test_bottom_line_parser_reads_the_contract_shape():
    """The machine-shaped bottom line needs no model: ticker, company name,
    action word (with the synonyms the lenses use), sizing convention,
    deadline (a stated window outranks an earnings date; month-name dates
    resolve their year), the sup/res anchor — and the prose lines left
    over are exactly the ones that are not calls."""
    calls, leftovers = advice.parse_bottom_line(SHAPED_BOTTOM_LINE, date(2026, 8, 5))
    by = {c["ticker"]: c for c in calls}
    assert list(by) == [
        "MRK", "HON", "CSCO", "MCD", "SBUX", "UPS", "NVDA", "CAT", "ADS.DE", "INTU", "UNH",
    ]
    assert by["MRK"]["action"] == "exit" and by["MRK"]["size"] == "full position"
    assert by["MRK"]["name"] == "Merck."
    assert by["MRK"]["horizon"] == date(2026, 9, 8) and by["MRK"]["level"] is None
    assert by["HON"]["horizon"] == date(2026, 9, 9)
    assert by["CSCO"]["action"] == "buy" and by["CSCO"]["size"] == "~$240 staged"
    assert by["CSCO"]["level"] == pytest.approx(1318.40)  # the sup, not the zone top
    assert by["CSCO"]["horizon"] == date(2026, 9, 22)
    assert by["MCD"]["action"] == "trim" and by["MCD"]["size"] == "to 4%"
    assert by["MCD"]["level"] == pytest.approx(91.60)
    assert by["MCD"]["horizon"] == date(2026, 9, 17)  # the window, not the earnings day
    assert "on a rally toward res 91.60" in by["MCD"]["rationale"]
    assert by["SBUX"]["action"] == "hold" and by["UPS"]["action"] == "watch"
    assert by["NVDA"]["action"] == "watch" and by["NVDA"]["name"] == "NVIDIA"
    assert by["CAT"]["size"] == "to ~7.5%" and by["CAT"]["horizon"] == date(2026, 8, 12)
    assert by["ADS.DE"]["action"] == "trim" and by["ADS.DE"]["name"] == "Adidas"
    assert by["ADS.DE"]["level"] == pytest.approx(1650.0)
    assert by["INTU"]["size"] == "~$95" and by["INTU"]["level"] == pytest.approx(71.5)
    # A trailing comma never rides into the size, and "the Aug 18 buy" is a
    # reference to the past, not a deadline — no horizon.
    assert by["UNH"]["size"] == "~$160" and by["UNH"]["horizon"] is None
    assert leftovers == [
        "No reductions beyond these today. Ranked calls:",
        "Fund the CSCO tranches from the MRK proceeds first.",
    ]
    assert not any(advice._looks_like_call(line) for line in leftovers)


def test_structured_bottom_line_is_extracted_without_the_model(
    db_session, stub_chat, monkeypatch
):
    """A contract-shaped bottom line stores its commitments, holds and
    watches with ZERO model calls (the stub would raise on a pop)."""
    enable_llm(db_session)
    hold(db_session, "MRK")
    hold(db_session, "MCD")
    db_session.add_all([WatchlistItem(ticker="CSCO"), WatchlistItem(ticker="INTU")])
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"MRK": (18.0, 17.0), "MCD": (76.0, 72.0),
                                               "CSCO": (1340.0, 1350.0), "INTU": (89.0, 90.0)}))
    monkeypatch.setattr(advice, "_validated_level", lambda t, s, r, **k: s)
    report = make_report(
        db_session,
        kind="moves",
        content="## Moves\nProse.\n\n## Bottom line\n" + SHAPED_BOTTOM_LINE,
    )
    n = advice.extract_for_report(db_session, report)
    assert stub_chat["calls"] == []  # no model read at all
    assert n == 4  # MRK exit, MCD trim, CSCO buy, INTU buy (HON/CAT/ADS.DE unheld)
    by = {c.ticker: c for c in db_session.query(AdviceCall).all()}
    assert set(by) == {"MRK", "MCD", "CSCO", "INTU"}
    assert by["CSCO"].level == pytest.approx(1318.40)
    assert by["MRK"].size_hint == "full position"
    db_session.refresh(report)
    assert report.calls_extracted_at is not None


def test_prose_only_cut_off_answer_is_retried_then_left_unstamped(
    db_session, stub_chat, monkeypatch
):
    """The 2026-09-06 finding: a model that writes its reasoning INTO the
    content and hits the token budget must not be read as 'nothing
    committed'. The read is retried once with a larger budget; if that is
    unusable too the report stays unstamped for the backfill."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(10, {"AMGN": (300.0, 320.0)}))
    report = make_report(db_session, kind="moves", content="## Bottom line\nTrim AMGN, it is stretched.")
    prose = llm_providers.ChatResult(
        content="Let me work through each line.\n1. AMGN — trim … Hmm, size is",
        done_reason="length",
    )
    stub_chat["answers"] = [prose, prose]

    with pytest.raises(llm_providers.ProviderError):
        advice.extract_for_report(db_session, report)
    assert [k["max_tokens"] for k in stub_chat["kwargs"]] == [
        advice.EXTRACT_MAX_TOKENS,
        advice.EXTRACT_RETRY_MAX_TOKENS,
    ]
    assert "JSON object only" in stub_chat["calls"][1][0]  # the retry's nudge
    db_session.refresh(report)
    assert report.calls_extracted_at is None
    assert db_session.query(AdviceCall).count() == 0

    # Prose that still carries the JSON object is accepted on the first read.
    stub_chat["answers"] = [
        llm_providers.ChatResult(
            content="Working through it… " + one_call("AMGN", "trim") + " Done.",
            done_reason="length",
        )
    ]
    assert advice.extract_for_report(db_session, report) == 1
    db_session.refresh(report)
    assert report.calls_extracted_at is not None


def test_watch_stands_a_standing_buy_proposal_down_but_not_a_reduction(
    db_session, stub_chat, monkeypatch
):
    """'NVDA — watch; the buy is off for now' retires the buy proposal in
    words (E12); a watch on a held name with a standing trim retires
    nothing — reductions need a hold or an opposite-side call."""
    enable_llm(db_session)
    hold(db_session, "AMGN")
    db_session.add(WatchlistItem(ticker="NVDA"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"NVDA": (200.0, 210.0), "AMGN": (300.0, 320.0)}))
    r1 = make_report(
        db_session, kind="moves", days_ago=3,
        content="## Bottom line\n- NVDA (NVIDIA) — buy ~$100 from cash.\n- AMGN (Amgen) — trim to 6%.",
    )
    assert advice.extract_for_report(db_session, r1) == 2
    r2 = make_report(
        db_session, kind="moves", days_ago=1,
        content="## Bottom line\n- NVDA (NVIDIA) — watch; the ~$100 buy is off for now.\n- AMGN (Amgen) — watch the print.",
    )
    assert advice.extract_for_report(db_session, r2) == 0
    by = {c.ticker: c for c in db_session.query(AdviceCall).all()}
    assert by["NVDA"].superseded_at is not None
    assert by["AMGN"].superseded_at is None
    assert stub_chat["calls"] == []


def test_a_trade_while_the_call_stands_is_following(db_session):
    """E2: the follow window runs from the LAST affirmation. A buy made on
    day 17 of a call re-affirmed on day 16 is following it; the same trade
    against a call never re-affirmed is not."""
    made = datetime.now(timezone.utc) - timedelta(days=30)
    made_day = local_date_of_utc(made)
    db_session.add(
        Transaction(ticker="ENEL.MI", type=TxType.BUY, date=made_day + timedelta(days=17),
                    quantity=2, price=80)
    )
    db_session.commit()
    txs = db_session.query(Transaction).order_by(Transaction.date).all()
    affirmed = AdviceCall(report_id=1, kind="moves", created_at=made, ticker="ENEL.MI",
                          action="buy", last_affirmed_at=made + timedelta(days=16))
    silent = AdviceCall(report_id=1, kind="moves", created_at=made, ticker="ENEL.MI",
                        action="buy")
    assert advice._followed(affirmed, txs) == "yes"
    assert advice._followed(silent, txs) == "no"
    # 14 days from the affirmation's own local day (a DST change between the
    # two stamps can move it by one against made_day + 16).
    assert advice._follow_end(affirmed) == local_date_of_utc(
        made + timedelta(days=16)
    ) + timedelta(days=advice.FOLLOW_WINDOW_DAYS)


def test_returns_run_from_the_close_before_the_call_day(monkeypatch):
    """E4: the base is the last close BEFORE the call's day — the close the
    model saw and the row shows — so the call-day move counts and the
    percentage agrees with price_at_call; the dates ride along."""
    created = datetime.now(timezone.utc) - timedelta(days=5)
    call_day = local_date_of_utc(created)
    idx = pd.to_datetime([call_day - timedelta(days=1), call_day, date.today()])
    frame = pd.DataFrame({"MCD": [100.0, 95.0, 110.0]}, index=idx)
    judged = advice._returns(frame, "MCD", created)
    assert judged.ret_now == pytest.approx(10.0)  # from 100, not from the call-day 95
    assert judged.basis_date == call_day - timedelta(days=1)
    assert judged.as_of == date.today()
    assert advice._price_on_or_before(frame, "MCD", advice._basis_day(created)) == 100.0
    # A brand-new name with no close before the call anchors on its first
    # close after it — pending until a second close lands.
    fresh = pd.DataFrame({"NEW": [95.0, 110.0]}, index=idx[1:])
    assert advice._returns(fresh, "NEW", created).ret_now == pytest.approx(15.79, abs=0.01)


def test_affirmations_count_days_not_reports(db_session, stub_chat, monkeypatch):
    """E6: three same-day reports restating a call leave it ×1; the next
    day's restatement makes it ×2."""
    enable_llm(db_session)
    db_session.add(WatchlistItem(ticker="CSCO"))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(10, {"CSCO": (1700.0, 1710.0)}))
    line = "## Bottom line\n- CSCO (CSCO Holding) — buy ~$100 staged."
    for _ in range(3):
        advice.extract_for_report(db_session, make_report(db_session, kind="moves", days_ago=1, content=line))
    call = db_session.query(AdviceCall).one()
    assert call.times_affirmed == 1
    advice.extract_for_report(db_session, make_report(db_session, kind="moves", content=line))
    db_session.refresh(call)
    assert call.times_affirmed == 2
    assert stub_chat["calls"] == []


def test_lapse_needs_three_trading_days_of_silence(db_session, monkeypatch):
    """E3: silent reports four hours apart no longer lapse a proposal; the
    silence must span LAPSE_SILENT_TRADING_DAYS weekdays after the last
    affirmation — then it lapses at the FIRST silent report, as before."""
    now = datetime.now(timezone.utc)
    # Anchor on a Monday at noon so the weekday arithmetic is unambiguous.
    monday = (now - timedelta(days=now.weekday() + 7)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )

    def ago(stamp: datetime) -> float:
        return (now - stamp).total_seconds() / 86400

    db_session.add(AdviceCall(report_id=1, kind="moves", created_at=monday - timedelta(days=10),
                              ticker="GONE", action="buy", last_affirmed_at=monday))
    db_session.commit()
    stub_closes(monkeypatch, closes_frame(30, {"GONE": (100.0, 130.0)}))
    # Two silent reports on Tuesday (one trading day of silence): still open.
    first = _extracted_report(db_session, "moves", ago(monday + timedelta(days=1, hours=2)))
    _extracted_report(db_session, "moves", ago(monday + timedelta(days=1, hours=6)))
    calls, _, _ = advice.scorecard(db_session)
    assert calls[0].status == "open"
    # A silent report on Thursday (three trading days after Monday): lapsed,
    # judged to the first silent report.
    _extracted_report(db_session, "moves", ago(monday + timedelta(days=3)))
    calls, _, _ = advice.scorecard(db_session)
    assert calls[0].status == "lapsed"
    assert calls[0].lapsed_on == first.created_at.date()


# ---------- WP2 (2026-09-06 review): registry, call diff, anchor alerts ----------


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "staged, half toward sup 1,318.40, funded by the MRK/HON exit proceeds; "
            "window to 2026-09-22",
            "MRK/HON exit proceeds",
        ),
        ("toward sup 187.40, from cash; window to 2026-09-14", "cash"),
        ("from the MRK exit proceeds", "MRK exit proceeds"),
        ("from exit proceeds", "exit proceeds"),
        ("from fresh cash beyond the tracked balance", "fresh cash"),
        ("from the next deposit", "next deposit"),
        ("on a rally toward res 91.60, ahead of earnings 2026-10-28", ""),
        ("from a sale of something", ""),  # lower-case words never become a symbol
        ("", ""),
    ],
)
def test_funding_reads_the_lines_own_wording(text, expected):
    assert advice.funding_of(text) == expected


def test_diff_calls_reports_every_kind_of_change():
    day = date(2026, 9, 5)
    prev, _ = advice.parse_bottom_line(
        "- MRK (Merck) — exit full position (~$340) at market; window to 2026-09-08.\n"
        "- NVDA (NVIDIA) — buy ~$100 toward sup 187.40, from cash; window to 2026-09-14.\n"
        "- CSCO (CSCO Holding) — buy ~$240 staged toward sup 1,318.40; window to 2026-09-14.\n"
        "- HLT (Hilton) — buy ~$50 from exit proceeds; window to 2026-09-14.\n"
        "- MCD (McDonalds) — trim to ~4% on a rally toward res 91.60; window to 2026-09-17.\n"
        "- UPS (United Parcel) — watch; no buy above 4.60.\n",
        day,
    )
    new, _ = advice.parse_bottom_line(
        "- MRK (Merck) — exit full position (~$340) at market; window to 2026-09-08.\n"
        "- NVDA (NVIDIA) — watch; the buy is off for now.\n"
        "- CSCO (CSCO Holding) — buy ~$240 staged toward sup 1,318.40; window to 2026-09-22.\n"
        "- MCD (McDonalds) — exit full position on a rally toward res 91.60; window to 2026-09-17.\n"
        "- UPS (United Parcel) — buy ~$40 toward sup 3.80; window to 2026-09-22.\n"
        "- TXN (Texas) — trim to 4%; window to 2026-09-22.\n",
        day + timedelta(days=1),
    )
    items, unchanged = advice.diff_calls(prev, new)
    assert unchanged == 1  # MRK restated as it was
    assert [(i.ticker, i.action, i.change, i.note) for i in items] == [
        ("NVDA", "buy", "stood_down", "buy → watch"),
        ("HLT", "buy", "dropped", "no longer listed"),
        ("UPS", "buy", "added", "was watch"),
        ("TXN", "trim", "added", "new"),
        ("CSCO", "buy", "changed", "window 14 Sep → 22 Sep"),
        ("MCD", "exit", "changed", "trim → exit, size to ~4% → full position"),
    ]
    assert advice.diff_summary(items, unchanged) == (
        "NVDA buy → watch · HLT buy dropped · UPS buy new (was watch) · TXN trim new · "
        "CSCO window 14 Sep → 22 Sep · MCD trim → exit, size to ~4% → full position · "
        "1 unchanged"
    )


def test_diff_calls_sees_the_other_side_and_level_moves():
    day = date(2026, 9, 5)
    prev, _ = advice.parse_bottom_line(
        "- NVDA (NVIDIA) — buy ~$100 toward sup 187.40; window to 2026-09-14.\n"
        "- CAT (Caterpillar) — trim to 5%; window to 2026-09-14.\n",
        day,
    )
    new, _ = advice.parse_bottom_line(
        "- NVDA (NVIDIA) — buy ~$100 toward sup 182.10; window to 2026-09-14.\n"
        "- CAT (Caterpillar) — buy ~$50 from cash; window to 2026-09-14.\n",
        day,
    )
    items, unchanged = advice.diff_calls(prev, new)
    assert unchanged == 0
    assert [(i.ticker, i.change, i.note) for i in items] == [
        ("CAT", "reversed", "trim → buy"),
        ("NVDA", "changed", "level 187.40 → 182.10"),
    ]


def test_diff_bottom_lines_needs_a_parseable_side(db_session):
    prose = make_report(
        db_session, days_ago=2,
        content="## Bottom line\nStay the course; nothing to do this week.",
    )
    shaped = make_report(
        db_session, days_ago=1,
        content="## Bottom line\n- NVDA (NVIDIA) — buy ~$100 toward sup 187.40; window to 2026-09-14.\n",
    )
    same = make_report(
        db_session,
        content="## Bottom line\n- NVDA (NVIDIA) — buy ~$100 toward sup 187.40; window to 2026-09-14.\n",
    )
    assert advice.diff_bottom_lines(prose, shaped) is None
    d = advice.diff_bottom_lines(shaped, same)
    assert d.prev_report_id == shaped.id and d.items == [] and d.unchanged == 1
    assert d.summary == "1 unchanged"


def _wp2_call(db, ticker, action, days_ago, affirmed_days_ago=None, **kw) -> AdviceCall:
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=days_ago)
    affirmed = now - timedelta(days=affirmed_days_ago if affirmed_days_ago is not None else days_ago)
    fields = dict(
        report_id=1, kind="moves", created_at=made, ticker=ticker, action=action,
        size_hint="", rationale="", last_affirmed_at=affirmed, times_affirmed=1,
        currency="USD",
    )
    fields.update(kw)
    call = AdviceCall(**fields)
    db.add(call)
    db.commit()
    return call


def test_judged_offline_matches_the_scorecard_states(db_session, monkeypatch):
    """One registry: the offline judgment the Calendar reads is exactly what
    the priced scorecard shows per row — status, followed, act-by, lapse."""
    stub_closes(monkeypatch, pd.DataFrame())
    hold(db_session, "AAPL")
    _wp2_call(db_session, "AAPL", "trim", days_ago=2, affirmed_days_ago=1, times_affirmed=2)
    _wp2_call(db_session, "NVDA", "buy", days_ago=5, rationale="from cash; window to 2026-09-14")
    _wp2_call(
        db_session, "MSFT", "buy", days_ago=9,
        superseded_at=datetime.now(timezone.utc) - timedelta(days=3),
    )
    db_session.add(
        Transaction(ticker="NVDA", type=TxType.BUY, date=date.today() - timedelta(days=3),
                    quantity=1, price=100)
    )
    db_session.commit()

    judged = {c.ticker: j for c, j in advice.judged_offline(db_session)}
    rows = {r.ticker: r for r in advice.scorecard(db_session)[0]}
    assert set(judged) == set(rows) == {"AAPL", "NVDA", "MSFT"}
    for ticker, row in rows.items():
        j = judged[ticker]
        assert (j.status, j.followed, j.act_by, j.lapsed_on) == (
            row.status, row.followed, row.act_by, row.lapsed_on
        )
    assert judged["AAPL"].status == "open"
    assert judged["AAPL"].act_by == local_date_of_utc(
        datetime.now(timezone.utc) - timedelta(days=1)
    ) + timedelta(days=14)
    assert judged["NVDA"].status == "followed"
    assert judged["MSFT"].status == "superseded"
    assert rows["NVDA"].funding == "cash"
    assert rows["AAPL"].funding == ""


def test_today_lists_open_calls_most_urgent_first_with_quotes(db_session, monkeypatch):
    from app.routers.advisor import get_today

    stub_closes(monkeypatch, pd.DataFrame())
    monkeypatch.setattr(
        market_data,
        "get_quotes",
        lambda tickers: {
            "AAPL": {"price": 110.0, "prev_close": 100.0, "close": 110.0, "session": "regular"},
            "NVDA": {"price": None, "prev_close": None},
        },
    )
    hold(db_session, "AAPL")
    _wp2_call(db_session, "AAPL", "trim", days_ago=2, affirmed_days_ago=1, level=121.0)
    _wp2_call(db_session, "NVDA", "buy", days_ago=10)  # act-by in 4 days: first
    _wp2_call(
        db_session, "MSFT", "buy", days_ago=9,
        superseded_at=datetime.now(timezone.utc) - timedelta(days=3),
    )

    out = get_today(db_session)
    assert [c.ticker for c in out.calls] == ["NVDA", "AAPL"]
    assert all(c.status == "open" for c in out.calls)
    assert out.calls_total == 3 and out.remaining_unextracted == 0
    assert out.quotes["AAPL"].price == 110.0
    assert out.quotes["AAPL"].day_change_pct == pytest.approx(10.0)
    assert out.quotes["AAPL"].to_level_pct == pytest.approx(10.0)  # 121 sits 10% above 110
    assert out.quotes["NVDA"].price is None and out.quotes["NVDA"].to_level_pct is None


def test_today_is_empty_without_a_record(db_session, monkeypatch):
    from app.routers.advisor import get_today

    out = get_today(db_session)
    assert out.calls == [] and out.quotes == {} and out.calls_total == 0


def test_sync_level_alerts_lifecycle(db_session, monkeypatch):
    """Every open, level-anchored call inside its follow window carries one
    armed alert on its anchor (buy = price below, trim/exit = price above,
    pence normalized); a fold adopting a new level retunes and re-arms it;
    a closed call loses its still-armed alert while a fired one stays; a
    deleted call takes its alert along."""
    stub_closes(monkeypatch, pd.DataFrame())
    now = datetime.now(timezone.utc)
    hold(db_session, "AAPL")
    buy = _wp2_call(db_session, "NVDA", "buy", days_ago=1, level=200.0, size_hint="~$100")
    trim = _wp2_call(db_session, "AAPL", "trim", days_ago=1, level=121.0)
    london = _wp2_call(db_session, "VOD.L", "buy", days_ago=1, level=8250.0)  # pence
    # Yahoo reported pence for it earlier in the process: a London unit is
    # never guessed, so the anchor converts only once the unit is known.
    fx.ticker_currency("VOD.L", {"currency": "GBp"})
    _wp2_call(db_session, "MSFT", "buy", days_ago=20, level=50.0)  # act-by passed: no alert
    _wp2_call(db_session, "AMD", "buy", days_ago=1)  # no anchor: no alert

    assert advice.sync_level_alerts(db_session) == {"created": 3, "retuned": 0, "removed": 0}
    alerts = {a.ticker: a for a in db_session.query(Alert)}
    assert set(alerts) == {"NVDA", "AAPL", "VOD.L"}
    act_by = local_date_of_utc(now - timedelta(days=1)) + timedelta(days=14)
    syk = alerts["NVDA"]
    assert (syk.rule, syk.threshold, syk.advice_call_id) == (AlertRule.PRICE_BELOW, 200.0, buy.id)
    assert syk.notes == f"⚓ advisor buy call ~$100 · act by {act_by.isoformat()}"
    assert syk.watchlist_item_id is None and syk.triggered_at is None
    assert alerts["AAPL"].rule == AlertRule.PRICE_ABOVE
    assert alerts["VOD.L"].threshold == pytest.approx(82.5)
    assert alerts["VOD.L"].advice_call_id == london.id

    # A second pass changes nothing.
    assert advice.sync_level_alerts(db_session) == {"created": 0, "retuned": 0, "removed": 0}

    # A fold adopting a new level retunes the SAME row and re-arms it.
    syk.triggered_at = now
    syk.triggered_price = 199.0
    buy.level = 195.0
    db_session.commit()
    assert advice.sync_level_alerts(db_session) == {"created": 0, "retuned": 1, "removed": 0}
    db_session.refresh(syk)
    assert syk.threshold == 195.0 and syk.triggered_at is None
    assert db_session.query(Alert).count() == 3

    # Closed calls: the armed alert goes, the fired one stays as a record.
    alerts["AAPL"].triggered_at = now
    buy.superseded_at = now
    trim.superseded_at = now
    db_session.commit()
    assert advice.sync_level_alerts(db_session) == {"created": 0, "retuned": 0, "removed": 1}
    assert {a.ticker for a in db_session.query(Alert)} == {"AAPL", "VOD.L"}

    # Deleting a call takes its alert with it.
    assert advice.delete_call(db_session, trim.id)
    assert {a.ticker for a in db_session.query(Alert)} == {"VOD.L"}


def test_deleting_a_report_takes_its_calls_alerts(db_session, stub_chat, monkeypatch):
    from app.services import advisor as advisor_service

    stub_closes(monkeypatch, pd.DataFrame())
    enable_llm(db_session)
    report = make_report(db_session)
    call = _wp2_call(db_session, "NVDA", "buy", days_ago=0, level=200.0, report_id=report.id)
    assert advice.sync_level_alerts(db_session)["created"] == 1
    assert db_session.query(Alert).filter_by(advice_call_id=call.id).count() == 1

    assert advisor_service.delete_report(db_session, report.id)
    assert db_session.query(AdviceCall).count() == 0
    assert db_session.query(Alert).count() == 0


def test_size_rewording_is_not_a_change():
    day = date(2026, 9, 5)
    prev, _ = advice.parse_bottom_line("- MCD (McDonalds) — trim to ~3% into strength; window to 2026-09-15.", day)
    new, _ = advice.parse_bottom_line("- MCD (McDonalds) — trim to 3% into strength; window to 2026-09-15.", day)
    items, unchanged = advice.diff_calls(prev, new)
    assert items == [] and unchanged == 1


def test_at_market_line_clears_a_standing_anchor(db_session, stub_chat, monkeypatch):
    """"exit … at market" states in words that the call anchors to no level:
    the fold drops the standing anchor instead of keeping it (HON showed
    "⚓ 14.75 · not offered yet" beside a report that had moved the order to
    at-market), so no alert is armed on a level nobody waits for."""
    stub_closes(monkeypatch, pd.DataFrame())
    enable_llm(db_session)
    hold(db_session, "HON")
    call = _wp2_call(db_session, "HON", "exit", days_ago=3, level=14.75, size_hint="full position")
    parsed, _ = advice.parse_bottom_line(
        "- HON (Honeywell) — exit full position (~$415) at market; last session 2026-09-09.",
        date.today(),
    )
    assert parsed[0]["at_market"] is True and parsed[0]["level"] is None
    report = make_report(
        db_session,
        content="## Bottom line\n- HON (Honeywell) — exit full position (~$415) at market; "
        "last session 2026-09-09.\n",
    )
    assert advice.extract_for_report(db_session, report) == 0  # a fold, no new row
    db_session.refresh(call)
    assert call.level is None and call.times_affirmed == 2  # folded (a new day), anchor gone
    # A limit line keeps anchoring as before.
    lim, _ = advice.parse_bottom_line("- HON (Honeywell) — exit half at 14.75; window to 2026-09-09.", date.today())
    assert lim[0]["at_market"] is False and lim[0]["level"] == 14.75


# ---------- accountability: outcome, notes, the acting / not-acting pair, the Monday recap (WP3) ----------


def test_accountability_outcomes_notes_and_the_not_acting_pair(db_session, monkeypatch):
    """Every row says whose account it sits on (outcome) and carries one
    dated sentence with its price basis (note); the overall block dates the
    acting / not-acting pair and counts an exit left unexecuted INSIDE its
    window as a cost — the review's MRK row read as a green tick (U4)."""
    from app.models import OpenOrder
    from app.services.clock import local_date_of_utc

    today = date.today()
    now = datetime.now(timezone.utc)
    hold(db_session, "MRK")
    hold(db_session, "ORDR")
    _wp2_call(db_session, "MRK", "exit", days_ago=8, price_at_call=100.0)  # unexecuted, falling
    _wp2_call(db_session, "CSCO", "buy", days_ago=6, price_at_call=100.0)  # not entered, rising
    _wp2_call(db_session, "GE", "buy", days_ago=12, price_at_call=100.0)  # followed
    _wp2_call(
        db_session, "NVDA", "buy", days_ago=9, price_at_call=100.0,
        superseded_at=now - timedelta(days=3),
    )  # withdrawn by a hold
    _wp2_call(db_session, "ORDR", "trim", days_ago=4, price_at_call=100.0)  # order resting
    db_session.add_all(
        [
            Transaction(ticker="GE", type=TxType.BUY, date=today - timedelta(days=10),
                        quantity=1, price=100),
            OpenOrder(ticker="ORDR", side="SELL", order_type="limit", quantity=1,
                      limit_price=120.0, currency="USD",
                      placed_at=today - timedelta(days=2), status="open"),
        ]
    )
    db_session.commit()
    stub_closes(
        monkeypatch,
        closes_frame(30, {"MRK": (100.0, 90.0), "CSCO": (100.0, 110.0), "GE": (100.0, 105.0),
                          "NVDA": (100.0, 104.0), "ORDR": (100.0, 103.0)}),
    )

    rows, _, o = advice.scorecard(db_session)
    by = {r.ticker: r for r in rows}

    mrk = by["MRK"]
    assert (mrk.status, mrk.outcome, mrk.acted_on) == ("open", "unacted", None)
    assert mrk.aligned_pct > 0  # the fall the exit would have avoided — following would have helped
    assert mrk.note.startswith("Unexecuted · cost so far -")
    assert "(from 100.00, close " in mrk.note and ", to " in mrk.note  # the price basis, dated

    heia = by["CSCO"]
    assert heia.outcome == "unacted"
    assert heia.note.startswith("Not entered · missed +")

    pg = by["GE"]
    assert (pg.outcome, pg.acted_on) == ("acted", today - timedelta(days=10))
    assert pg.note.startswith(f"Followed {pg.acted_on.day} {pg.acted_on:%b} · worth +")

    syk = by["NVDA"]
    assert syk.outcome == "withdrawn"
    assert syk.note.startswith("Stood down ") and "by a hold · +" in syk.note
    assert "while it stood (from 100.00, close " in syk.note

    ordr = by["ORDR"]
    assert (ordr.outcome, ordr.acted_on) == ("order", today - timedelta(days=2))
    assert ordr.note.startswith(f"Order resting since {ordr.acted_on.day} {ordr.acted_on:%b} · ")

    # The pair: acting = the followed bucket, dated; not acting = every
    # unacted call whose setup triggered, open or closed — here MRK + CSCO.
    assert o.followed_calls == 1 and o.acting_since == local_date_of_utc(pg.created_at)
    assert o.not_acting_calls == 2 and o.not_acting_open_calls == 2
    assert o.not_acting_avg_aligned_pct == pytest.approx((mrk.aligned_pct + heia.aligned_pct) / 2)
    assert o.not_acting_since == local_date_of_utc(mrk.created_at)
    assert o.record_since == local_date_of_utc(pg.created_at)
    assert o.ignored_calls == 0  # the window-closed bucket is untouched by the pair


def test_untriggered_anchor_is_out_of_the_not_acting_pair(db_session, monkeypatch):
    """A level-anchored call whose anchor never printed is 'untriggered': the
    setup didn't fire, so its drift is no cost of inaction — and the note says
    how close the market came (M5's 'entry missed by 0.2%')."""
    _seed_level_call(db_session, "AAPL", "buy", 90.0, days_ago_made=3, low=95.0, high=105.0)
    stub_closes(monkeypatch, closes_frame(20, {"AAPL": (100.0, 110.0)}))
    rows, _, o = advice.scorecard(db_session)
    row = rows[0]
    assert (row.status, row.outcome) == ("open", "untriggered")
    assert row.level_gap_pct == pytest.approx((95.0 - 90.0) / 90.0 * 100)
    assert row.note.startswith("Anchor 90.00 not offered yet (missed by 5.6%) · +")
    assert o.not_acting_calls == 0 and o.not_acting_avg_aligned_pct is None

    # Window closed unacted: the wording says so; the bucket stays never-offered.
    db_session.query(AdviceCall).delete()
    db_session.query(PriceBar).delete()
    db_session.commit()
    _seed_level_call(db_session, "AAPL", "buy", 90.0, days_ago_made=20, low=95.0, high=105.0)
    rows, _, o = advice.scorecard(db_session)
    assert rows[0].outcome == "untriggered" and rows[0].never_offered is True
    assert rows[0].note.startswith(
        "Anchor 90.00 never offered while the window ran (missed by 5.6%) · "
    )
    assert o.not_acting_calls == 0 and o.never_offered_calls == 1


def test_recap_week_is_the_most_recent_complete_week():
    """On a Sunday the week just ending (markets closed — complete), on the
    Monday after the same week, and still that week until the next Monday."""
    assert advice.recap_week(date(2026, 9, 6)) == (date(2026, 8, 31), date(2026, 9, 6))  # Sun
    assert advice.recap_week(date(2026, 9, 7)) == (date(2026, 8, 31), date(2026, 9, 6))  # Mon
    assert advice.recap_week(date(2026, 9, 9)) == (date(2026, 8, 31), date(2026, 9, 6))  # Wed
    assert advice.recap_week(date(2026, 9, 12)) == (date(2026, 8, 31), date(2026, 9, 6))  # Sat
    assert advice.recap_week(date(2026, 9, 13)) == (date(2026, 9, 7), date(2026, 9, 13))  # next Sun
    assert advice.week_of(date(2026, 9, 9)) == (date(2026, 9, 7), date(2026, 9, 13))


def test_weekly_recap_collects_the_weeks_events(db_session, monkeypatch):
    """The Monday recap: every dated event inside the week — opened, followed,
    stood down, follow window closed unacted — each with the row's note, and
    a one-paragraph summary carrying the acting / not-acting pair."""
    today = date.today()
    now = datetime.now(timezone.utc)
    monday = today - timedelta(days=today.weekday() + 7)  # last week's Monday: complete
    week_start, week_end = advice.week_of(monday)
    tuesday, wednesday, thursday, friday = (monday + timedelta(days=i) for i in (1, 2, 3, 4))

    def ago(day: date) -> int:
        return (today - day).days

    hold(db_session, "STOD")
    _wp2_call(db_session, "NEWC", "buy", days_ago=ago(tuesday), price_at_call=100.0)
    _wp2_call(db_session, "FOLL", "buy", days_ago=ago(monday - timedelta(days=3)), price_at_call=100.0)
    _wp2_call(
        db_session, "STOD", "trim", days_ago=ago(monday - timedelta(days=5)), price_at_call=100.0,
        superseded_at=datetime.combine(thursday, datetime.min.time(), tzinfo=timezone.utc)
        + timedelta(hours=12),
    )
    _wp2_call(db_session, "LATE", "buy", days_ago=ago(friday - timedelta(days=14)), price_at_call=100.0)
    _wp2_call(db_session, "OLDF", "buy", days_ago=60, price_at_call=100.0)  # nothing this week
    db_session.add_all(
        [
            Transaction(ticker="FOLL", type=TxType.BUY, date=wednesday, quantity=1, price=100),
            Transaction(ticker="OLDF", type=TxType.BUY, date=today - timedelta(days=58),
                        quantity=1, price=100),
        ]
    )
    db_session.commit()
    stub_closes(
        monkeypatch,
        closes_frame(80, {t: (100.0, 108.0) for t in ("NEWC", "FOLL", "STOD", "LATE", "OLDF")}),
    )

    rc = advice.weekly_recap(db_session, week=wednesday)
    assert (rc.week_start, rc.week_end) == (week_start, week_end)
    assert {(i.ticker, i.event, i.day) for i in rc.items} == {
        ("NEWC", "opened", tuesday),
        ("FOLL", "followed", wednesday),
        ("STOD", "stood_down", thursday),
        ("LATE", "window_closed", friday),
    }
    assert rc.counts == {"opened": 1, "followed": 1, "stood_down": 1, "window_closed": 1}
    assert all(i.note for i in rc.items)
    assert rc.items[0].ticker == "LATE"  # newest first
    span = f"{week_start.day} {week_start:%b} – {week_end.day} {week_end:%b}"
    assert rc.summary.startswith(f"Last week ({span}): 1 opened, 1 followed, 1 stood down, 1 window closed unacted.")
    assert rc.open_calls == 2 and rc.unacted_open_calls == 2  # NEWC + LATE still open, unexecuted
    assert "acting on the advice has been worth +" in rc.summary.lower()
    assert "not acting has cost" in rc.summary  # both unacted buys rose — missed
    assert rc.acting_calls == 2 and rc.not_acting_calls == 2
    assert rc.calls_total == 5 and rc.as_of is not None

    # The default week is the most recent complete one — and needs no events.
    default = advice.weekly_recap(db_session)
    assert (default.week_start, default.week_end) == advice.recap_week(today)


def test_followed_honors_the_fill_link_whatever_its_date():
    """A fill the investor linked to the call (the Filled button)
    counts even when dated before the call's day — for example bought on
    the 4th, the report that pitched the same buy written on the 5th, Filled
    clicked on the 5th with the real trade date. An unlinked trade before
    the call still does not follow it, and the acted-on day is the trade's."""
    when = datetime(2026, 3, 5, 7, 20)
    call = AdviceCall(id=15, report_id=1, kind="moves", created_at=when, ticker="BMW.F", action="buy")
    unlinked = Transaction(ticker="BMW.F", type=TxType.BUY, date=date(2026, 3, 4), quantity=2, price=90.0)
    linked = Transaction(
        ticker="BMW.F", type=TxType.BUY, date=date(2026, 3, 4), quantity=2, price=90.0, advice_call_id=15
    )
    assert advice._followed(call, [unlinked]) == "no"
    assert advice._followed(call, [linked]) == "yes"
    assert advice._acted_on(call, [linked], [], "yes") == date(2026, 3, 4)
    # A link to some other call is not this call's.
    other = Transaction(
        ticker="BMW.F", type=TxType.BUY, date=date(2026, 3, 4), quantity=2, price=90.0, advice_call_id=16
    )
    assert advice._followed(call, [other]) == "no"
