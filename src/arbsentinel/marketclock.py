"""Which part of the US index-options trading day is it.

SPX/SPXW options trade 9:30 to 16:15 New York time (the index options close 15 minutes
after the stock market). Holidays and early closes are modelled for 2026 ONLY, copied from
Cboe's US options hours page (https://www.cboe.com/about/hours/us-options) on 2026-10-24.
That page listed no 2027 schedule, so outside 2026 this treats every weekday as a normal
day, and the recorder's unchanged-content check is what stops it storing identical
snapshots on a holiday. The early-close time of 13:00 is what the page gives for the
early-close rows; it does not name SPX separately, so treat it as likely, not confirmed.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from arbsentinel.expiry import NEW_YORK

OPEN = time(9, 30)
CLOSE = time(16, 15)
EARLY_CLOSE = time(13, 0)

HOLIDAYS_2026 = frozenset({
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
})
EARLY_CLOSES_2026 = frozenset({date(2026, 11, 27), date(2026, 12, 24)})


def close_time(day: date) -> time:
    return EARLY_CLOSE if day in EARLY_CLOSES_2026 else CLOSE


def session_state(now: datetime) -> str:
    """'before' | 'open' | 'after' | 'closed_day' (weekend or holiday). `now` must be timezone-aware."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(NEW_YORK)
    if local.weekday() >= 5 or local.date() in HOLIDAYS_2026:
        return "closed_day"
    t = local.time()
    if t < OPEN:
        return "before"
    if t > close_time(local.date()):
        return "after"
    return "open"


def next_open(now: datetime) -> datetime:
    """The next 09:30 New York open at or after `now` (timezone-aware, in New York time).

    If today is a trading day and it is before 09:30, that is today's open. A weekend or a
    listed 2026 holiday is skipped. Looks at most 10 days ahead, which covers any real gap.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(NEW_YORK)
    for offset in range(11):
        day = (local + timedelta(days=offset)).date()
        candidate = datetime.combine(day, OPEN, tzinfo=NEW_YORK)
        if candidate < local:
            continue
        if session_state(candidate) == "open":
            return candidate
    raise RuntimeError("no trading day found in the next 10 days")  # unreachable with real calendars
