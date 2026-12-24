from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Candidate, WatchlistItem
from app.schemas import (
    CandidateOut,
    CandidateQuote,
    CandidateSummaryOut,
    DiscoveryQuotesResponse,
    DiscoveryResponse,
    DiscoveryRunResult,
    DiscoverySummaryResponse,
    DismissRequest,
)
from app.services import discovery, llm_gate, llm_providers, market_data
from app.services.quotes import quote_state

router = APIRouter(prefix="/api/discovery", tags=["discovery"])


@router.get("", response_model=DiscoverySummaryResponse | DiscoveryResponse)
def get_candidates(db: Session = Depends(get_db), full: bool = False):
    """The whole candidate pool (newest first, every funnel status) —
    readable with the integrations off, and instant: no market call happens
    here. Live quotes come from GET /quotes so the UI can render the pool
    immediately and fill prices in as they arrive (a big pending pool takes
    yfinance several seconds).

    The research write-ups are most of the pool's weight, so each candidate
    comes without its ``rationale`` and with ``has_rationale``; the page
    loads one write-up when its card is opened (GET /{candidate_id}).
    ``?full=true`` answers every candidate with its write-up, as
    DiscoveryResponse (what a script that reads ``rationale`` asks for)."""
    discovery.ensure_sectors(db)  # lazy sector backfill so the pool can group
    llm_enabled, llm_ready = llm_providers.llm_status(db)
    pool = discovery.list_candidates(db)
    state = dict(
        web_enabled=llm_providers.web_enabled(db), llm_enabled=llm_enabled, llm_ready=llm_ready
    )
    if full:
        return DiscoveryResponse(candidates=[CandidateOut.model_validate(c) for c in pool], **state)
    return DiscoverySummaryResponse(candidates=[_summary(c) for c in pool], **state)


def _summary(candidate: Candidate) -> CandidateSummaryOut:
    fields = {k: getattr(candidate, k) for k in CandidateSummaryOut.model_fields if k != "has_rationale"}
    # Researched = a write-up with text in it, as the page has always read it.
    return CandidateSummaryOut(**fields, has_rationale=bool(candidate.rationale))


@router.get("/quotes", response_model=DiscoveryQuotesResponse)
def get_candidate_quotes(db: Session = Depends(get_db)):
    """Live quotes for the pending pool: current price + move since discovery
    per candidate id. Slow-ish on a cold cache (one batched market fetch for
    every pending ticker), which is exactly why it's split from the pool GET —
    callers render the pool first and merge these in when they land. Offline,
    quoteless tickers are simply absent."""
    pending = discovery.list_candidates(db, status="new")
    items = []
    if pending:
        quotes = market_data.get_quotes([c.ticker for c in pending])
        for c in pending:
            # quote_state normalizes GBp pence -> GBP, matching how the
            # discovery-time price was stored, so the delta is consistent.
            _, price, _ = quote_state(c.ticker, quotes.get(c.ticker) or {})
            if price:
                items.append(
                    CandidateQuote(
                        id=c.id,
                        ticker=c.ticker,
                        live_price=price,
                        since_discovery_pct=(
                            (price - c.last_price) / c.last_price * 100
                            if c.last_price
                            else None
                        ),
                    )
                )
    return DiscoveryQuotesResponse(quotes=items)


# NOTE: registered after GET /quotes, which must not parse as a candidate id.
@router.get("/{candidate_id}", response_model=CandidateOut)
def get_candidate(candidate_id: int, db: Session = Depends(get_db)):
    """One candidate in full, its research write-up included: what a
    Discovery card loads when it is opened."""
    candidate = db.get(Candidate, candidate_id)
    if candidate is None:
        raise HTTPException(404, "Candidate not found")
    return CandidateOut.model_validate(candidate)


@router.post("/run", response_model=DiscoveryRunResult)
def run_discovery(db: Session = Depends(get_db)):
    """One discovery scan: plan search queries from the gap profile and
    market narrative, search, triage the strongest few NEW names, validate
    each against a live quote, then deep-research each finalist (follow-up
    searches + page fetches + one reasoning pass whose written rationale is
    stored). On-demand only — several LLM calls, web searches and fetches:
    expect minutes."""
    try:
        with llm_gate.busy("a discovery scan"):
            counts = discovery.run(db)
    except llm_gate.GateBusy as exc:  # another LLM task holds the gate
        raise HTTPException(409, str(exc))
    except llm_providers.ProviderError as exc:
        raise HTTPException(503, str(exc))
    return DiscoveryRunResult(**counts)


def _get_pending(db: Session, candidate_id: int) -> Candidate:
    """A candidate that is still awaiting a decision. Resolving is one-way:
    acting on an already-promoted/dismissed row is refused (409) so a direct
    call can't resurrect a dismissed name — the UI only offers the buttons on
    pending rows, but a script can reach any id."""
    candidate = db.get(Candidate, candidate_id)
    if candidate is None:
        raise HTTPException(404, "Candidate not found")
    if candidate.status != "new":
        raise HTTPException(409, f"Candidate already {candidate.status}")
    return candidate


@router.post("/{candidate_id}/promote", response_model=CandidateOut)
def promote_candidate(candidate_id: int, db: Session = Depends(get_db)):
    """Promote a candidate onto the watchlist (its thesis becomes the note);
    from there the normal machinery — targets, sweeps, the moves lens — takes over."""
    candidate = _get_pending(db, candidate_id)
    exists = db.scalar(
        select(WatchlistItem).where(WatchlistItem.ticker == candidate.ticker)
    )
    if exists is None:
        note = f"[discovery] {candidate.thesis}".strip()
        db.add(WatchlistItem(ticker=candidate.ticker, notes=note))
    candidate.status = "promoted"
    candidate.resolved_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(candidate)
    return CandidateOut.model_validate(candidate)


@router.post("/{candidate_id}/dismiss", response_model=CandidateOut)
def dismiss_candidate(
    candidate_id: int,
    req: DismissRequest | None = None,
    db: Session = Depends(get_db),
):
    """Dismiss a candidate, optionally with a why (one of
    discovery.DISMISS_REASONS). The row is kept on purpose: dismissals are
    the memory that stops re-runs and the moves lens from re-pitching a name, and
    the reasons teach future scan planning what to steer away from. The body
    stays optional so reasonless dismissals (and older callers) keep working."""
    candidate = _get_pending(db, candidate_id)
    candidate.status = "dismissed"
    candidate.dismiss_reason = req.reason if req else None
    candidate.resolved_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(candidate)
    return CandidateOut.model_validate(candidate)
