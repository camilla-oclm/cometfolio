import json
import math
from datetime import date as date_t
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import CASH_KINDS, CashFlow, Setting
from app.routers.settings import get_setting
from app.services.tax import TaxRates

router = APIRouter(prefix="/api/cashflows", tags=["cashflows"])

# The kinds a single row can be given by hand. An exchange is two rows and has
# its own endpoint (POST /exchange, or POST /pair for two old rows).
SINGLE_KINDS = tuple(k for k in CASH_KINDS if k != "exchange")

# "These were an exchange" on a day with more than one withdrawal or deposit:
# a withdrawal and a deposit pair up when, at the day's stored FX closes, the
# deposit is worth the withdrawal within this fraction. The close is the day's
# (or up to a week before it) while the conversion happened at some hour of it,
# a broker adds its markup (often 0.5 to 1%, more at weekends) and a major
# pair rarely moves more than 1% in a day: 3% covers all three, and two
# unrelated amounts agreeing that closely on one day is rare (Dismiss is
# there for when they do).
PAIR_TOLERANCE = 0.03
# The offers the owner dismissed, as a JSON list of [withdrawal_id, deposit_id].
DISMISSED_PAIRS_KEY = "exchange_offers_dismissed"


def _currency(v: str) -> str:
    v = v.strip().upper()
    if len(v) != 3 or not v.isalpha():
        raise ValueError("currency must be a 3-letter code")
    return v


class _FiniteAmounts(BaseModel):
    """1e999, "inf" and NaN are no amount of money (2026-12-22 review)."""
    model_config = ConfigDict(allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _sendable(cls, data):
        # The 422 quotes what was sent, and JSON has no infinity or NaN: as
        # numbers they would turn the refusal into a 500.
        if not isinstance(data, dict):
            return data
        return {
            k: str(v) if isinstance(v, float) and not math.isfinite(v) else v
            for k, v in data.items()
        }


class CashFlowIn(_FiniteAmounts):
    date: date_t
    amount: float  # positive = deposit, negative = withdrawal
    currency: str = "USD"
    notes: str = ""
    # deposit / withdrawal / interest / reward; left out, it follows the sign.
    kind: str | None = None

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, v: str) -> str:
        return _currency(v)

    @field_validator("amount")
    @classmethod
    def non_zero(cls, v: float) -> float:
        if v == 0:
            raise ValueError("amount cannot be zero")
        return v


class CashFlowUpdate(CashFlowIn):
    """The whole row again (PUT). On an exchange, `partner_amount` is the other
    side's new amount (it keeps its sign); the date and notes go to both."""
    partner_amount: float | None = None


class ExchangeIn(_FiniteAmounts):
    date: date_t
    from_currency: str
    from_amount: float  # what left, as a positive number
    to_currency: str
    to_amount: float    # what arrived, as a positive number
    notes: str = ""

    @field_validator("from_currency", "to_currency")
    @classmethod
    def normalize_currency(cls, v: str) -> str:
        return _currency(v)

    @field_validator("from_amount", "to_amount")
    @classmethod
    def positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("amounts must be positive")
        return v


class PairIn(BaseModel):
    first_id: int
    second_id: int


class CashFlowOut(BaseModel):
    """Serialization view of a stored cash flow.

    Deliberately NOT a subclass of CashFlowIn: FastAPI re-runs a model's
    validators when building a response, and the input validators (3-letter
    currency, non-zero amount) must not run against already-persisted rows —
    one odd importer-written row (e.g. a 'USDT' currency the CSV importer stores
    without checking) would otherwise 500 the entire GET list, hiding every
    cash flow instead of one.
    """
    model_config = ConfigDict(from_attributes=True)
    id: int
    date: date_t
    amount: float
    currency: str
    notes: str = ""
    kind: str = "deposit"
    pair_id: int | None = None

    @field_validator("kind", mode="before")
    @classmethod
    def _kind_default(cls, v):
        return v or "deposit"  # a row not yet flushed has no kind


class PairCandidate(BaseModel):
    date: date_t
    withdrawal_id: int
    withdrawal_amount: float
    withdrawal_currency: str
    deposit_id: int
    deposit_amount: float
    deposit_currency: str
    # How far the two amounts are apart at the day's stored FX closes, in %
    # of the withdrawal; None when a rate is not stored.
    differs_pct: float | None = None


class DismissIn(BaseModel):
    withdrawal_id: int
    deposit_id: int


def _check_date(day: date_t) -> None:
    if day > datetime.now().date():
        raise HTTPException(422, "date cannot be in the future")
    if day < date_t(1970, 1, 1):
        raise HTTPException(422, "date cannot be before 1970-01-01")


def _resolve_kind(kind: str | None, amount: float) -> str:
    """The row's kind: the one asked for (checked against the amount's sign),
    or deposit/withdrawal from the sign."""
    if kind is None:
        return "withdrawal" if amount < 0 else "deposit"
    if kind not in SINGLE_KINDS:
        if kind == "exchange":
            raise HTTPException(422, "an exchange is two rows: use POST /api/cashflows/exchange")
        raise HTTPException(422, f"kind must be one of {list(SINGLE_KINDS)}")
    if kind == "withdrawal" and amount > 0:
        raise HTTPException(422, "a withdrawal must be a negative amount")
    if kind in ("deposit", "reward") and amount < 0:
        raise HTTPException(422, f"a {kind} must be a positive amount")
    return kind


def _next_pair_id(db: Session) -> int:
    return (db.scalar(select(func.max(CashFlow.pair_id))) or 0) + 1


def _partner(db: Session, flow: CashFlow) -> CashFlow | None:
    if flow.pair_id is None:
        return None
    return db.scalars(
        select(CashFlow).where(CashFlow.pair_id == flow.pair_id, CashFlow.id != flow.id)
    ).first()


@router.get("", response_model=list[CashFlowOut])
def list_flows(db: Session = Depends(get_db)):
    return list(
        db.scalars(select(CashFlow).order_by(CashFlow.date.desc(), CashFlow.id.desc())).all()
    )


@router.post("", response_model=CashFlowOut, status_code=201)
def create_flow(payload: CashFlowIn, db: Session = Depends(get_db)):
    _check_date(payload.date)
    data = payload.model_dump()
    data["kind"] = _resolve_kind(payload.kind, payload.amount)
    flow = CashFlow(**data)
    db.add(flow)
    db.commit()
    db.refresh(flow)
    return flow


@router.post("/exchange", response_model=list[CashFlowOut], status_code=201)
def create_exchange(payload: ExchangeIn, db: Session = Depends(get_db)):
    """One currency exchange: minus X in one currency, plus Y in the other, the
    same day, sharing a pair_id. Never a deposit or a withdrawal."""
    _check_date(payload.date)
    if payload.from_currency == payload.to_currency:
        raise HTTPException(422, "an exchange needs two different currencies")
    pair_id = _next_pair_id(db)
    out = CashFlow(date=payload.date, amount=-payload.from_amount,
                   currency=payload.from_currency, notes=payload.notes,
                   kind="exchange", pair_id=pair_id)
    into = CashFlow(date=payload.date, amount=payload.to_amount,
                    currency=payload.to_currency, notes=payload.notes,
                    kind="exchange", pair_id=pair_id)
    db.add_all([out, into])
    db.commit()
    db.refresh(out)
    db.refresh(into)
    return [out, into]


def _dismissed(db: Session) -> set[tuple[int, int]]:
    try:
        raw = json.loads(get_setting(db, DISMISSED_PAIRS_KEY) or "[]")
        return {(int(w), int(d)) for w, d in raw}
    except (ValueError, TypeError):
        return set()


def _gap(rates: TaxRates, day: date_t, w: CashFlow, d: CashFlow) -> float | None:
    """|deposit / withdrawal - 1| with both in the base currency at the day's
    stored closes; None when either rate is not stored."""
    rw, rd = rates.rate(w.currency, day), rates.rate(d.currency, day)
    if rw is None or rd is None or w.amount == 0:
        return None
    return abs((d.amount * rd) / (-w.amount * rw) - 1)


def _pair_day(
    day: date_t, outs: list[CashFlow], ins: list[CashFlow], rates: TaxRates,
    dismissed: set[tuple[int, int]],
) -> list[PairCandidate]:
    """One day's offers, one to one. One withdrawal and one deposit in two
    currencies is the only way to read the day: offered whatever the amounts,
    as before. With more, a withdrawal in one currency pairs with a deposit
    in another whose amount agrees at the day's rate within PAIR_TOLERANCE,
    the closest pairs first; a flow that agrees with nothing is left as it
    is, and so is a pair with no stored rate (nothing to tell them apart)."""
    pairs = [
        (w, d) for w in outs for d in ins
        if w.currency != d.currency and (w.id, d.id) not in dismissed
    ]
    scored = [(_gap(rates, day, w, d), w, d) for w, d in pairs]
    if not (len(outs) == 1 and len(ins) == 1):
        scored = sorted(
            ((g, w, d) for g, w, d in scored if g is not None and g <= PAIR_TOLERANCE),
            key=lambda s: (s[0], s[1].id, s[2].id),
        )
    used: set[int] = set()
    out: list[PairCandidate] = []
    for gap, w, d in scored:
        if w.id in used or d.id in used:
            continue
        used |= {w.id, d.id}
        out.append(PairCandidate(
            date=day, withdrawal_id=w.id, withdrawal_amount=w.amount,
            withdrawal_currency=w.currency, deposit_id=d.id,
            deposit_amount=d.amount, deposit_currency=d.currency,
            differs_pct=round(gap * 100, 2) if gap is not None else None,
        ))
    return out


@router.get("/pair-candidates", response_model=list[PairCandidate])
def pair_candidates(db: Session = Depends(get_db)):
    """Old data: a withdrawal and a deposit in two currencies on one day look
    like an exchange recorded as two rows. The list offers to join them
    (POST /pair) or to dismiss the offer (POST /pair-candidates/dismiss); how
    a day's flows pair up is _pair_day's. Stored FX closes only, no network."""
    rows = db.scalars(
        select(CashFlow)
        .where(CashFlow.kind.in_(("deposit", "withdrawal")), CashFlow.pair_id.is_(None))
        .order_by(CashFlow.date, CashFlow.id)
    ).all()
    by_day: dict[date_t, list[CashFlow]] = {}
    for f in rows:
        by_day.setdefault(f.date, []).append(f)
    base = get_setting(db, "base_currency")
    rates = TaxRates(db, target=base, via=base)
    dismissed = _dismissed(db)
    out: list[PairCandidate] = []
    for day, flows in by_day.items():
        outs = [f for f in flows if f.amount < 0]
        ins = [f for f in flows if f.amount > 0]
        if outs and ins:
            out.extend(_pair_day(day, outs, ins, rates, dismissed))
    out.sort(key=lambda c: (c.date, c.withdrawal_id), reverse=True)
    return out


@router.post("/pair-candidates/dismiss", status_code=204)
def dismiss_pair_candidate(payload: DismissIn, db: Session = Depends(get_db)):
    """Never offer this withdrawal and deposit as one exchange again. Both
    rows stay as they are, and each can still pair with another flow."""
    for flow_id in (payload.withdrawal_id, payload.deposit_id):
        if db.get(CashFlow, flow_id) is None:
            raise HTTPException(404, "Cash flow not found")
    dismissed = _dismissed(db) | {(payload.withdrawal_id, payload.deposit_id)}
    # Pairs whose rows are gone are dropped as the list is written.
    live = set(db.scalars(select(CashFlow.id).where(
        CashFlow.id.in_({i for pair in dismissed for i in pair}))).all())
    kept = sorted([w, d] for w, d in dismissed if w in live and d in live)
    db.merge(Setting(key=DISMISSED_PAIRS_KEY, value=json.dumps(kept)))
    db.commit()


@router.post("/pair", response_model=list[CashFlowOut])
def pair_flows(payload: PairIn, db: Session = Depends(get_db)):
    """Join an existing withdrawal and deposit (two currencies, one date) into
    an exchange."""
    if payload.first_id == payload.second_id:
        raise HTTPException(422, "pick two different rows")
    a = db.get(CashFlow, payload.first_id)
    b = db.get(CashFlow, payload.second_id)
    if a is None or b is None:
        raise HTTPException(404, "Cash flow not found")
    for f in (a, b):
        if f.kind not in ("deposit", "withdrawal") or f.pair_id is not None:
            raise HTTPException(422, "only a plain deposit and a plain withdrawal can be joined")
    if a.date != b.date:
        raise HTTPException(422, "the two rows must share a date")
    if a.currency == b.currency:
        raise HTTPException(422, "an exchange needs two different currencies")
    if not ((a.amount < 0 < b.amount) or (b.amount < 0 < a.amount)):
        raise HTTPException(422, "one row must be a withdrawal and the other a deposit")
    pair_id = _next_pair_id(db)
    for f in (a, b):
        f.kind = "exchange"
        f.pair_id = pair_id
    db.commit()
    db.refresh(a)
    db.refresh(b)
    return [a, b]


@router.put("/{flow_id}", response_model=CashFlowOut)
def update_flow(flow_id: int, payload: CashFlowUpdate, db: Session = Depends(get_db)):
    flow = db.get(CashFlow, flow_id)
    if flow is None:
        raise HTTPException(404, "Cash flow not found")
    _check_date(payload.date)
    partner = _partner(db, flow) if flow.kind == "exchange" else None
    if flow.kind == "exchange":
        if payload.kind not in (None, "exchange"):
            raise HTTPException(422, "an exchange stays an exchange; delete it to change it")
        if (payload.amount < 0) != (flow.amount < 0):
            raise HTTPException(422, "an exchange keeps its direction: minus out, plus in")
        if partner is not None:
            if payload.currency == partner.currency:
                raise HTTPException(422, "an exchange needs two different currencies")
            if payload.partner_amount is not None and (
                payload.partner_amount == 0 or (payload.partner_amount < 0) != (partner.amount < 0)
            ):
                raise HTTPException(422, "the other side keeps its direction too")
            partner.date = payload.date
            partner.notes = payload.notes
            if payload.partner_amount is not None:
                partner.amount = payload.partner_amount
        kind = "exchange"
    elif payload.kind is None and flow.kind in ("interest", "reward"):
        kind = _resolve_kind(flow.kind, payload.amount)
    else:
        kind = _resolve_kind(payload.kind, payload.amount)
    flow.date = payload.date
    flow.amount = payload.amount
    flow.currency = payload.currency
    flow.notes = payload.notes
    flow.kind = kind
    db.commit()
    db.refresh(flow)
    return flow


@router.delete("/{flow_id}", status_code=204)
def delete_flow(flow_id: int, db: Session = Depends(get_db)):
    flow = db.get(CashFlow, flow_id)
    if flow is None:
        raise HTTPException(404, "Cash flow not found")
    partner = _partner(db, flow)
    db.delete(flow)
    if partner is not None:
        db.delete(partner)
    db.commit()
