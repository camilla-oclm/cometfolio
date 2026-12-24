"""The AI and web-search integrations behind one interface: web search/fetch
(news aggregation, discovery) and chat models (sentiment, deep dives, the
advisor, …).

Everything runs on the owner's own Claude subscription through the Claude
Code CLI (``claude_cli``); news search and article fetching use free news
feeds and plain page fetching (``news_sources``) — no key, no AI. (Until
2026-11 an Ollama cloud provider sat beside Claude; it was removed when the
app moved to Claude for good.)

Two switches on the Settings page gate it: ``news_web_enabled`` (search and
fetch) and ``llm_enabled`` (every model call). A model call also needs the
Claude Code CLI installed on this machine. Callers go through this module so
tests can stub ``chat`` / ``web_search`` / ``web_fetch`` in one place.
"""
import json
import logging
import re
from dataclasses import dataclass
from typing import Callable

from sqlalchemy.orm import Session

from app.routers.settings import get_setting, truthy

log = logging.getLogger(__name__)

# Floor for every model call: an advisor lens took 120 s on Sonnet and 188 s
# on Opus at high effort (2026-11-13), so no call gets less than this.
MIN_TIMEOUT_SECONDS = 600.0

# Appended to a free-text answer that stopped because it hit the token budget.
# The reasoning shares this budget, so a deep pass over a big digest can
# exhaust it before finishing — without a marker the cut-off report/brief
# would be stored and read as if complete.
TRUNCATION_MARKER = (
    "\n\n_[output truncated: the model reached its token budget before "
    "finishing. Raise the budget or narrow the request, then regenerate.]_"
)


class ProviderError(Exception):
    """Integration failure with a message safe to show in the UI."""


class TransportError(ProviderError):
    """The call never got an answer — a timeout, a dropped connection, or a
    server error on the other side — as opposed to a definite refusal. A
    ProviderError subclass, so every existing handler keeps treating it as a
    plain failure; callers that can afford one cheaper retry (discovery and
    the deep dive, via ``chat_degrading``) catch it specifically. Never
    retried here: the attempt already cost its full timeout, and only the
    caller knows what a second one is worth.
    """


class RateLimitError(ProviderError):
    """Rate-limited or out of allowance: a Claude plan limit, the sweep's own
    usage guard, or an HTTP 429 from a news site.

    A ProviderError subclass, so every existing handler keeps treating it as a
    plain failure; callers that want to back off and resume (the news sweep)
    catch it specifically. `retry_after` is the suggested wait in seconds,
    when one is known (e.g. until the plan meter resets).
    """

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def parse_json_object(text: str) -> dict | None:
    """Best-effort object parse of a model answer: strips code fences and
    surrounding prose, returns the outermost JSON object or None. Shared by
    every pipeline that asks for raw-JSON answers (discovery, the advice
    scorecard) — models decorate JSON despite instructions, so parse
    defensively in one place."""
    cleaned = re.sub(r"```[a-z]*", "", text).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def web_enabled(db: Session) -> bool:
    """The News web search switch (search + article fetch; no key needed)."""
    return truthy(get_setting(db, "news_web_enabled"))


def llm_status(db: Session) -> tuple[bool, bool]:
    """(enabled, ready) for the AI features: the Settings switch, and whether
    the Claude Code CLI is installed on this machine."""
    from app.services import claude_cli

    return truthy(get_setting(db, "llm_enabled")), claude_cli.available()


def require_llm(db: Session) -> None:
    """Raise a user-facing ProviderError unless the AI features are usable
    (switched on AND Claude Code installed). Callers run it up front so a
    pipeline fails with the friendly message before any heavy work."""
    enabled, ready = llm_status(db)
    if not enabled:
        raise ProviderError("AI analysis is disabled — enable it on the Settings page.")
    if not ready:
        raise ProviderError(
            "Claude Code isn't installed on this machine — install it and sign in "
            "with your Claude plan."
        )


def _require_web(db: Session) -> None:
    if not web_enabled(db):
        raise ProviderError("News web search is disabled — enable it on the Settings page.")


def web_search(
    db: Session, query: str, max_results: int = 5, name: str | None = None
) -> list[dict]:
    """Top news results for a query: [{title, url, content, published}, ...]
    from the free feeds. ``name`` — the company name — lets them also search
    Yahoo Finance, which matches names, not sentences."""
    from app.services import news_sources

    _require_web(db)
    return news_sources.search(query, max_results=max_results, name=name)


def web_fetch(db: Session, url: str) -> dict:
    """Full page content for a URL: {title, content, links}."""
    from app.services import news_sources

    _require_web(db)
    return news_sources.fetch(url)


def check_budget(db: Session) -> None:
    """Raise RateLimitError when the Claude plan's meters are at or above the
    Settings thresholds, or can't be read while the Settings switch to pause
    on unreadable meters is on (bulk news work calls this before spending)."""
    from app.services import claude_cli

    def pct(key: str) -> int:
        try:
            return int(get_setting(db, key).strip())
        except ValueError:
            return 0

    claude_cli.check_budget(
        pct("claude_guard_session_pct"),
        pct("claude_guard_week_pct"),
        pause_unreadable=truthy(get_setting(db, "claude_guard_pause_unreadable")),
    )


@dataclass
class ChatResult:
    """One completion: the answer text plus the two facts a caller needs to
    judge whether it is usable — why generation stopped (``done_reason``:
    "stop", or "length" when it ran past the output cap) and how much
    reasoning went in. ``chat`` flattens this to a string for the free-text
    callers; structured callers that must tell a truncated or empty answer
    from "nothing to report" read the fields (the scorecard extractor stamped
    six reports as "nothing committed" on truncated prose before it could —
    2026-09-06 review)."""

    content: str
    done_reason: str | None = None
    thinking_chars: int = 0

    @property
    def truncated(self) -> bool:
        return self.done_reason == "length"


def chat_full(
    db: Session,
    model: str,
    system: str,
    user: str,
    schema: dict | None = None,
    max_tokens: int = 600,
    think: bool | str | None = None,
    timeout: float = MIN_TIMEOUT_SECONDS,
) -> ChatResult:
    """``chat`` with the response facts kept: the answer plus ``done_reason``
    and the reasoning length. Never appends the truncation marker — the
    caller sees ``truncated`` and decides. The reasoning level maps to the
    CLI's --effort and the budget to its output cap (see claude_cli)."""
    from app.services import claude_cli

    require_llm(db)  # the switch + installed checks, friendly errors
    return claude_cli.chat(
        model, system, user, schema=schema, think=think,
        max_tokens=max_tokens, timeout=max(timeout, MIN_TIMEOUT_SECONDS),
    )


def chat(
    db: Session,
    model: str,
    system: str,
    user: str,
    schema: dict | None = None,
    max_tokens: int = 600,
    think: bool | str | None = None,
    timeout: float = MIN_TIMEOUT_SECONDS,
) -> str:
    """One-shot completion; returns the answer text. `schema` requests
    structured output (callers still parse defensively, or use ``chat_full``
    and read ``done_reason``). `think` is the reasoning level ("low" … "max",
    or a boolean)."""
    result = chat_full(
        db,
        model,
        system,
        user,
        schema=schema,
        max_tokens=max_tokens,
        think=think,
        timeout=timeout,
    )
    content = result.content
    # Structured (schema) output would be corrupted by an appended marker and
    # its callers already parse defensively; only annotate free-text answers.
    if result.truncated and content and schema is None:
        content += TRUNCATION_MARKER
    return content


def cheaper_think(think: bool | str | None) -> bool | str | None:
    """The reasoning level a degraded retry runs at: an effort level drops to
    "low", boolean thinking switches off, None (model default) stays None."""
    if isinstance(think, str):
        return "low"
    return False if think else None


def chat_degrading(
    db: Session,
    model: str,
    think: bool | str | None,
    system: str,
    user: str,
    *,
    usable: Callable[[str], bool],
    label: str,
    schema: dict | None = None,
    max_tokens: int = 600,
    timeout: float = MIN_TIMEOUT_SECONDS,
) -> str | None:
    """``chat`` with a single DEGRADED retry — the advisor's empty-answer
    pattern generalised, shared by discovery and the news deep dive.

    Attempt one runs at the configured reasoning level. When it times out
    (TransportError) or answers something the caller cannot use (`usable`
    false: typically the reasoning ate the whole output budget before an
    answer), the retry runs at the cheap level — a fast, shallow answer beats
    a lost report, and an identical call would die on the same wall. Any
    other ProviderError (a plan limit, not signed in) is not latency and
    propagates at once. Returns the first usable answer, or None when both
    attempts answered unusably; a second timeout raises.
    """
    levels = (think, cheaper_think(think))
    for attempt, level in enumerate(levels, 1):
        last = attempt == len(levels)
        try:
            answer = chat(
                db,
                model,
                system,
                user,
                schema=schema,
                max_tokens=max_tokens,
                think=level,
                timeout=timeout,
            )
        except TransportError as exc:
            if last:
                raise
            log.warning(
                "%s: call failed at think=%s (%s) — retrying at think=%s",
                label, level, exc, levels[-1],
            )
            continue
        if usable(answer):
            return answer
        if last:
            log.warning("%s: nothing usable twice: %r", label, answer[:200])
            return None
        log.warning(
            "%s: nothing usable at think=%s — retrying at think=%s: %r",
            label, level, levels[-1], answer[:200],
        )
    return None
