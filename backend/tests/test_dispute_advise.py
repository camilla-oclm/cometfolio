"""Dispute and advise — the investor talks back (2026-09-06 Advisor review
WP5b, agreed 2026-09-07).

A DISPUTE flags an open call (never a status): the digest marks it INVESTOR
DISPUTES, the next Moves report answers under '## Investor disputes', the
extractor stores that paragraph on the call, and what the report DID with
the call is read from the record. ADVISE = dated investor notes that ride
an INVESTOR NOTES digest section, acknowledged by the first report whose
digest carried them, once per lens, standing ones every time.
"""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.models import AdviceCall, AdvisorReport, InvestorNote, Transaction, TxType
from app.routers.advisor import (
    create_note as create_note_route,
    delete_note as delete_note_route,
    dispute_call as dispute_route,
    list_notes as list_notes_route,
    update_note as update_note_route,
    withdraw_dispute as withdraw_route,
)
from app.schemas import DisputeRequest, InvestorNoteCreate, InvestorNoteUpdate
from app.services import advice, advisor, investor_notes, market_data
from tests.test_advice import enable_llm, stub_chat  # noqa: F401  (fixture)
from tests.test_advisor import NO_CALLS, seed_portfolio, seed_prev_report
from tests.test_decide_act import _call, closes_frame, hold, row_of, stub_closes


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


def _moves(db, content: str, days_ago: int = 0, kind: str = "moves") -> AdvisorReport:
    report = AdvisorReport(
        kind=kind,
        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        model="m", digest="d", content=content,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


STANDING = "## Take\nProse.\n\n## Bottom line\n- AMGN (Amgen) — trim to 6% — stretched\n"


def _answer(bottom: str, paragraph: str = "AMGN (Amgen) — kept: the lot argument does not change the weight.") -> str:
    return f"## Take\nProse.\n\n## Investor disputes\n{paragraph}\n\n## Bottom line\n{bottom}\n"


# ---------- the parser ----------


def test_parse_dispute_answers_reads_every_paragraph_shape():
    content = """## Analysis
prose that mentions MRK and CSCO in passing

## Investor disputes
MRK (Merck) — the investor says the 10-Q is the tell. We keep the exit: the cash burn
is the tell, and it is accelerating.

- **CSCO**: re-sized to ~$50 — the dispute has a point on the window.
Adidas (ADS.DE): rebutted, the evidence is below.
The desk notes that nothing else was disputed.

## Bottom line
- MRK (Merck) — exit full position
"""
    answers = advice.parse_dispute_answers(content)
    assert set(answers) == {"MRK", "CSCO", "ADS.DE"}
    assert answers["MRK"].startswith("MRK (Merck) — the investor says")
    assert answers["MRK"].endswith("it is accelerating.")  # two lines, one paragraph
    assert answers["CSCO"] == "- **CSCO**: re-sized to ~$50 — the dispute has a point on the window."
    assert answers["ADS.DE"].startswith("Adidas (ADS.DE): rebutted")
    assert "The desk notes" in answers["ADS.DE"]  # prose lines ride with the paragraph above
    # No section, no answers; the section ends at the next heading.
    assert advice.parse_dispute_answers("## Bottom line\n- MRK (Merck) — exit") == {}
    assert "MRK" in advice.dispute_section(content) and "Bottom line" not in advice.dispute_section(content)
    # The first paragraph per ticker wins; a prose-only section answers nothing.
    two = "## Investor disputes\nMRK — first.\n\nMRK — second.\n"
    assert advice.parse_dispute_answers(two) == {"MRK": "MRK — first."}
    assert advice.parse_dispute_answers("## Investor disputes\nNothing was disputed.\n") == {}


# ---------- the dispute lifecycle ----------


def test_dispute_flags_the_open_call_without_changing_its_status(db_session, monkeypatch):
    hold(db_session, "MRK")
    call = _call(db_session, "MRK", "exit", days_ago=5, price_at_call=30.0)
    stub_closes(monkeypatch, closes_frame(10, {"MRK": (30.0, 28.0)}))

    advice.dispute_call(db_session, call.id, "  the 10-Q is the   tell ")

    db_session.refresh(call)
    assert call.disputed_at is not None and call.dispute == "the 10-Q is the tell"
    row, overall = row_of(db_session, call.id)
    assert row.status == "open" and row.outcome == "unacted"  # a flag, never a status
    assert row.dispute == "the 10-Q is the tell"
    assert row.dispute_answer == "" and row.dispute_answered_at is None and row.dispute_outcome is None
    assert overall.open_calls == 1
    assert (overall.disputes_raised, overall.disputes_answered, overall.disputes_changed) == (1, 0, 0)


def test_dispute_is_refused_unless_the_call_is_open(db_session, monkeypatch):
    hold(db_session, "MRK")
    hold(db_session, "MSFT")
    stub_closes(monkeypatch, closes_frame(10, {"MRK": (30.0, 28.0), "MSFT": (300.0, 310.0)}))
    declined = _call(db_session, "MRK", "exit", days_ago=5)
    advice.decline_call(db_session, declined.id, "not now")
    with pytest.raises(ValueError, match="reads declined"):
        advice.dispute_call(db_session, declined.id, "why")
    with pytest.raises(HTTPException) as exc:
        dispute_route(declined.id, DisputeRequest(text="why"), db_session)
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        dispute_route(999, DisputeRequest(text="why"), db_session)
    assert exc.value.status_code == 404

    followed = _call(db_session, "MSFT", "exit", days_ago=3)
    db_session.add(Transaction(ticker="MSFT", type=TxType.SELL, date=date.today(), quantity=10, price=310))
    db_session.commit()
    with pytest.raises(ValueError, match="reads followed"):
        advice.dispute_call(db_session, followed.id, "why")

    # An open call goes through the route and comes back scored.
    opened = _call(db_session, "MRK", "trim", days_ago=2, size_hint="to 3%")
    row = dispute_route(opened.id, DisputeRequest(text="  too   soon "), db_session)
    assert row.id == opened.id and row.status == "open" and row.dispute == "too soon"


def test_dispute_request_needs_words():
    with pytest.raises(ValueError):
        DisputeRequest(text="   ")


def test_withdraw_clears_an_unanswered_dispute_and_keeps_an_answered_one(db_session, monkeypatch):
    hold(db_session, "MRK")
    stub_closes(monkeypatch, closes_frame(10, {"MRK": (30.0, 28.0)}))
    call = _call(db_session, "MRK", "exit", days_ago=5)
    advice.dispute_call(db_session, call.id, "why")
    row = withdraw_route(call.id, db_session)
    assert row.disputed_at is None and row.dispute == ""
    _, overall = row_of(db_session, call.id)
    assert overall.disputes_raised == 0

    advice.dispute_call(db_session, call.id, "why again")
    call.dispute_answer = "MRK — kept."
    call.dispute_answered_report_id = 5
    call.dispute_answered_at = datetime.now(timezone.utc)
    db_session.commit()
    advice.withdraw_dispute(db_session, call.id)
    db_session.refresh(call)
    assert call.disputed_at is None
    assert call.dispute == "why again" and call.dispute_answer == "MRK — kept."  # the record stays
    with pytest.raises(HTTPException) as exc:
        withdraw_route(999, db_session)
    assert exc.value.status_code == 404


def test_redispute_reopens_the_question_and_a_decline_keeps_the_words(db_session, monkeypatch):
    hold(db_session, "MRK")
    stub_closes(monkeypatch, closes_frame(10, {"MRK": (30.0, 28.0)}))
    call = _call(db_session, "MRK", "exit", days_ago=5)
    advice.dispute_call(db_session, call.id, "first")
    call.dispute_answer = "MRK — kept."
    call.dispute_answered_report_id = 5
    call.dispute_answered_at = datetime.now(timezone.utc)
    db_session.commit()

    advice.dispute_call(db_session, call.id, "second")
    db_session.refresh(call)
    assert call.dispute == "second"
    assert call.dispute_answer == "" and call.dispute_answered_report_id is None and call.dispute_answered_at is None

    advice.decline_call(db_session, call.id, "not now")
    db_session.refresh(call)
    assert call.declined_at is not None and call.dispute == "second" and call.disputed_at is not None
    row, _ = row_of(db_session, call.id)
    assert row.status == "declined" and row.dispute == "second"


# ---------- the answer, stored at extraction and judged on read ----------


def _disputed_standing_call(db, monkeypatch) -> tuple[AdviceCall, AdvisorReport]:
    hold(db, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 302.0)}))
    r1 = _moves(db, STANDING, days_ago=10)
    assert advice.extract_for_report(db, r1) == 1  # parsed, no model
    call = db.query(AdviceCall).one()
    advice.dispute_call(db, call.id, "the lot is still short-term")
    return call, r1


@pytest.mark.parametrize(
    "bottom, outcome, changed",
    [
        ("- AMGN (Amgen) — trim to 6% — still stretched", "kept", 0),
        ("- AMGN (Amgen) — trim to 4% — the dispute has a point on size", "changed", 1),
        ("- AMGN (Amgen) — hold — the investor is right on timing", "stood_down", 1),
        ("- AMGN (Amgen) — buy ~$100 — reversing on the evidence", "withdrawn", 1),
        ("- MSFT (Microsoft) — trim to 3% — elsewhere", "withdrawn", 1),  # left out = withdrawn
    ],
)
def test_the_answer_is_stored_once_and_its_outcome_read_from_the_record(
    db_session, monkeypatch, bottom, outcome, changed
):
    call, r1 = _disputed_standing_call(db_session, monkeypatch)
    hold(db_session, "MSFT")
    r2 = _moves(db_session, _answer(bottom))
    advice.extract_for_report(db_session, r2)

    db_session.refresh(call)
    assert call.dispute_answer == "AMGN (Amgen) — kept: the lot argument does not change the weight."
    assert call.dispute_answered_report_id == r2.id
    assert call.dispute_answered_at == r2.created_at
    assert call.disputed_at is not None and call.dispute == "the lot is still short-term"
    row, overall = row_of(db_session, call.id)
    assert row.dispute_outcome == outcome
    assert (overall.disputes_raised, overall.disputes_answered, overall.disputes_changed) == (1, 1, changed)

    # A later report carrying the same section does not answer it again.
    r3 = _moves(db_session, _answer(bottom, "AMGN — answered twice by mistake."))
    advice.extract_for_report(db_session, r3)
    db_session.refresh(call)
    assert call.dispute_answered_report_id == r2.id
    assert call.dispute_answer.startswith("AMGN (Amgen) — kept")


def test_only_a_later_moves_report_answers(db_session, monkeypatch):
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 302.0)}))
    r1 = _moves(db_session, STANDING, days_ago=10)
    advice.extract_for_report(db_session, r1)
    call = db_session.query(AdviceCall).one()

    # A report generated BEFORE the dispute cannot have answered it.
    earlier = _moves(db_session, _answer("- AMGN (Amgen) — trim to 6% — restated"))
    advice.dispute_call(db_session, call.id, "why")
    advice.extract_for_report(db_session, earlier)
    db_session.refresh(call)
    assert call.dispute_answered_at is None

    # The review desk may weigh in, but its paragraph is never the stored answer.
    review = _moves(db_session, _answer("agree with the investor: AMGN", "AMGN — the risk desk agrees."), kind="review")
    advice.extract_for_report(db_session, review)
    db_session.refresh(call)
    assert call.dispute_answered_at is None

    later = _moves(db_session, _answer("- AMGN (Amgen) — trim to 6% — restated"))
    advice.extract_for_report(db_session, later)
    db_session.refresh(call)
    assert call.dispute_answered_report_id == later.id


def test_deleting_the_answering_report_reopens_the_question(db_session, monkeypatch):
    call, _ = _disputed_standing_call(db_session, monkeypatch)
    r2 = _moves(db_session, _answer("- AMGN (Amgen) — trim to 6% — still stretched"))
    advice.extract_for_report(db_session, r2)
    db_session.refresh(call)
    assert call.dispute_answered_report_id == r2.id

    assert advisor.delete_report(db_session, r2.id)
    db_session.refresh(call)
    assert call.dispute_answer == "" and call.dispute_answered_report_id is None and call.dispute_answered_at is None
    assert call.disputed_at is not None and call.dispute == "the lot is still short-term"


# ---------- the digest and the rules ----------


def test_digest_marks_the_dispute_until_answered(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    call = _call(db_session, "MSFT", "trim", days_ago=5, name="Microsoft", size_hint="to 2%")
    advice.dispute_call(db_session, call.id, "the print is the tell")
    raised = advice.local_date_of_utc(call.disputed_at).isoformat()

    digest = advisor.build_digest(db_session, "moves")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]
    line = next(l for l in block.splitlines() if l.startswith("- MSFT (Microsoft) — TRIM to 2%"))
    assert line.endswith(f', INVESTOR DISPUTES ({raised}): "the print is the tell"')

    call.dispute_answer = "MSFT — kept."
    call.dispute_answered_report_id = 77
    call.dispute_answered_at = datetime.now(timezone.utc)
    db_session.commit()
    digest = advisor.build_digest(db_session, "review")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]
    assert f", investor disputed {raised} — answered by moves #77" in block
    assert "INVESTOR DISPUTES (" not in block

    # The rules every lens reads carry both contracts.
    assert "'## Investor disputes' heading" in advisor._SHARED_RULES
    assert "never answer it twice" in advisor._REVIEW_RULES
    assert "INVESTOR NOTES, acknowledge each" in advisor._SHARED_RULES


def test_dispute_and_notes_wake_the_lenses(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    now = datetime.now(timezone.utc)
    prev_moves = seed_prev_report(db_session, "moves", now)
    prev_review = seed_prev_report(db_session, "review", now)
    assert advisor.material_change(db_session, "moves") is None
    assert advisor.material_change(db_session, "review") is None

    call = _call(db_session, "MSFT", "trim", days_ago=5)
    advice.dispute_call(db_session, call.id, "why")
    assert advisor.material_change(db_session, "moves") == "investor dispute on MSFT awaiting an answer"
    assert advisor.material_change(db_session, "review") is None  # the sizing desk owns the answer

    call.dispute_answered_at = datetime.now(timezone.utc)
    call.dispute_answered_report_id = prev_moves.id
    db_session.commit()
    assert advisor.material_change(db_session, "moves") is None

    note = investor_notes.create_note(db_session, "MSFT", "hold through the print", False)
    assert advisor.material_change(db_session, "review") == "1 investor note awaiting acknowledgement"
    assert advisor.material_change(db_session, "moves") == "1 investor note awaiting acknowledgement"
    investor_notes.acknowledge(db_session, [note], prev_review)
    assert advisor.material_change(db_session, "review") is None
    assert advisor.material_change(db_session, "moves") == "1 investor note awaiting acknowledgement"
    investor_notes.update_note(db_session, note.id, archived=True)
    assert advisor.material_change(db_session, "moves") is None
    # The journal stays cadence-only.
    seed_prev_report(db_session, "journal", now)
    investor_notes.create_note(db_session, None, "no new names", False)
    assert advisor.material_change(db_session, "journal") is None


# ---------- advise the adviser ----------


def test_notes_ride_the_digest_once_per_lens_and_standing_ones_every_time(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    n1 = investor_notes.create_note(db_session, "msft", "  hold through the print,  the 10-Q is the tell ", False)
    n2 = investor_notes.create_note(db_session, None, "no new names before the Fed", True)
    assert n1.ticker == "MSFT" and n1.text == "hold through the print, the 10-Q is the tell"
    day = advice.local_date_of_utc(n1.created_at).isoformat()

    digest = advisor.build_digest(db_session, "review")
    head = "INVESTOR NOTES (dated input from the client — acknowledge each)"
    assert digest.index(head) < digest.index("PREVIOUS REVIEW REPORT")
    section = digest.split(head)[1].split("PREVIOUS REVIEW REPORT")[0]
    assert f'- {day} MSFT: "hold through the print, the 10-Q is the tell"\n' in section
    assert f'- {day} (portfolio): "no new names before the Fed" (standing)\n' in section

    rep = seed_prev_report(db_session, "review", datetime.now(timezone.utc))
    assert investor_notes.acknowledge(db_session, [n1, n2], rep) == 2
    db_session.refresh(n1)
    assert n1.acknowledged_report_id == rep.id and n1.acknowledged_at == rep.created_at
    assert n1.acknowledged_by == f"review:{rep.id}"
    assert [n.id for n in investor_notes.carried(db_session, "review")] == [n2.id]  # standing rides again
    assert [n.id for n in investor_notes.carried(db_session, "moves")] == [n1.id, n2.id]

    rep2 = seed_prev_report(db_session, "moves", datetime.now(timezone.utc))
    assert investor_notes.acknowledge(db_session, [n1], rep2) == 1
    db_session.refresh(n1)
    assert n1.acknowledged_report_id == rep.id  # the first stamp stands
    assert n1.acknowledged_by == f"review:{rep.id},moves:{rep2.id}"
    assert investor_notes.acknowledge(db_session, [n1], rep2) == 0  # once per lens

    investor_notes.update_note(db_session, n2.id, archived=True)
    assert investor_notes.carried(db_session, "review") == []
    assert "INVESTOR NOTES" not in advisor.build_digest(db_session, "review")


def test_note_rows_read_what_the_record_did(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    out = create_note_route(InvestorNoteCreate(ticker="msft", text="  trim   it  "), db_session)
    assert out.ticker == "MSFT" and out.text == "trim it" and out.standing is False
    assert out.call_outcome is None and out.acknowledged_kinds == [] and out.acknowledged_kind is None

    rep = seed_prev_report(db_session, "moves", datetime.now(timezone.utc))
    investor_notes.acknowledge(db_session, [db_session.get(InvestorNote, out.id)], rep)
    row = list_notes_route(db_session).notes[0]
    assert row.acknowledged_kind == "moves" and row.acknowledged_kinds == ["moves"]
    assert row.call_outcome == "none"

    affirmed = _call(db_session, "MSFT", "trim", days_ago=9, report_id=999)
    affirmed.last_affirmed_at = rep.created_at
    db_session.commit()
    assert list_notes_route(db_session).notes[0].call_outcome == "affirmed"
    _call(db_session, "MSFT", "exit", days_ago=0, report_id=rep.id)
    assert list_notes_route(db_session).notes[0].call_outcome == "opened"

    upd = update_note_route(out.id, InvestorNoteUpdate(standing=True, text=" trim it  now "), db_session)
    assert upd.standing is True and upd.text == "trim it now"
    second = create_note_route(InvestorNoteCreate(text="portfolio-level"), db_session)
    assert second.ticker is None and second.call_outcome is None
    update_note_route(out.id, InvestorNoteUpdate(archived=True), db_session)
    rows = list_notes_route(db_session).notes
    assert [r.id for r in rows] == [second.id, out.id] and rows[1].archived_at is not None
    update_note_route(out.id, InvestorNoteUpdate(archived=False), db_session)
    assert list_notes_route(db_session).notes[1].archived_at is None

    delete_note_route(second.id, db_session)
    with pytest.raises(HTTPException) as exc:
        delete_note_route(second.id, db_session)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        update_note_route(second.id, InvestorNoteUpdate(text="x"), db_session)
    assert exc.value.status_code == 404
    with pytest.raises(ValueError):
        InvestorNoteCreate(text="   ")


def test_generate_acknowledges_the_notes_its_digest_carried(db_session, stub_market, stub_chat):
    enable_llm(db_session)
    seed_portfolio(db_session, stub_market)
    note = investor_notes.create_note(db_session, "MSFT", "hold through the print", False)
    stub_chat["answers"] = ["## Take\nProse.\n\n## Bottom line\nNothing to do.", NO_CALLS]

    report = advisor.generate(db_session, "review")

    assert "INVESTOR NOTES" in report.digest and 'MSFT: "hold through the print"' in report.digest
    db_session.refresh(note)
    assert note.acknowledged_report_id == report.id
    assert note.acknowledged_by == f"review:{report.id}"
    assert "INVESTOR NOTES" not in advisor.build_digest(db_session, "review")
    assert "INVESTOR NOTES" in advisor.build_digest(db_session, "moves")


# ---------- the investor's stated level as provenance (2026-09-16) ----------

def test_investor_levels_reads_numbers_ranges_and_decades():
    lv = advice.investor_levels
    assert lv("That entry looks high to me. I would wait for the mid 80s") == [(83.0, 87.0)]
    assert lv("low 80s") == [(80.0, 83.5)]
    assert lv("high-80s") == [(86.5, 90.0)]
    assert lv("the 80s") == [(80.0, 90.0)]
    assert lv("83-87") == [(83.0, 87.0)]
    assert lv("83 to 87") == [(83.0, 87.0)]
    assert lv("between 83 and 87") == [(83.0, 87.0)]
    lo, hi = lv("I'd buy at $85.50")[0]
    assert lo == pytest.approx(85.5 * 0.995) and hi == pytest.approx(85.5 * 1.005)
    assert lv("10% lower, see the 10-Q and report #123 on 2026-11-04") == []
    assert lv("") == []
    # The desk's number parses with or without decimals; a percentage does not.
    assert advice._line_level("buy ~$100 at 85 into the zone") == 85.0
    assert advice._line_level("buy ~$100 at 85.50 into the zone") == 85.5
    assert advice._line_level("trim to 5% at 3% of the book") is None


def test_the_investors_level_is_provenance_and_a_moved_anchor_drops_the_stale_deadline(db_session, monkeypatch):
    """The desk could agree to "the investor's mid-80s zone" but
    write no number the rules allowed, so the fold kept the 96.80
    anchor and the "today" deadline. The dispute's zone is now provenance
    for a number inside it, and a fold that moves the anchor drops a
    deadline the line does not restate."""
    from tests.test_advice import _stub_levels
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 302.0)}))
    _stub_levels(monkeypatch, [296.80])
    soon = (date.today() + timedelta(days=1)).isoformat()
    r1 = _moves(
        db_session,
        f"## Bottom line\n- AMGN (Amgen) — buy ~$100 today {soon} toward sup 296.80 — entry\n",
        days_ago=2,
    )
    assert advice.extract_for_report(db_session, r1) == 1
    call = db_session.query(AdviceCall).one()
    assert call.level == pytest.approx(296.80)
    assert call.horizon_date == date.fromisoformat(soon)
    advice.dispute_call(db_session, call.id, "that entry looks high, I would wait for the mid 280s")
    # A number inside the zone folds in although no computed level sits there.
    r2 = _moves(
        db_session,
        _answer(
            "- AMGN (Amgen) — buy ~$100 at 285.00 — into the investor's zone",
            "AMGN (Amgen) — re-sizing to the investor's zone.",
        ),
    )
    advice.extract_for_report(db_session, r2)
    db_session.refresh(call)
    assert call.level == pytest.approx(285.0)
    assert call.horizon_date is None  # the old deadline belonged to the 296.80 setup
    assert call.dispute_answered_report_id == r2.id and call.times_affirmed == 2
    # A number outside the zone and off every computed level is still
    # dropped, and the anchor stands (adopt-if-present).
    r3 = _moves(db_session, "## Bottom line\n- AMGN (Amgen) — buy ~$100 at 270.00 — drifting\n")
    advice.extract_for_report(db_session, r3)
    db_session.refresh(call)
    assert call.level == pytest.approx(285.0)


def test_a_notes_stated_level_is_provenance_for_a_fresh_call(db_session, monkeypatch):
    from tests.test_advice import _stub_levels
    hold(db_session, "AMGN")
    stub_closes(monkeypatch, closes_frame(30, {"AMGN": (300.0, 302.0)}))
    _stub_levels(monkeypatch, [296.80])
    investor_notes.create_note(db_session, "AMGN", "I'd add at 280", standing=False)
    r = _moves(db_session, "## Bottom line\n- AMGN (Amgen) — buy ~$100 at 280.00 — the investor's level\n")
    advice.extract_for_report(db_session, r)
    assert db_session.query(AdviceCall).one().level == pytest.approx(280.0)


def test_digest_shows_the_investors_level_beside_a_dispute_and_a_note(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    call = _call(db_session, "MSFT", "trim", days_ago=5, name="Microsoft", size_hint="to 2%")
    advice.dispute_call(db_session, call.id, "trim later, into the high 480s")
    digest = advisor.build_digest(db_session, "moves")
    block = digest.split("STANDING CALLS")[1].split("HOLDINGS (by weight")[0]
    line = next(l for l in block.splitlines() if l.startswith("- MSFT (Microsoft) — TRIM to 2%"))
    assert line.endswith(
        ': "trim later, into the high 480s" [investor level 486.50–490.00: valid provenance — '
        "anchor a re-sized line 'at NN.NN' inside it]"
    )
    investor_notes.create_note(db_session, "MSFT", "or add back at 450", standing=False)
    digest = advisor.build_digest(db_session, "moves")
    assert '"or add back at 450" [investor level 447.75–452.25: valid provenance' in digest
    # The rules tell the desk to write the number.
    assert "the investor's own level is valid provenance" in advisor._SHARED_RULES
    assert "a stated level too" in advisor.MOVES_SYSTEM
