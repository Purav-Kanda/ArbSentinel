"""When does a contract stop existing, and how far away is that in years."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
DAYS_PER_YEAR = 365.0  # ACT/365, the usual money-market convention

# Roots whose settlement we model correctly. SPXW weeklies are PM-settled: they
# stop trading and settle on the 4:00pm ET close, so T runs to that moment.
# Plain SPX monthlies are AM-settled (special opening quotation), which needs a
# different rule, so they are rejected rather than guessed at.
_PM_SETTLED_EUROPEAN = {"SPXW"}


class UnsupportedRootError(ValueError):
    pass


def expiry_datetime(root: str, day: date) -> datetime:
    """Settlement moment of `root` options expiring on `day`, in UTC."""
    if root not in _PM_SETTLED_EUROPEAN:
        raise UnsupportedRootError(
            f"{root!r} not supported: only PM-settled European roots {sorted(_PM_SETTLED_EUROPEAN)}"
        )
    local = datetime.combine(day, time(16, 0), tzinfo=NEW_YORK)
    return local.astimezone(timezone.utc)


def years_between(as_of: datetime, end: datetime) -> float:
    """Time to expiry in years. Raises if the contract has already expired."""
    seconds = (end - as_of).total_seconds()
    if seconds <= 0:
        raise ValueError(f"already expired: as_of={as_of.isoformat()} expiry={end.isoformat()}")
    return seconds / (DAYS_PER_YEAR * 86400.0)
