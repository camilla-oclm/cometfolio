"""Advise the adviser (WP5b of the 2026-09-06 Advisor review, agreed
2026-09-07): dated, topical input from the investor — "hold through the
print, the 10-Q is the tell" — distinct from the standing mandate (the
investor_policy setting, which binds every report) and from the removed
Ask lane (conversational, never in the digest).

Open notes ride an INVESTOR NOTES section right under INVESTOR POLICY in
every lens digest; the shared rules make the report acknowledge each —
adopt it into '## Bottom line' as a call, or say why not. Acknowledgement
is deterministic: a note is acknowledged by the first report (any lens)
whose digest carried it, stamped at generation time; `acknowledged_by`
records every lens that has carried it as "kind:report_id" pairs so a lens
sees a plain note ONCE and a STANDING note every time (it binds like the
policy until archived). Whether a matching call appeared is read from the
call record on the way out, never stored.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AdviceCall, AdvisorReport, InvestorNote, Theme, TickerTheme
from app.schemas import InvestorNoteOut
from app.services.clock import local_date_of_utc

NOTE_EMBED_MAX_CHARS = 500  # per note line in the digest
DIGEST_MAX_NOTES = 20


def _naive(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def pairs_of(note: InvestorNote) -> list[tuple[str, int]]:
    """The "kind:report_id" pairs in acknowledged_by, in stamping order."""
    out: list[tuple[str, int]] = []
    for raw in (note.acknowledged_by or "").split(","):
        kind, _, rid = raw.strip().partition(":")
        if kind and rid.isdigit():
            out.append((kind, int(rid)))
    return out


def kinds_of(note: InvestorNote) -> list[str]:
    seen: list[str] = []
    for kind, _ in pairs_of(note):
        if kind not in seen:
            seen.append(kind)
    return seen


def open_notes(db: Session) -> list[InvestorNote]:
    """Every unarchived note, oldest first (the digest reads chronologically)."""
    return list(
        db.scalars(
            select(InvestorNote)
            .where(InvestorNote.archived_at.is_(None))
            .order_by(InvestorNote.created_at, InvestorNote.id)
        ).all()
    )


def carried(db: Session, kind: str) -> list[InvestorNote]:
    """The notes this lens's digest carries now: every open note it has not
    acknowledged yet, plus every open standing note (those ride every
    time). Oldest first; capped at DIGEST_MAX_NOTES newest."""
    notes = [n for n in open_notes(db) if n.standing or kind not in kinds_of(n)]
    return notes[-DIGEST_MAX_NOTES:]


def digest_lines(db: Session, kind: str) -> list[str]:
    """The INVESTOR NOTES section for ``kind``'s digest — absent entirely
    when nothing is pending (the INVESTOR POLICY idiom: never hand the
    model an empty section)."""
    from app.services import advice

    notes = carried(db, kind)
    if not notes:
        return []
    themes = _themes(db) if any(n.theme_id is not None for n in notes) else {}
    lines = ["", "INVESTOR NOTES (dated input from the client — acknowledge each)"]
    for n in notes:
        day = local_date_of_utc(_naive(n.created_at))
        who = n.ticker or "(portfolio)"
        if n.theme_id is not None:
            # A note on a theme names its members as of today, so the lens
            # knows which names it binds (membership is the investor's).
            theme = themes.get(n.theme_id)
            if theme is None:
                who = "(a theme since deleted)"
            else:
                name, members = theme
                who = (
                    f'theme "{name}" (applies to its members: {", ".join(members)})'
                    if members
                    else f'theme "{name}" (no members yet)'
                )
        text = " ".join(n.text.split())
        if len(text) > NOTE_EMBED_MAX_CHARS:
            text = text[:NOTE_EMBED_MAX_CHARS].rstrip() + " […]"
        # A level the note names on a ticker is provenance for an anchor
        # (2026-09-16) — show the desk the usable range.
        hint = ""
        named = advice.investor_levels(n.text) if n.ticker else []
        ranges = advice.plausible_levels(n.text, advice.known_price(db, n.ticker)) if named else []
        if ranges:
            hint = f" [investor level {advice.levels_text(ranges)}: valid provenance for an anchor 'at NN.NN' inside it]"
        lines.append(
            f"- {day.isoformat() if day else '—'} {who}: \"{text}\""
            + (" (standing)" if n.standing else "")
            + hint
        )
    return lines


def acknowledge(db: Session, notes: list[InvestorNote], report: AdvisorReport) -> int:
    """Stamp the notes a just-stored report's digest carried: the first
    report to carry a note becomes its acknowledgement, and the report's
    lens joins acknowledged_by once. Returns how many rows changed; commits."""
    changed = 0
    for n in notes:
        if report.kind in kinds_of(n) and n.acknowledged_report_id is not None:
            continue
        if n.acknowledged_report_id is None:
            n.acknowledged_report_id = report.id
            n.acknowledged_at = report.created_at
        if report.kind not in kinds_of(n):
            pair = f"{report.kind}:{report.id}"
            n.acknowledged_by = f"{n.acknowledged_by},{pair}" if n.acknowledged_by else pair
        changed += 1
    if changed:
        db.commit()
    return changed


def forget_report(db: Session, report: AdvisorReport) -> None:
    """Take a report that is being deleted out of the notes' marks, so its
    lens reads them again (2026-12-22 review: the note stayed acknowledged
    by a report nobody can read, and that lens never saw it again). Matched
    on kind AND id: ids are reused after a delete. The acknowledgement moves
    to the next report that carried the note, if one did. Never commits;
    the caller's transaction does."""
    gone = (report.kind, report.id)
    for note in db.scalars(
        select(InvestorNote).where(InvestorNote.acknowledged_by.contains(f"{report.kind}:{report.id}"))
    ):
        pairs = pairs_of(note)
        if gone not in pairs:
            continue  # "moves:12" contains "moves:1"
        first = next((p for p in pairs if p[1] == note.acknowledged_report_id), None)
        left = [p for p in pairs if p != gone]
        note.acknowledged_by = ",".join(f"{kind}:{rid}" for kind, rid in left)
        if first != gone:
            continue
        heir = db.get(AdvisorReport, left[0][1]) if left else None
        note.acknowledged_report_id = left[0][1] if left else None
        note.acknowledged_at = heir.created_at if heir is not None else None


def pending_wake(db: Session, kind: str, since: datetime) -> str | None:
    """The One Button's wake reason for ``kind``: open notes this lens has
    not acknowledged that are newer than its previous report, or None."""
    since = _naive(since)
    n = sum(
        1
        for note in open_notes(db)
        if kind not in kinds_of(note) and _naive(note.created_at) > since
    )
    if not n:
        return None
    return f"{n} investor note{'s' if n != 1 else ''} awaiting acknowledgement"


def _themes(db: Session) -> dict[int, tuple[str, list[str]]]:
    """theme id -> (name, its tickers sorted)."""
    members: dict[int, list[str]] = {}
    for row in db.scalars(select(TickerTheme).order_by(TickerTheme.ticker)):
        members.setdefault(row.theme_id, []).append(row.ticker)
    return {t.id: (t.name, members.get(t.id, [])) for t in db.scalars(select(Theme))}


def _note_tickers(note: InvestorNote, themes: dict[int, tuple[str, list[str]]]) -> list[str]:
    """The names a note is about: its ticker, or its theme's members now."""
    if note.ticker:
        return [note.ticker]
    if note.theme_id is not None and note.theme_id in themes:
        return themes[note.theme_id][1]
    return []


def _call_outcome(
    db: Session,
    note: InvestorNote,
    reports: dict[int, AdvisorReport],
    themes: dict[int, tuple[str, list[str]]],
) -> str | None:
    """What the acknowledging reports did about a note on one name or on a
    theme, from the call record: "opened" (a call on the ticker — or on any
    member of the theme — first made by one of them), "affirmed" (a
    standing call re-stated by one), "none" — null while unacknowledged or
    for a portfolio-level note."""
    ids = [rid for _, rid in pairs_of(note)]
    if (not note.ticker and note.theme_id is None) or not ids:
        return None
    tickers = _note_tickers(note, themes)
    calls = (
        list(db.scalars(select(AdviceCall).where(AdviceCall.ticker.in_(tickers))).all())
        if tickers
        else []
    )
    if any(c.report_id in ids for c in calls):
        return "opened"
    stamps = {_naive(reports[rid].created_at) for rid in ids if rid in reports}
    if any(_naive(c.last_affirmed_at) in stamps for c in calls if c.last_affirmed_at):
        return "affirmed"
    return "none"


def note_out(
    db: Session,
    note: InvestorNote,
    reports: dict[int, AdvisorReport] | None = None,
    themes: dict[int, tuple[str, list[str]]] | None = None,
) -> InvestorNoteOut:
    pairs = pairs_of(note)
    if reports is None:
        ids = [rid for _, rid in pairs]
        reports = (
            {r.id: r for r in db.scalars(select(AdvisorReport).where(AdvisorReport.id.in_(ids)))}
            if ids
            else {}
        )
    if themes is None:
        themes = _themes(db) if note.theme_id is not None else {}
    row = InvestorNoteOut.model_validate(note)
    row.acknowledged_kinds = kinds_of(note)
    row.acknowledged_kind = next(
        (kind for kind, rid in pairs if rid == note.acknowledged_report_id), None
    )
    row.call_outcome = _call_outcome(db, note, reports, themes)
    if note.theme_id is not None and note.theme_id in themes:
        theme = db.get(Theme, note.theme_id)
        row.theme_name = theme.name if theme else None
        row.theme_color = theme.color if theme else None
    return row


def list_notes(db: Session) -> list[InvestorNoteOut]:
    """Open notes newest first, then the archived ones newest first."""
    notes = list(db.scalars(select(InvestorNote).order_by(InvestorNote.id.desc())).all())
    ids = sorted({rid for n in notes for _, rid in pairs_of(n)})
    reports = (
        {r.id: r for r in db.scalars(select(AdvisorReport).where(AdvisorReport.id.in_(ids)))}
        if ids
        else {}
    )
    themes = _themes(db) if any(n.theme_id is not None for n in notes) else {}
    open_rows = [note_out(db, n, reports, themes) for n in notes if n.archived_at is None]
    archived = [note_out(db, n, reports, themes) for n in notes if n.archived_at is not None]
    return open_rows + archived


def create_note(
    db: Session,
    ticker: str | None,
    text: str,
    standing: bool,
    theme_id: int | None = None,
) -> InvestorNote:
    """A note on one name, on one theme (theme_id), or on the portfolio.
    The router validates that ticker and theme_id aren't both set."""
    clean_ticker = (ticker or "").strip().upper() or None
    note = InvestorNote(
        created_at=datetime.now(timezone.utc),
        ticker=clean_ticker,
        theme_id=None if clean_ticker else theme_id,
        text=" ".join(text.split()),
        standing=bool(standing),
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    return note


def update_note(
    db: Session,
    note_id: int,
    text: str | None = None,
    standing: bool | None = None,
    archived: bool | None = None,
) -> InvestorNote:
    note = db.get(InvestorNote, note_id)
    if note is None:
        raise LookupError(f"No note with id {note_id}")
    if text is not None:
        note.text = " ".join(text.split())
    if standing is not None:
        note.standing = bool(standing)
    if archived is not None:
        note.archived_at = datetime.now(timezone.utc) if archived else None
    db.commit()
    db.refresh(note)
    return note


def delete_note(db: Session, note_id: int) -> bool:
    note = db.get(InvestorNote, note_id)
    if note is None:
        return False
    db.delete(note)
    db.commit()
    return True
