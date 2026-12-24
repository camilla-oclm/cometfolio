"""The Goal page's "these were an exchange" offer: one to one on a busy day,
by the amounts at the day's stored FX closes, and a Dismiss that holds.

Before: only a day with exactly one withdrawal and one deposit was offered,
and an offer could only be accepted."""
import json
from datetime import date

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import PriceBar, Setting
from app.routers import cashflows

client = TestClient(app)
DAY = "2026-03-02"


def flow(amount: float, currency: str, day: str = DAY) -> int:
    r = client.post("/api/cashflows", json={"date": day, "amount": amount, "currency": currency})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def store_rates(**closes: float) -> None:
    """Stored FX closes on DAY, e.g. EURUSD=1.08 (1 EUR = 1.08 USD; the base is USD)."""
    with SessionLocal() as db:
        for pair, close in closes.items():
            db.add(PriceBar(ticker=f"{pair}=X", date=date.fromisoformat(DAY), close=close))
        db.commit()


def offered() -> set[tuple[int, int]]:
    r = client.get("/api/cashflows/pair-candidates")
    assert r.status_code == 200, r.text
    return {(c["withdrawal_id"], c["deposit_id"]) for c in r.json()}


def test_two_exchanges_on_one_day_pair_by_their_amounts():
    store_rates(EURUSD=1.08, GBPUSD=1.25)
    big = flow(-500, "EUR")      # 540 USD at the day's close
    small = flow(-400, "EUR")    # 432 USD
    to_gbp = flow(-1000, "USD")  # 800 GBP
    usd_432 = flow(431.0, "USD")
    usd_540 = flow(538.5, "USD")
    gbp_800 = flow(800, "GBP")
    # The closest pairs, whatever order the rows were typed in.
    assert offered() == {(big, usd_540), (small, usd_432), (to_gbp, gbp_800)}
    cands = client.get("/api/cashflows/pair-candidates").json()
    gaps = {c["withdrawal_id"]: c["differs_pct"] for c in cands}
    assert gaps[to_gbp] == 0.0 and gaps[big] == 0.28 and gaps[small] == 0.23
    # Each accepted pair leaves the others offered.
    assert client.post("/api/cashflows/pair", json={"first_id": big, "second_id": usd_540}).status_code == 200
    assert offered() == {(small, usd_432), (to_gbp, gbp_800)}


def test_an_exchange_and_an_unrelated_deposit_on_the_same_day():
    store_rates(EURUSD=1.08)
    out = flow(-500, "EUR")
    into = flow(540, "USD")
    flow(2500, "USD")  # a salary: agrees with nothing, stays a deposit
    assert offered() == {(out, into)}


def test_amounts_that_do_not_agree_are_not_offered():
    store_rates(EURUSD=1.08)
    out = flow(-500, "EUR")            # 540 USD
    near = flow(540 * 1.029, "USD")    # 2.9% apart: offered
    far_out = flow(-300, "EUR")        # 324 USD
    flow(900, "USD")                   # 178% apart from 324: not an exchange
    flow(324 * 1.031, "USD")           # 3.1% apart: just outside the tolerance
    assert cashflows.PAIR_TOLERANCE == 0.03
    assert offered() == {(out, near)}
    assert far_out not in {w for w, _ in offered()}


def test_a_busy_day_without_a_stored_rate_is_not_guessed_at():
    flow(-500, "EUR")
    flow(540, "USD")
    flow(2500, "USD")
    assert offered() == set()


def test_a_dismissed_pair_stays_dismissed_after_a_reload():
    store_rates(EURUSD=1.08)
    out = flow(-500, "EUR")
    best = flow(540, "USD")
    second = flow(545, "USD")
    assert offered() == {(out, best)}

    r = client.post("/api/cashflows/pair-candidates/dismiss",
                    json={"withdrawal_id": out, "deposit_id": best})
    assert r.status_code == 204
    # The withdrawal is free again: the next closest deposit is offered.
    assert offered() == {(out, second)}
    # Remembered in the database, not the page: a new client (a reload, a
    # restart) reads the same list.
    with SessionLocal() as db:
        assert json.loads(db.get(Setting, cashflows.DISMISSED_PAIRS_KEY).value) == [[out, best]]
    assert offered() == {(out, second)}
    assert (out, best) not in offered()
    # Both rows are untouched.
    rows = {f["id"]: f for f in client.get("/api/cashflows").json()}
    assert rows[out]["kind"] == "withdrawal" and rows[best]["kind"] == "deposit"


def test_a_dismissed_single_offer_is_gone_and_unknown_rows_are_refused():
    out = flow(-500, "EUR", "2026-03-01")
    into = flow(540, "USD", "2026-03-01")
    assert offered() == {(out, into)}
    assert client.post("/api/cashflows/pair-candidates/dismiss",
                       json={"withdrawal_id": out, "deposit_id": into}).status_code == 204
    assert offered() == set()
    assert client.post("/api/cashflows/pair-candidates/dismiss",
                       json={"withdrawal_id": out, "deposit_id": 999}).status_code == 404
    # A deleted row leaves the list the next time it is written.
    other_out = flow(-100, "GBP", "2026-03-04")
    other_in = flow(125, "USD", "2026-03-04")
    assert client.delete(f"/api/cashflows/{into}").status_code == 204
    client.post("/api/cashflows/pair-candidates/dismiss",
                json={"withdrawal_id": other_out, "deposit_id": other_in})
    with SessionLocal() as db:
        kept = json.loads(db.get(Setting, cashflows.DISMISSED_PAIRS_KEY).value)
    assert kept == [[other_out, other_in]]


def test_one_withdrawal_and_one_deposit_is_offered_as_before():
    """The day the old rule covered reads the same: offered whatever the
    amounts, with or without a stored rate (only the gap is new)."""
    store_rates(EURUSD=1.08)
    out = flow(-500, "EUR")
    into = flow(1000, "USD")  # far from 540, still the only way to read the day
    (cand,) = client.get("/api/cashflows/pair-candidates").json()
    assert (cand["withdrawal_id"], cand["deposit_id"]) == (out, into)
    assert cand["differs_pct"] == 85.19
    no_rate_out = flow(-200, "CHF", "2026-03-05")
    no_rate_in = flow(220, "USD", "2026-03-05")
    cands = {c["withdrawal_id"]: c for c in client.get("/api/cashflows/pair-candidates").json()}
    assert cands[no_rate_out]["deposit_id"] == no_rate_in
    assert cands[no_rate_out]["differs_pct"] is None
