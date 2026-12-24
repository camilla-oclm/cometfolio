from datetime import date, datetime

from app.services.clock import local_date_of_utc


def test_naive_stamps_are_utc_and_convert_to_the_local_day():
    assert local_date_of_utc("2026-09-02T23:30:00") == datetime(2026, 9, 2, 23, 30, tzinfo=__import__("datetime").timezone.utc).astimezone().date()
    assert local_date_of_utc(None) is None
    assert local_date_of_utc("") is None
    assert local_date_of_utc("junk") is None
    assert isinstance(local_date_of_utc(datetime(2026, 1, 1, 12, 0)), date)
