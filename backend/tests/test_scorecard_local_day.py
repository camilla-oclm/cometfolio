"""The scorecard reads a call's day one way: the local day of its UTC stamp.

Stamps are naive UTC; the app's day is the host's local one (services/clock).
A call stamped between local midnight and UTC midnight (00:00 to 01:00 in a
Paris winter, 00:00 to 02:00 in summer) has a UTC date one day before its
local day. The basis close and the 90-day target already used the local day,
while the window end, the follow window and the extraction's report day used
the UTC date: the window closed the day before the 90-day return was due (an
event call never got one), a trade from the evening before the call counted
as following it, and a trim on a name bought that evening was dropped as
"not held". The clock here is frozen at 22:30 UTC in the machine's zone.
"""
import os
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.models import AdviceCall, AdvisorReport, Setting, Transaction, TxType
from app.services import advice, market_data
from app.services.clock import local_date_of_utc
from tests.test_advice import stub_chat  # noqa: F401  (fixture)


def _utc(y, m, d, hh, mm) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


# (a call's UTC stamp, the frozen clock at 22:30 UTC). Every stamp lands just
# after local midnight, so its local day is the day after its UTC date.
CASES = {
    # UTC+1 on both ends: the call at 00:30 CET, the clock at 23:30 CET.
    "winter": (_utc(2025, 12, 1, 23, 30), _utc(2026, 3, 11, 22, 30)),
    # UTC+2 on both ends: the call at 00:30 CEST, the clock at 00:30 CEST.
    "summer": (_utc(2026, 6, 1, 22, 30), _utc(2026, 9, 9, 22, 30)),
    # The evening the old test failed on: a summer call, a winter clock.
    "summer call, winter clock": (_utc(2026, 8, 9, 22, 30), _utc(2026, 11, 17, 22, 30)),
}
# A control: a call at 22:30 CET, before local midnight, has one day under
# either reading, and its windows are what they always were.
CONTROL = (_utc(2025, 12, 1, 21, 30), _utc(2026, 3, 11, 22, 30))
WITH_CONTROL = {**CASES, "control, before midnight": CONTROL}


@pytest.fixture(autouse=True)
def _no_info_network(monkeypatch):
    monkeypatch.setattr(market_data, "get_info", lambda ticker: {})


@pytest.fixture
def paris(monkeypatch):
    """The laptop's zone; ``at(utc_moment)`` freezes advice's date.today()
    to that moment's local day and returns the day."""
    saved = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()

    def at(moment: datetime) -> date:
        today = moment.astimezone().date()

        class Frozen(date):
            @classmethod
            def today(cls):
                return today

        monkeypatch.setattr(advice, "date", Frozen)
        return today

    yield at
    if saved is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = saved
    time.tzset()


def _late_evening(local_day: date) -> datetime:
    """22:30 UTC on the evening whose local day is ``local_day``."""
    moment = datetime.combine(local_day, datetime.min.time(), timezone.utc).replace(hour=22, minute=30)
    if moment.astimezone().date() != local_day:
        moment -= timedelta(days=1)
    return moment


def _closes(ticker: str, end: date, days: int = 140) -> pd.DataFrame:
    idx = pd.date_range(end=pd.Timestamp(end), periods=days, freq="D")
    return pd.DataFrame({ticker: [100.0 + 30.0 * i / (days - 1) for i in range(days)]}, index=idx)


def _stub_closes(monkeypatch, frame: pd.DataFrame) -> None:
    monkeypatch.setattr(market_data, "get_close_series", lambda tickers, start: frame)


def _call(db, made: datetime, **kw) -> AdviceCall:
    fields = dict(report_id=1, kind="moves", created_at=made, ticker="EVT", action="buy",
                  last_affirmed_at=made, times_affirmed=1)
    fields.update(kw)
    call = AdviceCall(**fields)
    db.add(call)
    db.commit()
    return call


def test_the_cases_land_after_local_midnight(paris):
    paris(_utc(2026, 1, 1, 12, 0))
    for made, clock in CASES.values():
        assert local_date_of_utc(made) == made.date() + timedelta(days=1)
        assert clock.hour == 22 and clock.minute == 30
    assert local_date_of_utc(CONTROL[0]) == CONTROL[0].date()


@pytest.mark.parametrize("case", list(WITH_CONTROL))
def test_event_call_gets_its_90_day_return_late_at_night(db_session, monkeypatch, paris, case):
    """A far horizon leaves the window at 90 days, and that window is the
    one the 90-day return is measured over: the scorecard fills it."""
    made, clock = WITH_CONTROL[case]
    today = paris(clock)
    call = _call(db_session, made, horizon_date=today + timedelta(days=30))
    _stub_closes(monkeypatch, _closes("EVT", today))

    calls, _, _ = advice.scorecard(db_session)

    (row,) = calls
    call_day = local_date_of_utc(made)
    assert advice._window_end(call) == call_day + timedelta(days=advice.RET_WINDOW_DAYS)
    assert row.status == "expired"
    assert row.ret_90_pct is not None


@pytest.mark.parametrize("case", list(WITH_CONTROL))
def test_window_closes_on_the_day_the_90_day_return_is_due(db_session, monkeypatch, paris, case):
    """A plain call is open the day before its 90th local day, with no
    90-day return yet, and expired on that day, with one."""
    made, _ = WITH_CONTROL[case]
    due = local_date_of_utc(made) + timedelta(days=advice.RET_WINDOW_DAYS)
    _call(db_session, made)

    day_before = paris(_late_evening(due - timedelta(days=1)))
    _stub_closes(monkeypatch, _closes("EVT", day_before))
    (row,) = advice.scorecard(db_session)[0]
    assert (row.status, row.ret_90_pct) == ("open", None)

    advice.forget_shared_scorecard()
    on_the_day = paris(_late_evening(due))
    _stub_closes(monkeypatch, _closes("EVT", on_the_day))
    (row,) = advice.scorecard(db_session)[0]
    assert row.status == "expired" and row.ret_90_pct is not None


@pytest.mark.parametrize("case", list(WITH_CONTROL))
def test_a_trade_from_the_evening_before_does_not_follow_the_call(db_session, paris, case):
    """The follow window starts on the call's local day: a buy dated the
    day before (the evening the call had not been made yet) is not acting
    on it; a buy on the call's own day is. Act-by is 14 local days on."""
    made, clock = WITH_CONTROL[case]
    paris(clock)
    call = _call(db_session, made)
    call_day = local_date_of_utc(made)

    before = [Transaction(id=1, ticker="EVT", type=TxType.BUY, date=call_day - timedelta(days=1),
                          quantity=1, price=10)]
    same_day = [Transaction(id=2, ticker="EVT", type=TxType.BUY, date=call_day,
                            quantity=1, price=10)]
    assert advice._followed(call, before) == "no"
    assert advice._followed(call, same_day) == "yes"
    assert advice._follow_end(call) == call_day + timedelta(days=advice.FOLLOW_WINDOW_DAYS)


@pytest.mark.parametrize("case", list(CASES))
def test_a_trim_just_after_midnight_on_a_name_bought_that_evening_is_kept(
    db_session, stub_chat, monkeypatch, paris, case  # noqa: F811  (fixture)
):
    """Extraction judges "held" at the start of the report's LOCAL day: the
    shares bought the evening before were held when the trim was called."""
    made, clock = CASES[case]
    paris(clock)
    db_session.add(Setting(key="llm_enabled", value="1"))
    db_session.add(Transaction(ticker="EVT", type=TxType.BUY, date=made.date(),
                               quantity=10, price=100))
    report = AdvisorReport(kind="moves", created_at=made, model="m", digest="d",
                           content="## Bottom line\ncalls")
    db_session.add(report)
    db_session.commit()
    _stub_closes(monkeypatch, _closes("EVT", local_date_of_utc(made)))
    stub_chat["answers"] = [
        '{"calls": [{"ticker": "EVT", "action": "trim", "size": "", "rationale": "r"}]}'
    ]

    assert advice.extract_for_report(db_session, report) == 1
    call = db_session.query(AdviceCall).one()
    assert call.action == "trim"
    assert local_date_of_utc(call.created_at) == local_date_of_utc(made)
