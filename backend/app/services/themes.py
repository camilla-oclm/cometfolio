"""The investor's themes (0033, 2026-11-01): named cross-sector groupings,
each with an optional cap on its share of the book, at most one per ticker.

Sector taxonomy can't see a cross-sector theme — laser/photonics names land
in Technology while defence names land in Industrials — so the investor
names the themes and assigns tickers to them (from the ticker's own row on
the Watchlist or the Portfolio). The Risk page, the Dashboard tile and every
advisor digest measure the same numbers from here. Replaces the single risk
cluster that lived in Settings."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Theme, TickerTheme, WatchlistItem

# Colour slots the frontend's palette provides (THEME_COLORS in format.ts).
PALETTE_SIZE = 8

# The alphabet every ticker setting accepts (core holdings, the old cluster).
_TICKER_RE = re.compile(r"[A-Z0-9.^=-]{1,15}")


def normalize_ticker(raw: str) -> str:
    """Upper-cased and trimmed; ValueError when it isn't a ticker symbol."""
    t = (raw or "").strip().upper()
    if not _TICKER_RE.fullmatch(t):
        raise ValueError(f"{raw!r} isn't a ticker symbol")
    return t


def _members(db: Session) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for row in db.scalars(select(TickerTheme).order_by(TickerTheme.ticker)):
        out.setdefault(row.theme_id, []).append(row.ticker)
    return out


def list_themes(db: Session) -> list[dict[str, Any]]:
    """Every theme with its tickers, by name."""
    members = _members(db)
    themes = sorted(db.scalars(select(Theme)), key=lambda t: t.name.casefold())
    return [
        {
            "id": t.id,
            "name": t.name,
            "cap_pct": t.cap_pct,
            "color": t.color,
            "tickers": members.get(t.id, []),
        }
        for t in themes
    ]


def ticker_map(db: Session) -> dict[str, Theme]:
    """ticker -> its Theme, for every ticker that has one."""
    themes = {t.id: t for t in db.scalars(select(Theme))}
    return {
        row.ticker: themes[row.theme_id]
        for row in db.scalars(select(TickerTheme))
        if row.theme_id in themes
    }


def theme_names(db: Session) -> dict[str, str]:
    """ticker -> theme name (the digest's per-line tag)."""
    return {t: th.name for t, th in ticker_map(db).items()}


def next_color(db: Session) -> int:
    """The least used palette slot (the lowest on a tie), so a new theme
    looks different from the ones already there."""
    used = [t.color for t in db.scalars(select(Theme))]
    return min(range(PALETTE_SIZE), key=lambda c: (used.count(c), c))


def assign(db: Session, ticker: str, theme_id: int | None) -> None:
    """Move `ticker` to `theme_id` (None = no theme). One theme per ticker:
    any previous assignment goes. The caller validates and commits."""
    db.execute(delete(TickerTheme).where(TickerTheme.ticker == ticker))
    if theme_id is not None:
        db.add(TickerTheme(ticker=ticker, theme_id=theme_id))


def delete_theme(db: Session, theme: Theme) -> None:
    """The theme and its assignments (SQLite only cascades with the foreign
    key pragma on, so the members go explicitly). The caller commits."""
    db.execute(delete(TickerTheme).where(TickerTheme.theme_id == theme.id))
    db.delete(theme)


def risk_config(db: Session) -> dict[str, Any] | None:
    """What the risk report measures: every theme with its ticker set, and
    the watched tickers (a member matching nothing held or watched is a
    typo or a delisted symbol, silently counting zero). None when no theme
    exists."""
    themes = list_themes(db)
    if not themes:
        return None
    return {
        "themes": [{**t, "tickers": set(t["tickers"])} for t in themes],
        "watched": set(db.scalars(select(WatchlistItem.ticker))),
    }
