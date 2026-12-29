from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AdvisorReport, Theme, Transaction
from app.routers.settings import get_setting
from app.schemas import (
    AdviceCallOut,
    AdvisorQuestionOut,
    AdvisorReportOut,
    AdvisorReportRow,
    AdvisorResponse,
    AskHistoryResponse,
    AskRequest,
    DeclineRequest,
    DisputeRequest,
    ExtractCallsRequest,
    ExtractStatus,
    InvestorNoteCreate,
    InvestorNoteOut,
    InvestorNoteUpdate,
    InvestorNotesResponse,
    LensMaterial,
    MaterialResponse,
    NextCash,
    Earmark,
    PlaybookResponse,
    RecapResponse,
    ScorecardResponse,
    ShadowBookResponse,
    TodayQuote,
    TodayResponse,
)
from app.services import (
    advice,
    advice_backfill,
    advisor,
    advisor_ask,
    investor_notes,
    llm_gate,
    llm_providers,
    market_data,
    playbook,
    shadow_book,
    trade_slots,
)
from app.services import goal as goal_service
from app.services import portfolio as engine
from app.services.quotes import extended_state, pct_to_level, quote_state

router = APIRouter(prefix="/api/advisor", tags=["advisor"])


@router.get("", response_model=AdvisorResponse)
def get_reports(db: Session = Depends(get_db), full: bool = False):
    """Stored reports (newest first) — readable with the integration off.
    Digests stay behind the detail route: at 100k+ chars per report they'd
    make this list response grow into tens of MB over time. Report content
    rides along only for the newest report of each lens (the standing
    take); older rows carry content=null and load on demand — pass
    ?full=1 to get every report's content in one go."""
    llm_enabled, llm_ready = llm_providers.llm_status(db)
    reports = advisor.list_reports(db)  # newest first
    # Each diff-able report's predecessor of the same lens, for the call
    # diff at the head of the report and in the history picker.
    previous: dict[int, AdvisorReport] = {}
    last_of_kind: dict[str, AdvisorReport] = {}
    for r in reversed(reports):  # oldest first
        if r.kind in advice.DIFF_KINDS:
            if r.kind in last_of_kind:
                previous[r.id] = last_of_kind[r.kind]
            last_of_kind[r.kind] = r
    seen_kinds: set[str] = set()
    rows = []
    for r in reports:
        latest = r.kind not in seen_kinds
        seen_kinds.add(r.kind)
        prev = previous.get(r.id)
        rows.append(
            AdvisorReportRow(
                id=r.id, kind=r.kind, created_at=r.created_at,
                model=r.model, content=r.content if (full or latest) else None,
                diff=advice.diff_bottom_lines(prev, r) if prev is not None else None,
                **advisor.digest_context(r.digest),
            )
        )
    return AdvisorResponse(
        reports=rows, llm_enabled=llm_enabled, llm_ready=llm_ready,
    )


# NOTE: registered before GET /{report_id} — "/scorecard" must not parse as
# a report id.
@router.get("/scorecard", response_model=ScorecardResponse)
def get_scorecard(db: Session = Depends(get_db)):
    """The advice scorecard: every extracted call scored on read against the
    trade log (followed?) and the price store (what did the price do since —
    direction-aware, so a fall after an exit call is a hit). Readable with
    the integration off; the only network it may touch is a closes delta."""
    calls, summary, overall = advice.shared_scorecard(db)
    return ScorecardResponse(
        calls=calls,
        summary=summary,
        overall=overall,
        remaining_unextracted=advice.remaining_unextracted(db),
    )


# NOTE: registered before GET /{report_id} for the same reason as /scorecard.
@router.get("/today", response_model=TodayResponse)
def get_today(db: Session = Depends(get_db)):
    """The call registry's live face: every OPEN standing call, most urgent
    first (act-by date, then ticker), with one cached quote per name so a
    row can say how far the price sits from its anchor. The very rows and
    states the Scorecard's Open list and the Calendar show — one registry
    rendered three ways (2026-09-06 review, U1/U2/M1). Readable with the
    integration off; quotes come from the 15-minute warm cache."""
    rows, _, overall = advice.shared_scorecard(db)
    open_rows = sorted(
        (r for r in rows if r.status == "open"),
        key=lambda r: (r.act_by or date.max, r.ticker),
    )
    quotes: dict[str, TodayQuote] = {}
    if open_rows:
        raw = market_data.get_quotes(sorted({r.ticker for r in open_rows}))
        # The positions behind sell-side calls, for the order ticket ("SELL
        # 12.5 MRK @ market"; "trim to 3%" -> the shares that gets there).
        # The holdings engine reads the same warm quote cache.
        base = get_setting(db, "base_currency").strip().upper() or "USD"
        txs = list(db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all())
        positions = {h.ticker: h for h in engine.build_holdings(txs, base)} if txs else {}
        for r in open_rows:
            if r.ticker in quotes:
                continue
            q = raw.get(r.ticker, {})
            ccy, price, day_pct = quote_state(r.ticker, q)
            held = positions.get(r.ticker)
            quotes[r.ticker] = TodayQuote(
                price=price,
                currency=ccy,
                day_change_pct=day_pct,
                extended=extended_state(q),
                to_level_pct=pct_to_level(r.level, price),
                held_qty=held.quantity if held is not None else None,
                weight_pct=held.weight_pct if held is not None else None,
            )
    return TodayResponse(
        calls=open_rows,
        quotes=quotes,
        as_of=overall.as_of if overall else None,
        calls_total=overall.calls if overall else 0,
        remaining_unextracted=advice.remaining_unextracted(db),
        trade_slots=trade_slots.usage(db),
        next_cash=_next_cash(db, open_rows),
    )


def _next_cash(db: Session, open_rows: list[AdviceCallOut]) -> NextCash | None:
    """The deposit plan (Goal page) and the buy-side calls waiting for the
    next deposit (2026-09-06 review M7) — null without a monthly plan."""
    base = get_setting(db, "base_currency").strip().upper() or "USD"
    try:
        plan = goal_service.build_goal(db, base).get("plan_tracking")
    except Exception:  # the goal needs a summary; an unpriced book must not break Today
        return None
    if not plan or not plan.get("planned_monthly"):
        return None
    return NextCash(
        planned_monthly=plan["planned_monthly"],
        this_month_net=plan.get("this_month_net") or 0.0,
        this_month_remaining=plan.get("this_month_remaining") or 0.0,
        shortfall=plan.get("shortfall"),
        monthly_gap=plan.get("monthly_gap"),
        window_months=plan.get("window_months") or 0,
        currency=base,
        earmarks=[
            Earmark(
                call_id=r.id, ticker=r.ticker, size_hint=r.size_hint, act_by=r.act_by,
                waits_for=r.waits_for, act_from=r.act_from, funding=r.funding,
            )
            for r in open_rows
            if r.action in advice.BUY_SIDE and advice.waits_for_deposit(r.funding)
        ],
    )


# NOTE: registered before GET /{report_id} for the same reason as /scorecard.
@router.get("/playbook", response_model=PlaybookResponse)
def get_playbook(db: Session = Depends(get_db)):
    """The per-holding playbook (2026-09-06 review M6): one line per
    holding — the adviser's current stance (the latest Moves bottom line),
    the level that would change it, the next dated event, when it was last
    reviewed, the open call's deadline. Read from what is stored; the only
    network is the quote cache the holdings read."""
    base = get_setting(db, "base_currency").strip().upper() or "USD"
    return playbook.build(db, base)


# NOTE: registered before GET /{report_id} for the same reason as /scorecard.
@router.get("/shadow", response_model=ShadowBookResponse)
def get_shadow_book(db: Session = Depends(get_db)):
    """The shadow book (2026-09-06 review M9): the portfolio that followed
    every call, applied on the call day at the call's basis price and
    stated size, as a TWR series beside the real one and the benchmark —
    "with advice vs without". Recomputed on read; the only network it may
    touch is the closes delta the performance chart already makes."""
    base = get_setting(db, "base_currency").strip().upper() or "USD"
    return shadow_book.build(db, base, advisor._benchmark(db))


# NOTE: registered before GET /{report_id} for the same reason as /scorecard.
@router.get("/material", response_model=MaterialResponse)
def get_material(db: Session = Depends(get_db)):
    """The One Button's run/skip read for each lens, right now: the reason
    it would run (a trade, a dispute, a note, a flip, a new market day) or
    the skip note it would show — so a manual press can ask "nothing
    changed, run anyway?" instead of spending a report on a repeat.
    DB-local, no network, no LLM."""
    lenses = []
    for kind in advisor.KINDS:
        reason = advisor.material_change(db, kind)
        lenses.append(
            LensMaterial(
                kind=kind,
                material=reason,
                note="" if reason else advisor.skip_note(db, kind),
            )
        )
    return MaterialResponse(lenses=lenses, weekend=advisor._is_weekend(date.today()))


# NOTE: registered before GET /{report_id} for the same reason as /scorecard.
@router.get("/recap", response_model=RecapResponse)
def get_recap(
    db: Session = Depends(get_db),
    week: date | None = Query(
        None,
        description="Any day of the week wanted; default = the most recent "
        "week whose Sunday has arrived (the Monday recap).",
    ),
):
    """The Monday recap (2026-09-06 review, M5): what happened to the calls
    over one Monday-to-Sunday week — opened, followed, lapsed, stood down,
    reversed, windows closed — each with the row's dated note, plus where
    the record stands (acting was worth / not acting has cost, the open
    book). Computed on read from the scorecard; readable with the
    integration off."""
    return advice.weekly_recap(db, week)


@router.post("/scorecard/extract", response_model=ExtractStatus)
def extract_calls(req: ExtractCallsRequest | None = None):
    """Launch the one-time extraction backfill as a background job and return
    its status immediately — poll GET /scorecard/extract while it runs. It
    survives the page (or the phone) going away; `limit` optionally caps the
    run, and with nothing pending this is a cheap no-op."""
    try:
        return advice_backfill.start(req.limit if req else None)
    except llm_gate.GateBusy as exc:
        raise HTTPException(409, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))


@router.get("/scorecard/extract", response_model=ExtractStatus)
def extract_status():
    """Current backfill progress — poll this while it runs."""
    return advice_backfill.snapshot()


@router.post("/scorecard/extract/stop", response_model=ExtractStatus)
def stop_extract():
    """Ask a running backfill to stop after the in-flight report; everything
    extracted so far is kept."""
    advice_backfill.request_stop()
    return advice_backfill.snapshot()


@router.delete("/scorecard/calls/{call_id}", status_code=204)
def delete_call(call_id: int, db: Session = Depends(get_db)):
    """Remove one standing call from the record — the escape hatch for rows a
    bug let in, kept API-only so pruning the track record stays deliberate."""
    if not advice.delete_call(db, call_id):
        raise HTTPException(404, f"No call with id {call_id}")


def _scored_row(db: Session, call_id: int) -> AdviceCallOut:
    # After the write that called it, so the write generation has moved and
    # this builds afresh; the page's next reads then share that build.
    rows, _, _ = advice.shared_scorecard(db)
    row = next((r for r in rows if r.id == call_id), None)
    if row is None:  # unreachable after a successful write, kept for shape
        raise HTTPException(404, f"No call with id {call_id}")
    return row


@router.post("/scorecard/calls/{call_id}/decline", response_model=AdviceCallOut)
def decline_call(call_id: int, req: DeclineRequest, db: Session = Depends(get_db)):
    """The investor's answer to a call: declined, with the reason in their
    words (2026-09-06 review WP5, decision D3). The call leaves the Today
    table, its anchor alert is retired, it is scored in its own bucket to
    the window's end, and the lenses are told not to re-pitch it until the
    tracker sees new evidence. Refused (409) when the trade log or a
    resting order already says the call was acted on. Returns the row as
    the scorecard now reads it."""
    try:
        advice.decline_call(db, call_id, req.reason)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return _scored_row(db, call_id)


@router.delete("/scorecard/calls/{call_id}/decline", response_model=AdviceCallOut)
def reconsider_call(call_id: int, db: Session = Depends(get_db)):
    """Undo a decline: the call stands again (Today table, anchor alert,
    re-pitching) exactly as before. Returns the row as the scorecard now
    reads it."""
    try:
        advice.reconsider_call(db, call_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    advice.sync_level_alerts(db)  # the anchor alert comes back while the call stands
    return _scored_row(db, call_id)


@router.post("/scorecard/calls/{call_id}/dispute", response_model=AdviceCallOut)
def dispute_call(call_id: int, req: DisputeRequest, db: Session = Depends(get_db)):
    """The investor disputes a standing call (WP5b): disagreement in their
    words, wanting an answer rather than a closure. The call stays open
    and keeps scoring; the digest marks it INVESTOR DISPUTES and the next
    Moves report must answer under '## Investor disputes' — the answer is
    then stored on the call. A new dispute re-opens the question (any
    earlier answer is cleared). Refused (409) unless the call is open.
    Returns the row as the scorecard now reads it."""
    try:
        advice.dispute_call(db, call_id, req.text)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return _scored_row(db, call_id)


@router.delete("/scorecard/calls/{call_id}/dispute", response_model=AdviceCallOut)
def withdraw_dispute(call_id: int, db: Session = Depends(get_db)):
    """Withdraw a dispute: the flag comes off the row; an answer that
    already landed stays on the record. Returns the row as the scorecard
    now reads it."""
    try:
        advice.withdraw_dispute(db, call_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    return _scored_row(db, call_id)


# NOTE: the /notes routes are registered before the parameterized routes —
# "notes" must never parse as a report id or a kind.
@router.get("/notes", response_model=InvestorNotesResponse)
def list_notes(db: Session = Depends(get_db)):
    """Advise the adviser (WP5b): the investor's dated notes — open first
    (newest first), then archived — each with its acknowledgement state
    (the first report whose digest carried it, every lens that has, and
    what the call record shows those reports did about it). Readable with
    the integration off."""
    return InvestorNotesResponse(notes=investor_notes.list_notes(db))


@router.post("/notes", response_model=InvestorNoteOut, status_code=201)
def create_note(req: InvestorNoteCreate, db: Session = Depends(get_db)):
    """A new note for the adviser — on one name (ticker), on one of the
    investor's themes (theme_id), or on the portfolio (neither). It rides
    the next digest of every lens under INVESTOR NOTES and wakes the lenses
    in the One Button; `standing` keeps it in every digest until archived."""
    if req.ticker and req.theme_id is not None:
        raise HTTPException(422, "A note is about one ticker or one theme, not both")
    if req.theme_id is not None and db.get(Theme, req.theme_id) is None:
        raise HTTPException(404, "Theme not found")
    note = investor_notes.create_note(db, req.ticker, req.text, req.standing, req.theme_id)
    return investor_notes.note_out(db, note)


@router.patch("/notes/{note_id}", response_model=InvestorNoteOut)
def update_note(note_id: int, req: InvestorNoteUpdate, db: Session = Depends(get_db)):
    """Edit a note's words or standing flag, or archive / unarchive it."""
    try:
        note = investor_notes.update_note(
            db, note_id, text=req.text, standing=req.standing, archived=req.archived
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    return investor_notes.note_out(db, note)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: int, db: Session = Depends(get_db)):
    """Delete a note outright (archiving keeps it on the record)."""
    if not investor_notes.delete_note(db, note_id):
        raise HTTPException(404, f"No note with id {note_id}")


# NOTE: like /scorecard, the /ask routes are registered before the
# parameterized routes — "ask" must never parse as a report id or a kind.
@router.get("/ask", response_model=AskHistoryResponse)
def ask_history(db: Session = Depends(get_db)):
    """Stored conversational exchanges, newest first — readable with the
    integration off."""
    return AskHistoryResponse(
        questions=[
            AdvisorQuestionOut.model_validate(q)
            for q in advisor_ask.list_questions(db)
        ]
    )


@router.post("/ask", response_model=AdvisorQuestionOut)
def ask(req: AskRequest, db: Session = Depends(get_db)):
    """One free-form question answered in the advisor's own voice — a full
    digest + memory read, so expect a minute or more. Holds the app-wide
    LLM gate like every quota spender; the exchange is stored."""
    try:
        with llm_gate.busy("an advisor answer"):
            qa = advisor_ask.answer(db, req.question, req.follow_up_id)
    except llm_gate.GateBusy as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
    return AdvisorQuestionOut.model_validate(qa)


@router.delete("/ask/{qa_id}", status_code=204)
def delete_question(qa_id: int, db: Session = Depends(get_db)):
    """Delete one stored exchange (history is otherwise kept)."""
    if not advisor_ask.delete_question(db, qa_id):
        raise HTTPException(404, "Question not found")


@router.get("/{report_id}", response_model=AdvisorReportOut)
def get_report(report_id: int, db: Session = Depends(get_db)):
    """One stored report with the full digest it was generated against —
    fetched on demand when the UI expands 'Data the model saw'."""
    report = advisor.get_report(db, report_id)
    if report is None:
        raise HTTPException(404, "Report not found")
    return AdvisorReportOut.model_validate(report)


@router.post("/{kind}", response_model=AdvisorReportOut)
def generate_report(kind: str, db: Session = Depends(get_db)):
    """One deep reasoning pass over the whole portfolio digest (on-demand
    only — the heaviest LLM call in the app, expect minutes)."""
    if kind not in advisor.KINDS:
        raise HTTPException(404, f"Unknown analysis kind — expected one of {sorted(advisor.KINDS)}")
    try:
        with llm_gate.busy("an advisor report"):
            report = advisor.generate(db, kind)
    except llm_gate.GateBusy as exc:  # another LLM task holds the gate
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
    return AdvisorReportOut.model_validate(report)


@router.delete("/{report_id}", status_code=204)
def delete_report(report_id: int, db: Session = Depends(get_db)):
    """Delete a stored report (the full history is otherwise kept)."""
    if not advisor.delete_report(db, report_id):
        raise HTTPException(404, "Report not found")
