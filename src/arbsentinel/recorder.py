"""Poll a chain source on a schedule and store the snapshots that actually changed.

Everything that touches the outside world (the fetch, the clock, sleeping, printing) is passed
in, so the loop can be tested with fakes and no monkeypatching of globals.

Rules:
  * A poll whose market content equals the last stored snapshot is skipped. Cboe stamps each
    response with roughly the time it was generated (not exactly our fetch time), so comparing
    timestamps would store identical data forever after the close.
  * A failed poll is counted and survived: a day-long recording must not die on one timeout.
  * In market-hours mode the loop waits for the open and stops at the close or on a closed day.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from arbsentinel.marketclock import session_state
from arbsentinel.sources import cboe
from arbsentinel.store import Store


@dataclass(frozen=True)
class RecordSummary:
    polls: int
    stored: int
    unchanged: int
    failed: int

    @property
    def total_failure(self) -> bool:
        """Polled at least once and not one poll produced usable data."""
        return self.polls > 0 and not (self.stored or self.unchanged)


def record(
    store: Store,
    *,
    count: int,
    interval: float,
    fetch: Callable[[], dict],
    now: Callable[[], datetime],
    sleep: Callable[[float], None],
    say: Callable[[str], None],
    warn: Callable[[str], None],
    market_hours_only: bool = False,
    source: str = "cboe",
) -> RecordSummary:
    """Take up to `count` polls, `interval` seconds apart (waiting for the open does not count)."""
    stored = unchanged = failed = polls = 0
    while polls < count:
        if market_hours_only:
            state = session_state(now())
            if state in ("after", "closed_day"):
                say("market closed for the day: stopping" if state == "after" else "market closed today: stopping")
                break
            if state == "before":
                say("before the open: waiting")
                sleep(interval)
                continue
        polls += 1
        label = f"[{polls}/{count}]"
        try:
            payload = fetch()
            snap = cboe.parse_chain(payload)
            fingerprint = cboe.content_fingerprint(payload)
            if fingerprint == store.last_content_hash(source):
                unchanged += 1
                say(f"{label} {snap.as_of.isoformat()} unchanged since last snapshot, skipped")
            elif store.add_snapshot(source, snap.as_of, payload, fingerprint):
                stored += 1
                say(f"{label} {snap.as_of.isoformat()} stored ({len(snap.quotes)} quotes)")
            else:
                say(f"{label} {snap.as_of.isoformat()} duplicate time, skipped")
        except (cboe.SourceUnavailableError, cboe.SourceFormatError) as exc:
            failed += 1
            warn(f"{label} poll failed: {exc}")
        if polls < count:
            sleep(interval)
    return RecordSummary(polls, stored, unchanged, failed)
