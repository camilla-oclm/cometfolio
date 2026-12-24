"""The conversational advisor: one free-form question, answered in the
advisor's own voice (POST /api/advisor/ask).

The context is the same review digest the CIO lens reads, plus three
memories no single lens gets in one place: the other lenses' latest bottom
lines, the advice scorecard (the adviser's own track record, scored on read
against the investor's actual trades), and the recent Q&A trail so
follow-up questions land in context. The system prompt reuses the lens
guards verbatim (advisor._RULES_HEAD / _RULES_TAIL) and swaps only the
report-format contract for a conversational one — answers carry no
'## Bottom line' and are never scorecard-extracted: standing calls come
from reports alone.

Each exchange is stored (question + answer only — not the ~100k-char
context, which would bloat the DB at chat cadence; reports keep that role).
On-demand only, and the router holds the single-flight LLM gate around
``answer()`` like every other quota spender.
"""
import logging
import re
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AdviceCall,
    AdvisorQuestion,
    Candidate,
    Transaction,
    WatchlistItem,
)
from app.services import advisor, llm_catalog, llm_providers, news
from app.services.clock import local_date_of_utc

log = logging.getLogger(__name__)

ASK_MAX_TOKENS = 8_000  # conversational: half a report's budget
ASK_TIMEOUT_SECONDS = 600.0  # same as reports — high think rides long
QUESTION_MAX_CHARS = 4_000
HISTORY_TURNS = 6  # prior exchanges embedded for follow-up context
HISTORY_ANSWER_MAX_CHARS = 1_500  # per embedded prior answer
# The ↩ follow-up target gets its own full embed: the recent trail alone
# anchors nothing once the exchange scrolls out of its window, and its
# 1,500-char trim cuts exactly the later sections a follow-up tends to
# chase. Brief-sized, like every other full embed.
FOLLOW_UP_ANSWER_MAX_CHARS = 4_000

_ASK_CONTRACT = (
    "This is a conversational answer, not a report: no '## Bottom line' "
    "section and no heading scaffolding — plain markdown prose, with a "
    "heading or short list only where a long answer genuinely needs "
    "structure. Answer the question actually asked, first and directly; "
    "length follows the question — a factual ask deserves a few sentences, "
    "a judgment call a few paragraphs, never a full report. When your "
    "answer recommends action on a position, state it unambiguously in the "
    "prose — the ticker, one action word (buy / trim / exit / hold / "
    "watch) and your sizing, staged when conviction is moderate or a dated "
    "event is near ('half now, half after the print'). "
)

_ASK_MEMORY_RULES = (
    "Everything after the digest is your own memory, not the investor's "
    "words: the latest bottom lines of your moves and journal reports (the "
    "review's sits in the PREVIOUS REVIEW REPORT section of the digest, "
    "and your standing calls with their scored record sit in its STANDING "
    "CALLS section) and the RECENT Q&A exchanges, oldest "
    "first. Speak as the one adviser behind all of it: no "
    "re-introductions, no summarizing the portfolio unasked, and pick up a "
    "prior exchange when the question follows from one. Conversational "
    "answers are not scored, but your standing calls are: when your answer "
    "contradicts a standing call or a previous answer, say so and say what "
    "changed. Answer from the digest and your memory alone; when the "
    "question needs information neither carries (a live quote, an unstored "
    "headline, tomorrow's news), say what is missing rather than guessing."
)

ASK_SYSTEM = (
    "You are the investor's portfolio adviser — the same desk that writes "
    "the stored review, moves and journal reports — answering one direct "
    "question in conversation. "
    + advisor._RULES_HEAD
    + _ASK_CONTRACT
    + advisor._RULES_TAIL
    + "\n"
    + _ASK_MEMORY_RULES
)


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + " …[trimmed]"


def _lens_memory_lines(db: Session) -> list[str]:
    """The latest moves/journal bottom lines. The review's own memory block
    (bottom line + WHAT CHANGED) already sits inside the review digest."""
    lines = [
        "",
        "OTHER LENS MEMORY (your latest moves and journal bottom lines; the "
        "review's is in the PREVIOUS REVIEW REPORT section above)",
    ]
    found = False
    for kind in ("moves", "journal"):
        prev = advisor.last_report(db, kind)
        if prev is None:
            continue
        found = True
        bottom = advisor._bottom_line(prev.content) or (
            "(no explicit bottom line was recorded)"
        )
        prev_date = local_date_of_utc(prev.created_at).isoformat()
        lines.append(f"Latest {kind} ({prev_date}):")
        lines.append(_trim(bottom, advisor.BRIEF_EMBED_MAX_CHARS))
    if not found:
        lines.append("No moves or journal reports stored yet.")
    return lines


def _qa_history_lines(db: Session, exclude_id: int | None = None) -> list[str]:
    """The last few exchanges, oldest first, so follow-ups read naturally.
    ``exclude_id`` keeps an anchored follow-up target out of the trail —
    it rides in its own full-length block instead of twice."""
    stmt = select(AdvisorQuestion).order_by(AdvisorQuestion.id.desc())
    if exclude_id is not None:
        stmt = stmt.where(AdvisorQuestion.id != exclude_id)
    rows = list(db.scalars(stmt.limit(HISTORY_TURNS)).all())
    lines = ["", "RECENT Q&A (your conversation with the investor, oldest first)"]
    if not rows:
        lines.append("None yet — this is the first question.")
        return lines
    for qa in reversed(rows):
        when = local_date_of_utc(qa.created_at).isoformat()
        lines.append(f"[{when}] Q: {qa.question}")
        lines.append("A: " + _trim(qa.answer, HISTORY_ANSWER_MAX_CHARS))
    return lines


def _focus_tickers(db: Session, text: str) -> set[str]:
    """The known symbols the question (and recent trail) actually concerns —
    build_digest collapses every other holding's news to its rollup line
    (audit #7: a two-line follow-up about one name must not pay for every
    holding's narrative). Matched DB-locally against transaction, watchlist
    and discovery-pool symbols — by symbol (word-boundary, case-insensitive,
    the pre-dot base counts: "ads" hits ADS.DE) or by a stored company name
    (pool + scorecard names; 4+ chars, substring). Empty = nothing named;
    build_digest then falls back to the top holdings by weight."""
    symbols: set[str] = {
        str(t).upper()
        for t in (
            list(db.scalars(select(Transaction.ticker).distinct()))
            + list(db.scalars(select(WatchlistItem.ticker)))
            + list(db.scalars(select(Candidate.ticker)))
        )
    }
    names: dict[str, str] = {}
    for ticker, name in db.execute(
        select(Candidate.ticker, Candidate.name).where(Candidate.name != "")
    ):
        names.setdefault(str(ticker).upper(), str(name))
    for ticker, name in db.execute(
        select(AdviceCall.ticker, AdviceCall.name).where(AdviceCall.name.is_not(None))
    ):
        names.setdefault(str(ticker).upper(), str(name))

    low = text.lower()
    focus: set[str] = set()
    for sym in symbols:
        stems = {sym} | {sym.split(".")[0]}
        for stem in stems:
            if len(stem) < 2:
                continue  # one-letter stems match everything — name it fully
            if re.search(rf"\b{re.escape(stem.lower())}\b", low):
                focus.add(sym)
                break
    for sym, name in names.items():
        if sym in focus or sym not in symbols:
            continue
        if len(name) >= 4 and name.lower() in low:
            focus.add(sym)
    return focus


def _follow_up_lines(qa: AdvisorQuestion) -> list[str]:
    """The exchange the investor pressed ↩ follow-up on, embedded in full
    at its own cap — present even when it has scrolled out of the recent
    trail, and marked so the model knows exactly which conversation the
    question continues."""
    when = local_date_of_utc(qa.created_at).isoformat()
    return [
        "",
        "FOLLOWING UP (the investor pressed follow-up on this stored "
        "exchange — the question below continues it)",
        f"[{when}] Q: {qa.question}",
        "A: " + _trim(qa.answer, FOLLOW_UP_ANSWER_MAX_CHARS),
    ]


def build_context(
    db: Session, question: str, follow_up: AdvisorQuestion | None = None
) -> str:
    """The full user message: the review digest (shared sections + review
    memory + WHAT CHANGED + the STANDING CALLS record — the digest carries
    the scorecard since phase-2, so no separate section here and no second
    scoring pass), the other lenses' bottom lines, the recent Q&A trail,
    the anchored follow-up exchange when one was named, then the question —
    dated, so "this week" means something. News detail is question-targeted:
    named holdings keep their full entry, the rest collapse to rollups (the
    trail and the follow-up target count too, so follow-ups still see the
    prior subject's detail). Raises ValueError on an empty portfolio (via
    build_digest)."""
    qa_lines = _qa_history_lines(
        db, exclude_id=follow_up.id if follow_up is not None else None
    )
    fu_lines = _follow_up_lines(follow_up) if follow_up is not None else []
    focus = _focus_tickers(db, "\n".join([question, *qa_lines, *fu_lines]))
    parts = [advisor.build_digest(db, "review", news_focus=focus)]
    parts += _lens_memory_lines(db)
    parts += qa_lines
    parts += fu_lines  # right before the question it anchors
    parts += ["", f"QUESTION ({date.today().isoformat()})", question]
    return "\n".join(parts)


def answer(
    db: Session, question: str, follow_up_id: int | None = None
) -> AdvisorQuestion:
    """Answer one question and store the exchange. ``follow_up_id`` anchors
    the stored exchange the question continues (embedded in full).

    Raises ValueError for an empty/oversized question, a missing follow-up
    target or an empty portfolio, ProviderError when the integration is
    off, the call fails, or the model answers empty twice (nothing is
    stored then). Caller holds the LLM gate.
    """
    q = question.strip()
    if not q:
        raise ValueError("Ask a question — the request's 'question' was empty.")
    if len(q) > QUESTION_MAX_CHARS:
        raise ValueError(
            f"That question is over the {QUESTION_MAX_CHARS:,}-character "
            "limit — trim it down."
        )
    follow_up = None
    if follow_up_id is not None:
        follow_up = db.get(AdvisorQuestion, follow_up_id)
        if follow_up is None:
            raise ValueError(
                "That exchange no longer exists (deleted?) — ask again "
                "without the follow-up link."
            )
    llm_providers.require_llm(db)  # friendly error before any heavy work
    model, think = llm_catalog.model_config(db, "ask")
    context = build_context(db, q, follow_up)

    # One retry on an empty answer, dialing thinking down — same diagnosed
    # failure mode as generate(): the reasoning trace can eat the whole
    # token budget before any answer. Nothing is stored on failure.
    content = ""
    for attempt in (1, 2):
        raw = llm_providers.chat(
            db,
            model,
            ASK_SYSTEM,
            context,
            max_tokens=ASK_MAX_TOKENS,
            think=think,
            timeout=ASK_TIMEOUT_SECONDS,
        )
        content = news.strip_think(raw).strip()
        if content:
            break
        log.warning("advisor ask: empty answer from %s (attempt %d/2)", model, attempt)
        if isinstance(think, str):
            think = "low"
        elif think:
            think = False
    if not content:
        raise llm_providers.ProviderError(
            "The model returned an empty answer twice in a row — try again."
        )

    qa = AdvisorQuestion(
        created_at=datetime.now(timezone.utc),
        model=model,
        question=q,
        answer=content,
    )
    db.add(qa)
    db.commit()
    db.refresh(qa)
    return qa


def list_questions(db: Session) -> list[AdvisorQuestion]:
    """Stored exchanges, newest first."""
    return list(
        db.scalars(
            select(AdvisorQuestion).order_by(AdvisorQuestion.id.desc())
        ).all()
    )


def delete_question(db: Session, qa_id: int) -> bool:
    """Delete one stored exchange; returns False when it doesn't exist."""
    qa = db.get(AdvisorQuestion, qa_id)
    if qa is None:
        return False
    db.delete(qa)
    db.commit()
    return True
