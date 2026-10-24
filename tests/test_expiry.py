from datetime import date, datetime, timedelta, timezone

import pytest

from arbsentinel.expiry import UnsupportedRootError, expiry_datetime, years_between


def test_spxw_settles_at_4pm_new_york_before_dst_ends():
    # 2026-10-30 is still daylight time (UTC-4): 16:00 ET = 20:00 UTC
    assert expiry_datetime("SPXW", date(2026, 10, 30)) == datetime(2026, 10, 30, 20, tzinfo=timezone.utc)


def test_spxw_settles_at_4pm_new_york_after_dst_ends():
    # DST ended 2026-11-01. 2026-11-02 is standard time (UTC-5): 16:00 ET = 21:00 UTC
    assert expiry_datetime("SPXW", date(2026, 11, 2)) == datetime(2026, 11, 2, 21, tzinfo=timezone.utc)


def test_am_settled_root_is_refused_not_guessed():
    with pytest.raises(UnsupportedRootError):
        expiry_datetime("SPX", date(2026, 11, 20))


def test_years_between_is_act_365():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert years_between(start, start + timedelta(days=365)) == pytest.approx(1.0)


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(seconds=-1)])
def test_years_between_rejects_expired(offset):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        years_between(now, now + offset)
