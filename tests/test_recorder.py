from datetime import datetime

import pytest
from helpers import cboe_payload, make_legs, shift_call

from arbsentinel.recorder import RecordSummary, record
from arbsentinel.sources import cboe
from arbsentinel.store import Store

STRIKES = [7500.0 + 25 * i for i in range(6)]


def payload(delta=0.0, fetched="2026-10-23 22:00:00"):
    legs = shift_call(make_legs(7650.0, STRIKES), 7600.0, delta) if delta else make_legs(7650.0, STRIKES)
    return {**cboe_payload(legs), "timestamp": fetched}


class Harness:
    """Fakes for everything the recorder touches outside itself."""

    def __init__(self, tmp_path, polls, clock_times=()):
        self.polls = iter(polls)
        self.clock = iter(datetime.fromisoformat(t) for t in clock_times)
        self.slept, self.said, self.warned = [], [], []
        self.store = Store(tmp_path / "r.db")

    def fetch(self):
        item = next(self.polls)
        if isinstance(item, Exception):
            raise item
        return item

    def run(self, **kw):
        return record(self.store, fetch=self.fetch, now=lambda: next(self.clock), sleep=self.slept.append,
                      say=self.said.append, warn=self.warned.append, **kw)


@pytest.fixture
def h(tmp_path):
    def make(polls, clock_times=()):
        return Harness(tmp_path, polls, clock_times)
    return make


def test_counts_stored_unchanged_and_failed_separately(h):
    x = h([payload(), payload(fetched="2026-10-23 22:00:30"), cboe.SourceUnavailableError("boom"),
           payload(1.0, "2026-10-23 22:01:00")])
    summary = x.run(count=4, interval=10)
    assert summary == RecordSummary(polls=4, stored=2, unchanged=1, failed=1)
    assert x.store.count_snapshots() == 2
    assert x.slept == [10, 10, 10]                       # between polls only, never after the last
    assert len(x.warned) == 1 and "poll failed: boom" in x.warned[0]
    assert any("unchanged" in line for line in x.said)


def test_same_fetch_time_with_changed_content_is_reported_not_stored_twice(h):
    x = h([payload(), payload(1.0)])                     # same timestamp, different quotes
    summary = x.run(count=2, interval=0)
    assert summary.stored == 1 and summary.unchanged == 0
    assert any("duplicate time" in line for line in x.said)


def test_total_failure_only_when_polled_and_nothing_usable(h):
    assert h([cboe.SourceUnavailableError("x")]).run(count=1, interval=0).total_failure
    assert not RecordSummary(polls=0, stored=0, unchanged=0, failed=0).total_failure
    assert not RecordSummary(polls=2, stored=0, unchanged=1, failed=1).total_failure


def test_count_zero_polls_nothing(h):
    x = h([])
    assert x.run(count=0, interval=5) == RecordSummary(0, 0, 0, 0) and x.slept == []


def test_waiting_for_the_open_does_not_use_up_polls(h):
    x = h([payload()], clock_times=["2026-10-26T13:00:00+00:00", "2026-10-26T13:10:00+00:00",
                                    "2026-10-26T14:30:00+00:00"])
    summary = x.run(count=1, interval=60, market_hours_only=True)
    assert summary.polls == 1 and summary.stored == 1
    assert x.slept == [60, 60]                           # two waits before the open, none after the one poll
    assert x.said[:2] == ["before the open: waiting"] * 2


@pytest.mark.parametrize("iso,message", [
    ("2026-10-26T20:30:00+00:00", "market closed for the day: stopping"),   # 16:30 ET
    ("2026-10-24T15:00:00+00:00", "market closed today: stopping"),         # Saturday
    ("2026-11-26T15:00:00+00:00", "market closed today: stopping"),         # Thanksgiving 2026
])
def test_market_hours_mode_stops_when_closed(h, iso, message):
    x = h([], clock_times=[iso])
    assert x.run(count=5, interval=1, market_hours_only=True).polls == 0
    assert x.said == [message]
