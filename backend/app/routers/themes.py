"""The investor's themes (0033): named cross-sector groupings with an
optional cap, one theme per ticker. The Settings page lists and edits them;
the Watchlist and Portfolio rows assign a ticker with PUT /assign."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Theme, TickerTheme
from app.schemas import ThemeAssign, ThemeCreate, ThemeOut, ThemeUpdate
from app.services import themes as themes_service

router = APIRouter(prefix="/api/themes", tags=["themes"])


def _out(db: Session, theme: Theme) -> dict[str, Any]:
    tickers = list(
        db.scalars(
            select(TickerTheme.ticker)
            .where(TickerTheme.theme_id == theme.id)
            .order_by(TickerTheme.ticker)
        )
    )
    return {
        "id": theme.id,
        "name": theme.name,
        "cap_pct": theme.cap_pct,
        "color": theme.color,
        "tickers": tickers,
    }


def _clean_name(db: Session, raw: str, own_id: int | None = None) -> str:
    """Trimmed and unique ignoring case ("Defence" and "defence" would be
    two chips that read as one)."""
    name = " ".join(raw.split())
    if not name:
        raise HTTPException(422, "A theme needs a name")
    for other in db.scalars(select(Theme)):
        if other.id != own_id and other.name.casefold() == name.casefold():
            raise HTTPException(409, f"A theme called {other.name!r} already exists")
    return name


def _ticker(raw: str) -> str:
    try:
        return themes_service.normalize_ticker(raw)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


def _theme_or_404(db: Session, theme_id: int) -> Theme:
    theme = db.get(Theme, theme_id)
    if theme is None:
        raise HTTPException(404, "Theme not found")
    return theme


@router.get("", response_model=list[ThemeOut])
def list_themes(db: Session = Depends(get_db)):
    return themes_service.list_themes(db)


@router.post("", response_model=ThemeOut, status_code=201)
def create_theme(payload: ThemeCreate, db: Session = Depends(get_db)):
    name = _clean_name(db, payload.name)
    tickers = list(dict.fromkeys(_ticker(t) for t in payload.tickers))
    theme = Theme(name=name, cap_pct=payload.cap_pct, color=themes_service.next_color(db))
    db.add(theme)
    db.flush()
    for t in tickers:
        themes_service.assign(db, t, theme.id)
    db.commit()
    db.refresh(theme)
    return _out(db, theme)


@router.patch("/{theme_id}", response_model=ThemeOut)
def update_theme(theme_id: int, payload: ThemeUpdate, db: Session = Depends(get_db)):
    theme = _theme_or_404(db, theme_id)
    if payload.name is not None:
        theme.name = _clean_name(db, payload.name, own_id=theme.id)
    if "cap_pct" in payload.model_fields_set:
        theme.cap_pct = payload.cap_pct
    db.commit()
    db.refresh(theme)
    return _out(db, theme)


@router.delete("/{theme_id}", status_code=204)
def delete_theme(theme_id: int, db: Session = Depends(get_db)):
    """The theme goes and its tickers are left without one (never moved
    into another theme)."""
    themes_service.delete_theme(db, _theme_or_404(db, theme_id))
    db.commit()


@router.put("/assign")
def assign_theme(payload: ThemeAssign, db: Session = Depends(get_db)) -> dict[str, Any]:
    """One theme per ticker: assigning moves it out of any other theme;
    theme_id null takes it out of every theme."""
    ticker = _ticker(payload.ticker)
    if payload.theme_id is not None:
        _theme_or_404(db, payload.theme_id)
    themes_service.assign(db, ticker, payload.theme_id)
    db.commit()
    return {"ticker": ticker, "theme_id": payload.theme_id}
