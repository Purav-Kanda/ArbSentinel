from datetime import datetime, timezone

import pytest
from helpers import cboe_payload, make_legs

from arbsentinel.marketclock import session_state
from arbsentinel.sources.cboe import SourceFormatError, content_fingerprint

UTC = timezone.utc


@pytest.mark.parametrize("iso,state", [
    ("2026-10-26T13:29:59+00:00", "before"),    # 09:29:59 EDT
    ("2026-10-26T13:30:00+00:00", "open"),      # 09:30:00 EDT exactly
    ("2026-10-26T20:15:00+00:00", "open"),      # 16:15:00 EDT exactly: still open
    ("2026-10-26T20:15:01+00:00", "after"),
    ("2026-11-02T14:29:59+00:00", "before"),    # 09:29:59 EST: the clock change moves the UTC edge
    ("2026-11-02T14:30:00+00:00", "open"),
    ("2026-10-24T15:00:00+00:00", "closed_day"),  # Saturday
    ("2026-10-25T15:00:00+00:00", "closed_day"),  # Sunday
])
def test_session_state_edges_including_daylight_saving(iso, state):
    assert session_state(datetime.fromisoformat(iso)) == state


def test_session_state_needs_an_aware_time():
    with pytest.raises(ValueError):
        session_state(datetime(2026, 10, 26, 15, 0))


def test_fingerprint_ignores_fetch_time_but_sees_market_changes():
    a = cboe_payload(make_legs(7650.0, [7600.0, 7650.0]))
    b = {**a, "timestamp": "2026-10-23 23:59:59"}
    assert content_fingerprint(a) == content_fingerprint(b)
    moved = cboe_payload(make_legs(7651.0, [7600.0, 7650.0]))
    assert content_fingerprint(a) != content_fingerprint(moved)


def test_fingerprint_is_order_independent_and_rejects_bad_payloads():
    a = cboe_payload(make_legs(7650.0, [7600.0, 7650.0]))
    shuffled = {**a, "data": {**a["data"], "options": list(reversed(a["data"]["options"]))}}
    assert content_fingerprint(a) == content_fingerprint(shuffled)
    with pytest.raises(SourceFormatError):
        content_fingerprint({"data": {}})


@pytest.mark.parametrize("iso,state", [
    ("2026-11-26T15:00:00+00:00", "closed_day"),   # Thanksgiving, 10:00 EST
    ("2026-12-25T15:00:00+00:00", "closed_day"),   # Christmas
    ("2026-07-03T14:00:00+00:00", "closed_day"),   # Independence Day observed (a Friday)
    ("2026-11-27T17:59:59+00:00", "open"),         # day after Thanksgiving, 12:59:59 EST
    ("2026-11-27T18:00:00+00:00", "open"),         # 13:00:00 EST exactly: still open
    ("2026-11-27T18:00:01+00:00", "after"),        # one second past the early close
    ("2026-12-24T18:30:00+00:00", "after"),        # Christmas Eve 13:30 EST
    ("2026-12-23T18:30:00+00:00", "open"),         # normal day, same clock time
])
def test_2026_holidays_and_early_closes(iso, state):
    assert session_state(datetime.fromisoformat(iso)) == state


def test_holiday_tables_are_sane():
    from arbsentinel.marketclock import EARLY_CLOSES_2026, HOLIDAYS_2026
    assert all(d.year == 2026 and d.weekday() < 5 for d in HOLIDAYS_2026 | EARLY_CLOSES_2026)
    assert not HOLIDAYS_2026 & EARLY_CLOSES_2026


def test_no_schedule_outside_2026_so_a_2027_holiday_looks_open():
    # Known limitation, pinned so nobody assumes otherwise: MLK Day 2027 (Jan 18) is not listed.
    assert session_state(datetime.fromisoformat("2027-01-18T17:00:00+00:00")) == "open"


@pytest.mark.parametrize("now_iso,expected_iso", [
    ("2026-10-27T20:25:00+00:00", "2026-10-28T09:30:00-04:00"),   # Tue after close -> Wed open
    ("2026-10-28T12:00:00+00:00", "2026-10-28T09:30:00-04:00"),   # Wed 08:00 ET, before the open -> today
    ("2026-10-28T13:30:00+00:00", "2026-10-28T09:30:00-04:00"),   # exactly 09:30 ET -> now counts
    ("2026-10-28T13:30:01+00:00", "2026-10-29T09:30:00-04:00"),   # one second late -> tomorrow
    ("2026-10-23T22:00:00+00:00", "2026-10-26T09:30:00-04:00"),   # Fri night -> Monday
    ("2026-11-25T22:00:00+00:00", "2026-11-27T09:30:00-05:00"),   # Wed before Thanksgiving: skips the holiday, EST
    ("2026-11-01T12:00:00+00:00", "2026-11-02T09:30:00-05:00"),   # Sun after DST ended: -05:00 offset
])
def test_next_open(now_iso, expected_iso):
    from arbsentinel.marketclock import next_open
    assert next_open(datetime.fromisoformat(now_iso)).isoformat() == expected_iso


def test_next_open_needs_an_aware_time():
    from arbsentinel.marketclock import next_open
    with pytest.raises(ValueError):
        next_open(datetime(2026, 10, 27, 12, 0))
