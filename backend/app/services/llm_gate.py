"""A global single-flight gate for everything that spends the Claude plan.

Only ONE LLM pipeline may run at any time, app-wide. Each pipeline is
internally sequential by default (the sweep walks tickers one by one,
discovery loops its queries, an advisor lens is a single chat call, the One
Button chains steps in one thread); a run may opt into an internal width
(workers ≤ 8; the sweep and the One Button default to it) but that width
lives INSIDE the single gate holder — never as concurrent pipelines.
Every quota-spending entry point holds this gate for its whole duration, and
an overlapping trigger is refused (the routers map the refusal to HTTP 409)
rather than queued — the caller is a human (or a script) who should decide
whether to wait.

In-memory like the sweep status: single local user, one uvicorn worker; a
backend restart clears it.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

_lock = threading.Lock()
_owner: str | None = None


class GateBusy(RuntimeError):
    """Raised when the single-flight gate is already held (or a pipeline is
    already running). Subclasses RuntimeError for backward compatibility, but
    lets routers map *only* gate contention to HTTP 409 — an unrelated
    RuntimeError from the gated work is a real error (500), not "try again"."""


def current() -> str | None:
    """The label of the task holding the gate, or None when idle."""
    with _lock:
        return _owner


def acquire(owner: str) -> None:
    """Take the gate, or raise RuntimeError naming the current holder.

    ``owner`` is a human-readable label ("a news sweep") — it appears in the
    refusal message shown to whoever collides with the running task.
    """
    global _owner
    with _lock:
        if _owner is None:
            _owner = owner
            return
        holder = _owner
    raise GateBusy(
        f"Another LLM task is running ({holder}) — "
        "wait for it to finish or stop it first."
    )


def release(owner: str) -> None:
    """Release the gate if ``owner`` holds it (a stale releaser is a no-op)."""
    global _owner
    with _lock:
        if _owner == owner:
            _owner = None


@contextmanager
def busy(owner: str):
    """Hold the gate around a synchronous LLM task."""
    acquire(owner)
    try:
        yield
    finally:
        release(owner)
