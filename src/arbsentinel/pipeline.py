"""One place that turns a snapshot into scan results and reviewable events.

Used by both the live `scan` command and the stored-data `replay`, so the two can never
drift apart.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date

from arbsentinel.american import find_vertical_violations
from arbsentinel.expiry import expiry_datetime
from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.models import ChainSnapshot, Quote, Right
from arbsentinel.parity import ParityViolation, ScanResult, scan_expiry

# Parity is only trustworthy while a 3-month Treasury rate is a fair stand-in for the rate the
# options market is discounting at. On the 2026-10-23 snapshot the rate that made the implied
# forwards consistent was 4.38% at 98 days (18 bp above the 3-month figure, inside the cost
# floor's 25 bp allowance) but 4.60% at 159 days, 4.73% at 250 and 4.85% at 342 (40 to 65 bp
# above), and the 250 and 342 day expiries produced hundreds of "violations" that were rate error.
# 120 days sits between the two cases. It comes from ONE snapshot, so it is a guard rail, not a
# measured constant; scanning further out needs allow_long_dated and a better rate than DGS3MO.
MAX_PARITY_DAYS = 120.0


class LongDatedError(ValueError):
    """A parity scan was asked to look past the range where the rate proxy is trusted."""


def _check_tenor(days: float, allow: bool) -> None:
    if days > MAX_PARITY_DAYS and not allow:
        raise LongDatedError(
            f"{days:.0f} days out is past the {MAX_PARITY_DAYS:.0f}-day limit: the 3-month rate is a poor "
            "stand-in at that tenor, so flags there are mostly rate error. "
            "Pass --allow-long-dated to scan anyway."
        )


@dataclass(frozen=True)
class ScanConfig:
    root: str = "SPXW"
    min_days: float = 7.0       # skip expiries about to expire: tau is tiny and prices are pinned
    max_days: float = 60.0
    min_edge: float = 0.0
    leg_filter: LegFilter | None = field(default_factory=LegFilter)
    costs: CostModel | None = field(default_factory=CostModel)
    allow_long_dated: bool = False

    def __post_init__(self) -> None:
        if self.min_days > self.max_days:
            raise ValueError(f"min_days ({self.min_days:g}) is above max_days ({self.max_days:g})")
        _check_tenor(self.max_days, self.allow_long_dated)

    def fingerprint(self, rate: float) -> str:
        """Short stable id of every setting that changes what gets flagged."""
        blob = json.dumps({"cfg": asdict(self), "rate": round(rate, 6)}, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Event:
    """One flagged violation, with everything a human needs to judge it."""

    kind: str
    root: str
    expiry: date
    sell_strike: float
    buy_strike: float
    edge_points: float          # of the largest pair in the incident
    floor_points: float
    summary: str
    n_pairs: int = 1            # violating strike pairs folded into this incident


def _fmt_quote(q: Quote) -> str:
    return f"{q.bid:g}/{q.ask:g} ({q.bid_size:g}x{q.ask_size:g})"


def _fmt_leg(strike: float, legs: dict[float, dict[Right, Quote]]) -> str:
    pair = legs[strike]
    call, put = pair[Right.CALL], pair[Right.PUT]
    last = [t.strftime("%H:%M:%S") for t in (call.last_trade_time, put.last_trade_time) if t]
    return (f"K={strike:g} C {_fmt_quote(call)} P {_fmt_quote(put)}"
            f" last-trade(UTC) {'/'.join(last) if last else 'none'}")


def group_incidents(violations: list[ParityViolation]) -> list[list[ParityViolation]]:
    """Fold violating pairs that share strikes into one incident, biggest edge first.

    One mispriced option shows up as a violation against EVERY clean partner strike, so
    11 pairs can have a single cause. Counting pairs would inflate N and treat
    dependent flags as independent. Connected components over strikes (union-find) give
    one incident per cause. If two separate bad strikes both pair with the same clean
    strike they merge into one incident: that undercounts, which is the safe direction
    for a precision claim.
    """
    parent: dict[float, float] = {}

    def find(x: float) -> float:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for v in violations:
        parent[find(v.sell_strike)] = find(v.buy_strike)
    groups: dict[float, list[ParityViolation]] = {}
    for v in violations:
        groups.setdefault(find(v.sell_strike), []).append(v)
    return sorted(groups.values(), key=lambda g: max(v.edge_points for v in g), reverse=True)


def likely_culprit(group: list[ParityViolation]) -> tuple[float, int]:
    """The strike in the most pairs (ties: larger total edge). Returns (strike, pair count)."""
    count: Counter[float] = Counter()
    edge_sum: Counter[float] = Counter()
    for v in group:
        for k in (v.sell_strike, v.buy_strike):
            count[k] += 1
            edge_sum[k] += v.edge_points
    strike = max(count, key=lambda k: (count[k], edge_sum[k]))
    return strike, count[strike]


def describe_incident(group: list[ParityViolation], legs: dict[float, dict[Right, Quote]],
                      result: ScanResult) -> Event:
    top = max(group, key=lambda v: v.edge_points)
    culprit, in_pairs = likely_culprit(group)
    strikes = sorted({k for v in group for k in (v.sell_strike, v.buy_strike)})
    shown = ", ".join(f"{k:g}" for k in strikes[:8]) + (" ..." if len(strikes) > 8 else "")
    summary = (
        f"INCIDENT {len(group)} pair(s) over strikes [{shown}]; likely culprit K={culprit:g} "
        f"(in {in_pairs} pairs) | top pair: SELL {_fmt_leg(top.sell_strike, legs)} | "
        f"BUY {_fmt_leg(top.buy_strike, legs)} | edge {top.edge_points:.3f} floor "
        f"{top.floor_points:.3f} pts | T={result.tau * 365:.1f}d "
        f"| snapshot {result.as_of.strftime('%Y-%m-%d %H:%M:%S')}Z"
    )
    return Event("parity", result.root, result.expiry, top.sell_strike, top.buy_strike,
                 top.edge_points, top.floor_points, summary, len(group))


def expiries_in_window(snapshot: ChainSnapshot, cfg: ScanConfig) -> list[date]:
    out = []
    for day in snapshot.expiries(cfg.root):
        days = (expiry_datetime(cfg.root, day) - snapshot.as_of).total_seconds() / 86400
        if cfg.min_days <= days <= cfg.max_days:
            out.append(day)
    return out


def scan_snapshot(
    snapshot: ChainSnapshot, cfg: ScanConfig, rate: float, expiries: list[date] | None = None
) -> tuple[list[ScanResult], list[Event]]:
    """Scan the expiries inside the config window, or exactly `expiries` when given."""
    results, events = [], []
    for day in (expiries if expiries is not None else expiries_in_window(snapshot, cfg)):
        _check_tenor((expiry_datetime(cfg.root, day) - snapshot.as_of).total_seconds() / 86400,
                     cfg.allow_long_dated)
        res = scan_expiry(snapshot, cfg.root, day, rate, cfg.min_edge, cfg.leg_filter, cfg.costs)
        results.append(res)
        legs = snapshot.legs(cfg.root, day)
        events.extend(describe_incident(g, legs, res) for g in group_incidents(res.violations))
    return results, events


def scan_american_snapshot(
    snapshot: ChainSnapshot,
    root: str,
    min_days: int,
    max_days: int,
    min_edge: float = 0.0,
    leg_filter: LegFilter | None = None,
    costs: CostModel | None = None,
    expiries: list[date] | None = None,
):
    """Vertical-bound scan over each expiry. Returns [(expiry, violations, skipped_legs)]."""
    today = snapshot.as_of.date()
    days = expiries if expiries is not None else [
        d for d in snapshot.expiries(root) if min_days <= (d - today).days <= max_days
    ]
    out = []
    for day in days:
        found, skipped = find_vertical_violations(
            snapshot.legs(root, day), min_edge, leg_filter, snapshot.as_of, costs)
        out.append((day, found, skipped))
    return out
