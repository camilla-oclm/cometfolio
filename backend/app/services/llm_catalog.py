"""Models for the AI features, picked per feature scope on the Settings page.

The selectable models are the fixed Claude set (``claude_cli.MODELS``) and
the reasoning levels are the Claude Code CLI's --effort levels. Each scope
stores its pick under ``<scope>_model`` / ``<scope>_think``:

- "news": sentiment, deep dive, the sweep, the brief, discovery, transcripts;
- "advisor": the advisor lenses;
- "ask": Ask the advisor.

An unset (or no longer offered) pick falls back to the scope's default in
``claude_cli.DEFAULTS``, so a settings edit can never break the AI buttons.
"""
from sqlalchemy.orm import Session

SCOPES = ("news", "advisor", "ask")


def _cli():
    # Lazy: routers.settings imports this module, and claude_cli imports
    # llm_providers, which imports routers.settings — a top-level import here
    # would close that cycle.
    from app.services import claude_cli

    return claude_cli


def available_models() -> list[str]:
    """The models the Settings dropdowns offer."""
    return list(_cli().MODELS)


def think_levels() -> list[str]:
    """The reasoning (effort) levels every model offers."""
    return list(_cli().EFFORT_LEVELS)


def _default(scope: str) -> tuple[str, str]:
    defaults = _cli().DEFAULTS
    return defaults.get(scope, defaults["advisor"])


def _stored(db: Session, key: str) -> str:
    # Lazy import avoids the routers.settings <-> llm_catalog import cycle.
    from app.routers.settings import get_setting

    return get_setting(db, key).strip()


def setting_key(scope: str, kind: str) -> str:
    """Where a feature's choice is stored: "news_model", "advisor_think", …
    (``kind`` is "model" or "think")."""
    return f"{scope}_{kind}"


def resolve_model(db: Session, scope: str) -> str:
    """The model for a feature scope: its stored pick, or the scope default
    when unset or no longer offered."""
    model = _stored(db, setting_key(scope, "model"))
    return model if model in _cli().MODELS else _default(scope)[0]


def resolve_think(db: Session, scope: str) -> str:
    """The reasoning level for a feature scope, same fallback."""
    level = _stored(db, setting_key(scope, "think"))
    return level if level in _cli().EFFORT_LEVELS else _default(scope)[1]


def model_config(db: Session, scope: str) -> tuple[str, str]:
    """(model, reasoning level) for a feature scope — what a chat call needs."""
    return resolve_model(db, scope), resolve_think(db, scope)
