"""The investor's themes (0033): CRUD, one theme per ticker, the watchlist
add that sets one, and what the risk report reads."""
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.models import Theme, TickerTheme, WatchlistItem
from app.routers.themes import (
    assign_theme,
    create_theme,
    delete_theme,
    list_themes,
    update_theme,
)
from app.routers.watchlist import add_item, remove_item
from app.schemas import ThemeAssign, ThemeCreate, ThemeUpdate, WatchlistCreate
from app.services import themes as themes_service


def members(db, theme_id):
    return sorted(
        db.scalars(select(TickerTheme.ticker).where(TickerTheme.theme_id == theme_id))
    )


def test_create_normalizes_and_starts_with_members(db_session):
    out = create_theme(
        ThemeCreate(name="  Robotics   & AI ", cap_pct=70, tickers=["acme", " beta ", "ACME"]),
        db_session,
    )
    assert out["name"] == "Robotics & AI"
    assert out["cap_pct"] == 70
    assert out["tickers"] == ["ACME", "BETA"]  # upper-cased, de-duplicated
    assert out["color"] == 0


def test_names_are_unique_ignoring_case(db_session):
    create_theme(ThemeCreate(name="Defence"), db_session)
    with pytest.raises(HTTPException) as e:
        create_theme(ThemeCreate(name="defence"), db_session)
    assert e.value.status_code == 409
    other = create_theme(ThemeCreate(name="Space"), db_session)
    with pytest.raises(HTTPException) as e:
        update_theme(other["id"], ThemeUpdate(name="DEFENCE"), db_session)
    assert e.value.status_code == 409
    # Renaming to its own name in another case is fine.
    assert update_theme(other["id"], ThemeUpdate(name="SPACE"), db_session)["name"] == "SPACE"


def test_bad_input_is_refused(db_session):
    with pytest.raises(HTTPException) as e:
        create_theme(ThemeCreate(name="t", tickers=["not a ticker"]), db_session)
    assert e.value.status_code == 422
    assert db_session.scalar(select(Theme)) is None  # nothing half-created
    for cap in (0, -5, 100.5):
        with pytest.raises(ValidationError):
            ThemeCreate(name="t", cap_pct=cap)
    with pytest.raises(HTTPException) as e:
        create_theme(ThemeCreate(name="   "), db_session)
    assert e.value.status_code == 422


def test_colors_pick_the_least_used_slot(db_session):
    a = create_theme(ThemeCreate(name="a"), db_session)
    b = create_theme(ThemeCreate(name="b"), db_session)
    assert (a["color"], b["color"]) == (0, 1)
    delete_theme(a["id"], db_session)
    # Slot 0 is free again; b keeps its colour.
    assert create_theme(ThemeCreate(name="c"), db_session)["color"] == 0
    assert db_session.get(Theme, b["id"]).color == 1


def test_one_theme_per_ticker(db_session):
    a = create_theme(ThemeCreate(name="a", tickers=["URNM"]), db_session)
    b = create_theme(ThemeCreate(name="b"), db_session)

    assert assign_theme(ThemeAssign(ticker=" urnm ", theme_id=b["id"]), db_session) == {
        "ticker": "URNM", "theme_id": b["id"],
    }
    assert members(db_session, a["id"]) == []
    assert members(db_session, b["id"]) == ["URNM"]

    # Creating a theme with a ticker moves it too.
    c = create_theme(ThemeCreate(name="c", tickers=["URNM"]), db_session)
    assert members(db_session, b["id"]) == [] and members(db_session, c["id"]) == ["URNM"]

    # Null takes it out of every theme.
    assign_theme(ThemeAssign(ticker="URNM", theme_id=None), db_session)
    assert db_session.scalar(select(TickerTheme)) is None

    with pytest.raises(HTTPException) as e:
        assign_theme(ThemeAssign(ticker="URNM", theme_id=999), db_session)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        assign_theme(ThemeAssign(ticker="no way", theme_id=a["id"]), db_session)
    assert e.value.status_code == 422


def test_update_cap_and_delete(db_session):
    t = create_theme(ThemeCreate(name="t", cap_pct=40, tickers=["A", "B"]), db_session)
    # Omitted cap stays; explicit null clears.
    assert update_theme(t["id"], ThemeUpdate(name="renamed"), db_session)["cap_pct"] == 40
    assert update_theme(t["id"], ThemeUpdate(cap_pct=None), db_session)["cap_pct"] is None
    assert update_theme(t["id"], ThemeUpdate(cap_pct=55.5), db_session)["cap_pct"] == 55.5

    delete_theme(t["id"], db_session)
    assert db_session.scalar(select(Theme)) is None
    assert db_session.scalar(select(TickerTheme)) is None  # members unassigned
    with pytest.raises(HTTPException) as e:
        delete_theme(t["id"], db_session)
    assert e.value.status_code == 404


def test_list_is_by_name_with_members(db_session):
    create_theme(ThemeCreate(name="zeta", tickers=["Z2", "Z1"]), db_session)
    create_theme(ThemeCreate(name="Alpha"), db_session)
    out = list_themes(db_session)
    assert [t["name"] for t in out] == ["Alpha", "zeta"]
    assert out[1]["tickers"] == ["Z1", "Z2"]


def test_watchlist_add_sets_the_theme_and_removal_keeps_it(db_session):
    t = create_theme(ThemeCreate(name="space"), db_session)
    item = add_item(WatchlistCreate(ticker="acme.de", theme_id=t["id"]), db_session)
    assert item.ticker == "ACME.DE"
    assert members(db_session, t["id"]) == ["ACME.DE"]

    # The theme belongs to the ticker: it outlives the watchlist row.
    remove_item(item.id, db_session)
    assert members(db_session, t["id"]) == ["ACME.DE"]

    # An unknown theme refuses the whole add.
    with pytest.raises(HTTPException) as e:
        add_item(WatchlistCreate(ticker="DELTA.MI", theme_id=999), db_session)
    assert e.value.status_code == 404
    assert db_session.scalar(select(WatchlistItem)) is None


def test_risk_config_reads_themes_and_watched(db_session):
    assert themes_service.risk_config(db_session) is None
    t = create_theme(ThemeCreate(name="t", cap_pct=70, tickers=["A"]), db_session)
    db_session.add(WatchlistItem(ticker="W"))
    db_session.commit()
    cfg = themes_service.risk_config(db_session)
    assert cfg["watched"] == {"W"}
    assert cfg["themes"] == [
        {"id": t["id"], "name": "t", "cap_pct": 70, "color": 0, "tickers": {"A"}}
    ]
    assert themes_service.theme_names(db_session) == {"A": "t"}
