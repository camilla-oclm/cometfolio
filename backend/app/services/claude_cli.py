"""Claude Code (the owner's Claude subscription) as the LLM backend.

Every call runs the official, unmodified ``claude`` CLI headless,
``claude -p``, on the owner's own machine, signed in by the owner with their
own Claude plan. The app offers no sign-in of its own, and the login token is
never read, copied or sent anywhere by it. Anthropic's terms let an end user
sign in to the unmodified Claude Code with their own subscription; they do not
say whether an app may call it like this, so the feature can change or go away
(the README and the Settings card say so too). An ANTHROPIC_API_KEY in the
environment is stripped, so a call can never bill an API account by surprise.
Usage draws from the same 5-hour and weekly limits as the owner's own Claude
Code sessions, so the news sweep consults ``/usage`` first (``check_budget``)
and stands down before the owner runs out.

Each call is one-shot and stateless:

- ``--safe-mode``: no CLAUDE.md, skills, hooks, plugins or MCP servers — the
  machine's own Claude setup never leaks into a
  prompt or a bill;
- ``--tools ""``: no tools, so the model only reads the prompt it is given;
- ``--no-session-persistence``: no transcript (the digests hold real
  financial data) is written under ~/.claude;
- ``--system-prompt``: replaces Claude Code's own system prompt;
- ``--json-schema``: structured output, validated by the CLI;
- ``DISABLE_PROMPT_CACHING=1``: a one-shot prompt is never reused, and the
  cache write costs 2x the input price (measured 2026-11-10: -35..45%).

The user prompt travels on stdin (digests run to ~100k characters). Calls
are capped at ``MAX_PARALLEL`` concurrent processes app-wide (one ``claude``
process peaks at ~265 MB on a Raspberry Pi 5).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.llm_providers import (
    ChatResult,
    ProviderError,
    RateLimitError,
    TransportError,
)

log = logging.getLogger(__name__)
# The app configures no logging, so INFO records would vanish; the one line
# per call (model, tokens, API-equivalent cost) is how a trial is metered
# from the journal, so this module keeps its own stderr handler.
if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

# The selectable models, newest family first in capability order. Full IDs
# (not the CLI's "sonnet"/"opus" aliases) so every stored report names the
# exact model that wrote it. When a new version ships, change it here and move
# the saved picks in a migration (see 0042): a pick that is no longer offered
# falls back to the scope's default, which may be a smaller model.
MODELS = ["claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6"]
EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"]
# Per feature scope: News (sentiment, deep dive, sweep, brief, discovery,
# transcripts, call extraction) runs often and cheap; the Advisor lenses run
# a few times a day; Ask is rare, so it can afford the deepest model.
DEFAULTS: dict[str, tuple[str, str]] = {
    "news": ("claude-haiku-5-5", "medium"),
    "advisor": ("claude-sonnet-5-6", "high"),
    "ask": ("claude-opus-5-6", "high"),
}
DEFAULT_EFFORT = "high"

MAX_PARALLEL = 8  # the sweep's widest worker pool (news_sweep.WORKERS_MAX)
# Output cap floor: Claude counts thinking as output, and a call that runs
# past CLAUDE_CODE_MAX_OUTPUT_TOKENS fails outright (no partial answer), so
# the callers' small budgets (the brief's 2,500) would fail at any effort.
# The caller's budget still applies above this floor.
MIN_OUTPUT_TOKENS = 16_000
USAGE_TTL_SECONDS = 300.0
# The sweep's guard reads the meters fresher than the Settings card does: 8
# tickers in flight can move the 5-hour meter several points a minute.
GUARD_TTL_SECONDS = 60.0
STATUS_TTL_SECONDS = 60.0

_slots = threading.BoundedSemaphore(MAX_PARALLEL)
_lock = threading.Lock()
# One /usage read at a time: when the cache expires mid-sweep, the other
# workers wait for that read instead of each starting a CLI of their own.
_usage_refresh = threading.Lock()
_usage_cache: tuple[float, dict | None] | None = None
_status_cache: tuple[float, dict] | None = None
# Today's calls and API-equivalent cost, for the Settings card during the
# trial (in memory: a restart starts the count again).
_meter: dict = {"date": None, "calls": 0, "cost_usd": 0.0, "by_model": {}}

# Environment the CLI must not inherit: an API key would bill the API
# instead of the plan, and the CLAUDECODE markers (set when the dev server
# was started from a Claude Code session) describe a parent session that
# has nothing to do with this one.
_STRIPPED_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SSE_PORT",
)


def binary() -> str | None:
    """Path to the ``claude`` CLI: $PORTFOLIO_CLAUDE_BIN, then PATH, then the
    native installer's ~/.local/bin (a systemd user service's PATH often
    lacks it)."""
    configured = os.environ.get("PORTFOLIO_CLAUDE_BIN", "").strip()
    if configured:
        return configured if os.access(configured, os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "claude"
    return str(fallback) if os.access(fallback, os.X_OK) else None


def available() -> bool:
    return binary() is not None


def _workdir() -> str:
    path = Path(tempfile.gettempdir()) / "portfolio-claude"
    path.mkdir(mode=0o700, exist_ok=True)
    return str(path)


def _env(max_tokens: int | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
    env["DISABLE_PROMPT_CACHING"] = "1"
    if max_tokens is not None:
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max(max_tokens, MIN_OUTPUT_TOKENS))
    return env


def effort_for(think: bool | str | None) -> str | None:
    """The CLI's --effort for the app's reasoning value: an effort level
    passes through, boolean thinking maps to high/low ("off" has no Claude
    equivalent — low is the shallowest), None keeps the model's default."""
    if think is None:
        return None
    if think is True:
        return "high"
    if think is False or think == "off":
        return "low"
    return think if think in EFFORT_LEVELS else DEFAULT_EFFORT


def _snippet(text: str, limit: int = 200) -> str:
    text = " ".join((text or "").split())
    return text[:limit] + "…" if len(text) > limit else text


def _result_message(stdout: str) -> dict:
    """The final ``result`` message of ``--output-format json``: a list of
    every message in this CLI version, a single object in older ones."""
    try:
        data = json.loads(stdout)
    except ValueError as exc:
        raise ProviderError(
            "Claude Code returned an unreadable response"
            + (f": {_snippet(stdout)}" if stdout.strip() else ".")
        ) from exc
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        results = [m for m in data if isinstance(m, dict) and m.get("type") == "result"]
        if results:
            return results[-1]
    raise ProviderError("Claude Code returned no result.")


# "your … limit" covers what the CLI prints for a plan ("your session limit",
# "your Opus weekly limit"); a size limit of one request is not one.
_LIMIT_RE = re.compile(
    r"usage limit|limit reached|rate.?limit|out of (?:extra )?usage|"
    r"\byour (?:(?!context|output|input|token|character|file|size|max)[\w'’.-]+ ){0,4}limit\b",
    re.IGNORECASE,
)
_AUTH_RE = re.compile(
    r"not logged in|please run /login|/login|invalid api key|authentication|oauth token|"
    r"credentials? (?:expired|invalid)",
    re.IGNORECASE,
)
_OVER_BUDGET_RE = re.compile(r"exceeded the \d+ output token maximum", re.IGNORECASE)


def _error_for(result: dict) -> ProviderError | None:
    """The exception an error result maps to, or None for an over-budget
    answer (reported as a truncated, empty ChatResult — the callers'
    degraded-retry path already handles that)."""
    text = str(result.get("result") or "")
    status = result.get("api_error_status")
    if _OVER_BUDGET_RE.search(text):
        return None
    if status == 429 or _LIMIT_RE.search(text):
        return RateLimitError(
            "Claude usage limit reached — " + _snippet(text, 160),
            retry_after=seconds_until(parse_reset(text)),
        )
    if status in (401, 403) or _AUTH_RE.search(text):
        return ProviderError(
            "Claude Code isn't signed in on this machine — run `claude` and "
            "/login (or `claude setup-token`), then try again."
        )
    if isinstance(status, int) and status >= 500:
        return TransportError(f"Claude's API answered HTTP {status} — try again later.")
    return ProviderError(f"Claude Code failed: {_snippet(text) or 'no detail given'}")


def _record(model: str, cost: float) -> None:
    with _lock:
        today = date.today().isoformat()
        if _meter["date"] != today:
            _meter.update(date=today, calls=0, cost_usd=0.0, by_model={})
        _meter["calls"] += 1
        _meter["cost_usd"] += cost
        _meter["by_model"][model] = _meter["by_model"].get(model, 0) + 1


def meter() -> dict:
    """Today's calls and their API-equivalent cost (what the same tokens
    would cost on the API — the plan itself charges nothing per call)."""
    with _lock:
        if _meter["date"] != date.today().isoformat():
            return {"date": date.today().isoformat(), "calls": 0, "cost_usd": 0.0, "by_model": {}}
        return {**_meter, "by_model": dict(_meter["by_model"])}


def chat(
    model: str,
    system: str,
    user: str,
    *,
    schema: dict | None = None,
    think: bool | str | None = None,
    max_tokens: int | None = None,
    timeout: float = 600.0,
) -> ChatResult:
    """One completion through ``claude -p``. Returns the answer (a schema
    call's validated object re-serialized as JSON, so every caller's
    ``parse_json_object`` keeps working) with ``done_reason`` "stop", or
    "length" with empty content when the answer ran past the output cap.
    Raises RateLimitError on a plan limit, TransportError on a timeout or a
    server error, ProviderError otherwise."""
    exe = binary()
    if exe is None:
        raise ProviderError(
            "Claude Code isn't installed on this machine — install it and sign in "
            "with your Claude plan."
        )
    cmd = [
        exe, "-p", "--safe-mode", "--no-session-persistence",
        "--output-format", "json", "--model", model, "--tools", "",
        "--system-prompt", system,
    ]
    effort = effort_for(think)
    if effort:
        cmd += ["--effort", effort]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema)]
    started = time.monotonic()
    with _slots:
        try:
            proc = subprocess.run(
                cmd,
                input=user,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=_workdir(),
                env=_env(max_tokens),
            )
        except subprocess.TimeoutExpired as exc:
            log.warning("claude %s timed out after %.0fs", model, timeout)
            raise TransportError(
                f"Claude Code took longer than {int(timeout)}s — try again, or "
                "pick a lower reasoning level."
            ) from exc
        except OSError as exc:
            raise ProviderError(f"Could not start Claude Code ({type(exc).__name__}).") from exc
    if not proc.stdout.strip():
        raise ProviderError(
            f"Claude Code exited with code {proc.returncode}"
            + (f": {_snippet(proc.stderr)}" if proc.stderr.strip() else ".")
        )
    result = _result_message(proc.stdout)
    cost = float(result.get("total_cost_usd") or 0.0)
    usage = next(iter((result.get("modelUsage") or {}).values()), {}) or {}
    thinking = int(usage.get("thinkingTokens") or 0)
    _record(model, cost)
    log.info(
        "claude %s effort=%s: %.1fs, in=%s out=%s thinking=%s, API-equivalent $%.4f",
        model, effort, time.monotonic() - started, usage.get("inputTokens"),
        usage.get("outputTokens"), thinking, cost,
    )
    if result.get("is_error"):
        error = _error_for(result)
        if error is not None:
            raise error
        log.warning("claude %s ran past the %s-token output cap", model, max_tokens)
        return ChatResult(content="", done_reason="length", thinking_chars=thinking * 4)
    if schema is not None and result.get("structured_output") is not None:
        content = json.dumps(result["structured_output"])
    else:
        content = str(result.get("result") or "")
    # Thinking is reported in tokens; ~4 characters a token keeps the field's
    # meaning (how much reasoning went in) for the logs that read it.
    return ChatResult(content=content, done_reason="stop", thinking_chars=thinking * 4)


# ---------- plan usage (/usage) ----------

# "5% used · 59m of 5h · resets Dec 22, 1:20pm (…)": whatever stands between the
# percentage and the reset is skipped, on the same line only.
_SESSION_RE = re.compile(r"Current session:\s*(\d+)% used(?:.*?·\s*resets\s+(.+))?")
_WEEK_RE = re.compile(r"Current week \(all models\):\s*(\d+)% used(?:.*?·\s*resets\s+(.+))?")
_RESET_RE = re.compile(
    r"(?:(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2}),?\s+)?"
    r"(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ampm>am|pm)"
    r"(?:\s*\((?P<tz>[^)]+)\))?",
    re.IGNORECASE,
)
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def parse_reset(text: str, now: datetime | None = None) -> datetime | None:
    """When a limit resets, from the CLI's wording — "resets Nov 13, 8:20pm
    (Europe/Paris)", "resets 5pm (Europe/Paris)" — as an aware UTC
    datetime, or None when the text names no time."""
    m = _RESET_RE.search(text or "")
    if not m:
        return None
    try:
        tz = ZoneInfo(m["tz"].strip()) if m["tz"] else datetime.now().astimezone().tzinfo
    except (KeyError, ValueError):
        tz = timezone.utc
    now_local = (now or datetime.now(timezone.utc)).astimezone(tz)
    hour = int(m["hour"]) % 12 + (12 if m["ampm"].lower() == "pm" else 0)
    minute = int(m["min"] or 0)
    if m["mon"]:
        month = _MONTHS.get(m["mon"].title())
        if month is None:
            return None
        try:
            when = now_local.replace(month=month, day=int(m["day"]), hour=hour,
                                     minute=minute, second=0, microsecond=0)
            if when < now_local - timedelta(days=1):  # "Jan 2" read on Dec 30
                when = when.replace(year=when.year + 1)
        except ValueError:  # a date no calendar has
            return None
    else:
        when = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if when < now_local:
            when += timedelta(days=1)
    return when.astimezone(timezone.utc)


def seconds_until(when: datetime | None, default: float = 3600.0) -> float:
    if when is None:
        return default
    return max(60.0, (when - datetime.now(timezone.utc)).total_seconds())


def parse_usage(text: str) -> dict | None:
    """The plan meters from ``claude -p /usage`` output, or None when the
    output has no session line (a different CLI wording, or an API-key
    login, which has no plan limits)."""
    session = _SESSION_RE.search(text or "")
    if not session:
        return None
    week = _WEEK_RE.search(text)
    s_reset = parse_reset(session[2] or "")
    w_reset = parse_reset(week[2] or "") if week else None
    return {
        "session_pct": int(session[1]),
        "session_resets_at": s_reset.isoformat() if s_reset else None,
        "week_pct": int(week[1]) if week else None,
        "week_resets_at": w_reset.isoformat() if w_reset else None,
    }


def read_usage(max_age: float = USAGE_TTL_SECONDS) -> dict | None:
    """The plan meters, cached ``max_age`` seconds. None when they can't be
    read — the caller decides what an unknown meter means. Costs no model
    tokens: /usage is a local command."""
    global _usage_cache

    def cached() -> tuple[bool, dict | None]:
        with _lock:
            if _usage_cache and time.monotonic() - _usage_cache[0] < max_age:
                return True, _usage_cache[1]
        return False, None

    hit, usage = cached()
    if hit:
        return usage
    with _usage_refresh:
        hit, usage = cached()  # another worker may have just read them
        if hit:
            return usage
        exe = binary()
        if exe:
            try:
                proc = subprocess.run(
                    [exe, "-p", "/usage", "--safe-mode", "--no-session-persistence"],
                    capture_output=True, text=True, timeout=60, cwd=_workdir(), env=_env(),
                )
                usage = parse_usage(proc.stdout)
            except (subprocess.TimeoutExpired, OSError) as exc:
                log.warning("claude /usage failed: %s", type(exc).__name__)
        if usage is None:
            log.warning("claude /usage: could not read the plan meters")
        with _lock:
            _usage_cache = (time.monotonic(), usage)
    return usage


# What ``status()["plan_meters"]`` says about the 5-hour and weekly meters.
METERS_READABLE = "readable"
# Installed, signed in on a plan, and /usage gave nothing this parser reads
# (a CLI update changed its wording, or the read failed): the guard is blind.
METERS_UNREADABLE = "unreadable"
# Not installed, not signed in, or a login with no plan meters (an API key,
# a cloud provider): there is nothing to read, so nothing to warn about.
METERS_NOT_APPLICABLE = "not_applicable"
# Auth methods that have no plan meters. Anything else signed in counts as
# a plan even without a plan name, so an unknown login warns rather than
# passing silently as "not applicable".
_NO_PLAN_AUTH = re.compile(r"api[ _-]?key|bedrock|vertex|foundry", re.IGNORECASE)
# The sweep's pause for unreadable meters: longer than its give-up window
# (news_sweep.THROTTLE_GIVE_UP_SECONDS), so the run pauses at once with the
# reason instead of backing off for nothing; a re-run reads the meters again.
UNREADABLE_RETRY_SECONDS = 3600.0
UNREADABLE_PAUSE_MESSAGE = (
    "Claude's plan meters can't be read (`claude /usage` answered something this app "
    "does not understand, often after a CLI update), so news work paused: \"Pause the "
    "sweep when the meters can't be read\" is on in Settings → AI (Claude Code). Switch "
    "it off there to run without the guard, or re-run once the meters read again."
)


def _on_plan(info: dict) -> bool:
    """Signed in with a Claude plan, the only login whose meters /usage reads."""
    if not (info.get("installed") and info.get("logged_in")):
        return False
    return bool(info.get("plan")) or not _NO_PLAN_AUTH.search(info.get("auth_method") or "")


def meters_state(info: dict, usage: dict | None) -> str:
    """METERS_READABLE / METERS_UNREADABLE / METERS_NOT_APPLICABLE for the
    CLI facts in ``info`` (installed, logged_in, plan, auth_method) and the
    meters read (None when unreadable)."""
    if not _on_plan(info):
        return METERS_NOT_APPLICABLE
    return METERS_READABLE if usage is not None else METERS_UNREADABLE


def check_budget(session_limit: int, week_limit: int, pause_unreadable: bool = False) -> None:
    """Stand down before the owner's plan runs out: raise RateLimitError
    (retry_after = until the meter resets) when the 5-hour meter is at or
    above ``session_limit`` % or the weekly one at or above ``week_limit`` %.
    A limit of 0 or 100+ is off. An unreadable meter blocks only with
    ``pause_unreadable`` (the Settings switch, off by default) and only on a
    plan login: then RateLimitError says why and where to switch it off.
    Without it the sweep runs unguarded (the CLI's own limit error still
    stops a call that really is out) and the Settings card and the One
    Button panel say the guard is off. The meters are read at most
    ``GUARD_TTL_SECONDS`` old."""
    usage = read_usage(max_age=GUARD_TTL_SECONDS)
    if usage is None:
        # The CLI facts are only needed (and only started for) this case.
        if pause_unreadable and meters_state(_cli_info(), None) == METERS_UNREADABLE:
            raise RateLimitError(UNREADABLE_PAUSE_MESSAGE, retry_after=UNREADABLE_RETRY_SECONDS)
        return
    checks = (
        ("5-hour", usage["session_pct"], session_limit, usage["session_resets_at"]),
        ("weekly", usage["week_pct"], week_limit, usage["week_resets_at"]),
    )
    for label, pct, limit, resets in checks:
        if pct is None or not 0 < limit < 100 or pct < limit:
            continue
        when = datetime.fromisoformat(resets) if resets else None
        at = f" (resets {when.astimezone():%a %H:%M})" if when else ""
        raise RateLimitError(
            f"Claude {label} usage is at {pct}% — at or above the {limit}% set on the "
            f"Settings page, so news work paused to leave room for your own use{at}. "
            "Re-run later to resume where it left off.",
            retry_after=seconds_until(when),
        )


# ---------- status for the Settings card ----------


def status(include_usage: bool = True) -> dict:
    """Installed / version / signed in / plan, plus the plan meters, whether
    they could be read (``plan_meters``: "readable", "unreadable" or
    "not_applicable", see meters_state; None when ``include_usage`` is off
    and nothing was read) and today's metered calls. Cached briefly: each
    piece is a CLI start."""
    out = _cli_info()
    out["usage"] = read_usage() if include_usage and out["installed"] and out["logged_in"] else None
    out["plan_meters"] = meters_state(out, out["usage"]) if include_usage else None
    out["today"] = meter()
    return out


def _cli_info() -> dict:
    """Installed / version / signed in / plan / auth method, cached
    ``STATUS_TTL_SECONDS``: each piece is a CLI start."""
    global _status_cache
    with _lock:
        cached = _status_cache
    if cached and time.monotonic() - cached[0] < STATUS_TTL_SECONDS:
        out = dict(cached[1])
    else:
        exe = binary()
        out = {"installed": exe is not None, "version": None, "logged_in": False,
               "plan": None, "auth_method": None}
        if exe:
            try:
                ver = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                     timeout=30, env=_env())
                out["version"] = ver.stdout.strip().split(" ")[0] or None
                auth = subprocess.run([exe, "auth", "status"], capture_output=True,
                                      text=True, timeout=30, env=_env())
                data = json.loads(auth.stdout or "{}")
                # Only these fields leave: the account's email and org stay put.
                out["logged_in"] = bool(data.get("loggedIn"))
                out["plan"] = data.get("subscriptionType") or data.get("planTier")
                out["auth_method"] = data.get("authMethod")
            except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
                log.warning("claude status check failed: %s", type(exc).__name__)
        with _lock:
            _status_cache = (time.monotonic(), dict(out))
    return out
