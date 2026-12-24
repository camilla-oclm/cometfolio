from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import LlmRunRequest, OrchestratorStatus
from app.services import llm_gate, llm_providers, news_sweep, orchestrator

router = APIRouter(prefix="/api/orchestrator", tags=["orchestrator"])


@router.post("/run", response_model=OrchestratorStatus)
def start_run(body: LlmRunRequest | None = None):
    """Start the One Button chain (news sweep -> daily brief -> discovery
    scan -> the advisor lenses: review, moves, journal) as a background job,
    and return its status. The brief and lens steps skip themselves — with a
    visible note, zero LLM spend — when nothing material happened since
    their last output. The optional body's ``workers`` (1..8) sets the
    internal width; without it the run uses the full width
    (``news_sweep.WORKERS_MAX``)."""
    workers = body.workers if body else news_sweep.WORKERS_MAX
    try:
        return orchestrator.start(workers=workers)
    except llm_gate.GateBusy as exc:  # a run or another LLM task is in flight
        raise HTTPException(409, str(exc))
    except ValueError as exc:  # defensive only, mirroring the sweep route
        raise HTTPException(422, str(exc))
    except llm_providers.ProviderError as exc:  # integrations not ready
        raise HTTPException(503, str(exc))


@router.get("", response_model=OrchestratorStatus)
def run_status(db: Session = Depends(get_db)):
    """Current chain progress — poll this while a run is in flight. With no
    run in flight, `last_run` carries the persisted outcome of the most
    recent completed run (it survives backend restarts)."""
    snap = orchestrator.snapshot()
    if not snap["running"]:
        snap["last_run"] = orchestrator.stored_last_run(db)
    return snap


@router.post("/stop", response_model=OrchestratorStatus)
def stop_run():
    """Ask a running chain to stop after the current step (an in-flight step
    cannot be aborted, so this can take minutes to land)."""
    orchestrator.request_stop()
    return orchestrator.snapshot()
