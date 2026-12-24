"""Assets and debts outside the broker (stage 11, E4). They count in the Goal
page's total wealth only. Every call answers with the full list, so the page
refreshes from one response."""
import re
import datetime as dt
from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import OTHER_ASSET_KINDS, OtherAsset, OtherAssetValue
from app.routers.settings import get_setting
from app.services import goal as goal_service
from app.services import other_assets as svc

router = APIRouter(prefix="/api/goal/assets", tags=["goal"])

CURRENCY_RE = re.compile(r"[A-Z]{3}")


class AssetIn(BaseModel):
    name: str
    kind: str
    currency: str
    # The first value, so an asset never exists without a worth.
    value: float
    date: dt.date | None = None


class AssetPatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    currency: str | None = None


class ValueIn(BaseModel):
    value: float
    date: dt.date | None = None


def _name(raw: str) -> str:
    name = raw.strip()
    if not name or len(name) > 80:
        raise HTTPException(422, "name must be 1 to 80 characters")
    return name


def _kind(raw: str) -> str:
    kind = raw.strip().lower()
    if kind not in OTHER_ASSET_KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(OTHER_ASSET_KINDS)}")
    return kind


def _currency(raw: str) -> str:
    ccy = raw.strip().upper()
    if not CURRENCY_RE.fullmatch(ccy):
        raise HTTPException(422, "currency must be a 3-letter code, like EUR")
    return ccy


def _checked_value(value: float, day: date | None) -> tuple[float, date]:
    if value != value or value in (float("inf"), float("-inf")) or value < 0:
        raise HTTPException(422, "value must be zero or more (a debt is the amount owed)")
    day = day or date.today()
    if day > date.today():
        raise HTTPException(422, "a value cannot be dated in the future")
    return value, day


def _get(db: Session, asset_id: int) -> OtherAsset:
    asset = db.get(OtherAsset, asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    return asset


def _listing(db: Session) -> dict[str, Any]:
    base = get_setting(db, "base_currency")
    return {"kinds": list(OTHER_ASSET_KINDS), **svc.totals(db, base)}


def _first_day(db: Session, asset_id: int) -> date | None:
    """The day of the asset's first value: what it is worth from there on."""
    return db.scalars(
        select(OtherAssetValue.date).where(OtherAssetValue.asset_id == asset_id)
        .order_by(OtherAssetValue.date).limit(1)
    ).first()


def _worth_changed(db: Session, day: date | None) -> None:
    """The asset counts differently from `day` on: the plan's start wealth
    follows when that reaches back to it."""
    if day is not None:
        goal_service.outside_value_changed(db, day)


def _set_value(db: Session, asset_id: int, day: date, value: float) -> None:
    _worth_changed(db, day)
    row = db.scalars(
        select(OtherAssetValue).where(
            OtherAssetValue.asset_id == asset_id, OtherAssetValue.date == day
        )
    ).first()
    if row:
        row.value = value  # one value per asset per date: a second one replaces
    else:
        db.add(OtherAssetValue(asset_id=asset_id, date=day, value=value))


@router.get("")
def list_assets(db: Session = Depends(get_db)) -> dict[str, Any]:
    return _listing(db)


@router.post("")
def add_asset(payload: AssetIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    value, day = _checked_value(payload.value, payload.date)
    asset = OtherAsset(
        name=_name(payload.name), kind=_kind(payload.kind), currency=_currency(payload.currency)
    )
    db.add(asset)
    db.flush()
    _set_value(db, asset.id, day, value)
    db.commit()
    return _listing(db)


@router.put("/{asset_id}")
def edit_asset(asset_id: int, payload: AssetPatch, db: Session = Depends(get_db)) -> dict[str, Any]:
    asset = _get(db, asset_id)
    counted_as = (asset.kind, asset.currency)
    if payload.name is not None:
        asset.name = _name(payload.name)
    if payload.kind is not None:
        asset.kind = _kind(payload.kind)
    if payload.currency is not None:
        asset.currency = _currency(payload.currency)
    if (asset.kind, asset.currency) != counted_as:
        _worth_changed(db, _first_day(db, asset_id))
    db.commit()
    return _listing(db)


@router.delete("/{asset_id}")
def delete_asset(asset_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    asset = _get(db, asset_id)
    _worth_changed(db, _first_day(db, asset_id))
    db.execute(delete(OtherAssetValue).where(OtherAssetValue.asset_id == asset.id))
    db.delete(asset)
    db.commit()
    return _listing(db)


@router.post("/{asset_id}/values")
def add_value(asset_id: int, payload: ValueIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """A new value for a day; a value already on that day is replaced."""
    asset = _get(db, asset_id)
    value, day = _checked_value(payload.value, payload.date)
    _set_value(db, asset.id, day, value)
    asset.updated_at = datetime.now(timezone.utc)
    db.commit()
    return _listing(db)


@router.delete("/{asset_id}/values/{day}")
def delete_value(asset_id: int, day: date, db: Session = Depends(get_db)) -> dict[str, Any]:
    asset = _get(db, asset_id)
    rows = db.scalars(
        select(OtherAssetValue).where(OtherAssetValue.asset_id == asset.id)
    ).all()
    target = next((r for r in rows if r.date == day), None)
    if target is None:
        raise HTTPException(404, "no value on that date")
    if len(rows) == 1:
        raise HTTPException(409, "an asset needs at least one value: delete the asset instead")
    db.delete(target)
    _worth_changed(db, day)
    db.commit()
    return _listing(db)
