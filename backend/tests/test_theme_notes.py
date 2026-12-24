"""Advise the adviser on a theme (0034, 2026-11-02): a note on one of the
investor's themes rides the digest with the theme's members, reads back
what the record did across those members, and survives the theme."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app.models import InvestorNote
from app.routers.advisor import create_note as create_note_route
from app.routers.advisor import list_notes as list_notes_route
from app.routers.themes import create_theme, delete_theme
from app.schemas import InvestorNoteCreate, ThemeCreate
from app.services import advice, advisor, investor_notes
from tests.test_advisor import seed_portfolio, seed_prev_report
from tests.test_decide_act import _call

HEAD = "INVESTOR NOTES (dated input from the client — acknowledge each)"


def notes_section(digest: str) -> str:
    return digest.split(HEAD)[1].split("\n\n")[0]


def test_a_theme_note_names_its_members_and_reads_back_the_record(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    theme = create_theme(ThemeCreate(name="Chips", cap_pct=40, tickers=["NVDA", "AAPL"]), db_session)

    out = create_note_route(
        InvestorNoteCreate(theme_id=theme["id"], text="  no adds until it is back under the cap, even at 85 "),
        db_session,
    )
    assert out.ticker is None and out.theme_id == theme["id"]
    assert out.theme_name == "Chips" and out.theme_color == theme["color"]
    assert out.text == "no adds until it is back under the cap, even at 85"
    assert out.call_outcome is None  # unacknowledged

    day = advice.local_date_of_utc(db_session.get(InvestorNote, out.id).created_at).isoformat()
    line = notes_section(advisor.build_digest(db_session, "review"))
    assert (
        f'- {day} theme "Chips" (applies to its members: AAPL, NVDA): '
        '"no adds until it is back under the cap, even at 85"'
    ) in line
    # A level in a theme note is no anchor provenance (that stays per name).
    assert "[investor level" not in line

    rep = seed_prev_report(db_session, "moves", datetime.now(timezone.utc))
    investor_notes.acknowledge(db_session, [db_session.get(InvestorNote, out.id)], rep)
    assert list_notes_route(db_session).notes[0].call_outcome == "none"
    # A call on any member, first made by the acknowledging report.
    _call(db_session, "NVDA", "buy", days_ago=0, report_id=rep.id)
    assert list_notes_route(db_session).notes[0].call_outcome == "opened"

    # The theme goes; the note stays on the record and says so.
    delete_theme(theme["id"], db_session)
    row = list_notes_route(db_session).notes[0]
    assert row.theme_id == theme["id"] and row.theme_name is None and row.call_outcome == "none"
    investor_notes.update_note(db_session, out.id, standing=True)  # ride again
    assert '(a theme since deleted): "no adds' in notes_section(advisor.build_digest(db_session, "review"))


def test_theme_note_validation_and_an_empty_theme(db_session, stub_market):
    seed_portfolio(db_session, stub_market)
    theme = create_theme(ThemeCreate(name="Space"), db_session)

    with pytest.raises(HTTPException) as e:
        create_note_route(InvestorNoteCreate(ticker="AAPL", theme_id=theme["id"], text="x"), db_session)
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        create_note_route(InvestorNoteCreate(theme_id=999, text="x"), db_session)
    assert e.value.status_code == 404
    assert db_session.query(InvestorNote).count() == 0

    create_note_route(InvestorNoteCreate(theme_id=theme["id"], text="start small"), db_session)
    assert 'theme "Space" (no members yet): "start small"' in notes_section(
        advisor.build_digest(db_session, "review")
    )
    # Ticker and portfolio notes read exactly as before.
    t = create_note_route(InvestorNoteCreate(ticker="msft", text="hold"), db_session)
    p = create_note_route(InvestorNoteCreate(text="no new names"), db_session)
    assert t.ticker == "MSFT" and t.theme_id is None and t.theme_name is None
    assert p.ticker is None and p.theme_id is None and p.call_outcome is None
