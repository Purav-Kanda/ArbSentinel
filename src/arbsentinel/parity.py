"""Put-call parity for European options, in spot-free "forward interval" form.

Math. For a European call C and put P on the same strike K and expiry T:

    C - P = e^(-rT) * (F - K)          F = the forward price of the underlying

Dividends and borrow costs are all absorbed into F, so we never need spot or a
dividend yield. Solving for F at each strike gives one estimate per strike, and
every strike must agree on the SAME F.

Tradable sides, not mid. Buying the synthetic forward (long call, short put) costs
C_ask - P_bid. Selling it (short call, long put) receives C_bid - P_ask. A single
true F therefore has to satisfy, at every strike K:

    low(K)  = K + e^(rT) * (C_bid - P_ask)   <=   F   <=   K + e^(rT) * (C_ask - P_bid) = high(K)

If strike i has low(i) > high(j) for some strike j, no single F fits both, and
this trade locks in a profit: sell the synthetic forward at i, buy it at j.
Worth e^(-rT) * (low(i) - high(j)) index points at expiry, whatever the index does.
Wide spreads make intervals wide, so they make a violation HARDER to claim; that is
how bid/ask noise is handled by construction instead of by a tuned threshold.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime

from arbsentinel.expiry import expiry_datetime, years_between
from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.models import ChainSnapshot, Quote, Right


class InvalidQuote(ValueError):
    pass


@dataclass(frozen=True)
class ForwardInterval:
    strike: float
    low: float   # F must be >= this (from selling the synthetic at its bid/ask)
    high: float  # F must be <= this (from buying the synthetic at its ask/bid)


@dataclass(frozen=True)
class SkippedStrike:
    strike: float
    reason: str  # missing_call | missing_put | call_not_two_sided | put_not_two_sided | <filter reason>


@dataclass(frozen=True)
class ParityViolation:
    sell_strike: float   # sell call + buy put here (receives `sell_low` of forward value)
    buy_strike: float    # buy call + sell put here (pays `buy_high` of forward value)
    sell_low: float
    buy_high: float
    edge_points: float   # present-value profit per 1x contract, in index points
    floor_points: float = 0.0  # the cost floor this pair had to clear


@dataclass(frozen=True)
class ScanResult:
    root: str
    expiry: date
    as_of: datetime
    tau: float
    rate: float
    intervals: list[ForwardInterval]
    skipped: list[SkippedStrike]
    violations: list[ParityViolation]
    time_unverified: int = 0  # strikes where a time filter was on but no timestamps existed

    @property
    def consensus_band(self) -> tuple[float, float] | None:
        """(largest low, smallest high). Consistent market iff the first <= second."""
        if not self.intervals:
            return None
        return max(i.low for i in self.intervals), min(i.high for i in self.intervals)


def forward_interval(call: Quote, put: Quote, strike: float, rate: float, tau: float) -> ForwardInterval:
    if tau <= 0:
        raise ValueError("tau must be positive")
    if not call.is_two_sided:
        raise InvalidQuote(f"call at K={strike} is not a two-sided, uncrossed quote")
    if not put.is_two_sided:
        raise InvalidQuote(f"put at K={strike} is not a two-sided, uncrossed quote")
    grow = math.exp(rate * tau)
    return ForwardInterval(
        strike=strike,
        low=strike + grow * (call.bid - put.ask),
        high=strike + grow * (call.ask - put.bid),
    )


def build_intervals(
    legs: dict[float, dict[Right, Quote]],
    rate: float,
    tau: float,
    leg_filter: LegFilter | None = None,
    as_of: datetime | None = None,
) -> tuple[list[ForwardInterval], list[SkippedStrike]]:
    """Intervals for every usable strike; every unusable strike is reported with why."""
    if leg_filter is not None and as_of is None:
        raise ValueError("as_of is required when a leg_filter is given")
    intervals: list[ForwardInterval] = []
    skipped: list[SkippedStrike] = []
    for strike in sorted(legs):
        pair = legs[strike]
        call, put = pair.get(Right.CALL), pair.get(Right.PUT)
        if call is None:
            skipped.append(SkippedStrike(strike, "missing_call"))
        elif put is None:
            skipped.append(SkippedStrike(strike, "missing_put"))
        elif not call.is_two_sided:
            skipped.append(SkippedStrike(strike, "call_not_two_sided"))
        elif not put.is_two_sided:
            skipped.append(SkippedStrike(strike, "put_not_two_sided"))
        elif leg_filter is not None and (why := leg_filter.pair_reason(call, put, as_of)):
            skipped.append(SkippedStrike(strike, why))
        else:
            intervals.append(forward_interval(call, put, strike, rate, tau))
    return intervals, skipped


def find_violations(
    intervals: list[ForwardInterval],
    rate: float,
    tau: float,
    min_edge: float = 0.0,
    costs: CostModel | None = None,
) -> list[ParityViolation]:
    """All strike pairs whose forward intervals do not overlap, biggest edge first.

    A pair is flagged only if its edge is STRICTLY greater than its floor, where
    floor = max(min_edge, costs.parity_floor(strike gap, tau)). Touching intervals
    are therefore never flagged.

    Search is O(n log n + k) rather than O(n^2): intervals sorted by `high`, and for
    each candidate sell side a bisect jumps straight to the buy sides that could
    possibly clear even the smallest floor. A clean chain has almost none.
    """
    if min_edge < 0:
        raise ValueError("min_edge must be >= 0")
    disc = math.exp(-rate * tau)
    smallest_floor = max(min_edge, costs.parity_base() if costs else 0.0)
    by_high = sorted(intervals, key=lambda iv: iv.high)
    highs = [iv.high for iv in by_high]

    found: list[ParityViolation] = []
    for sell in intervals:
        # edge > smallest_floor  <=>  buy.high < sell.low - smallest_floor / disc
        cutoff = sell.low - smallest_floor / disc + 1e-9  # pad: exact test below decides
        for buy in by_high[: bisect_left(highs, cutoff)]:
            if buy.strike == sell.strike:
                continue
            floor = min_edge
            if costs is not None:
                floor = max(floor, costs.parity_floor(sell.strike - buy.strike, tau))
            edge = disc * (sell.low - buy.high)
            if edge > floor:
                found.append(ParityViolation(sell.strike, buy.strike, sell.low, buy.high, edge, floor))
    return sorted(found, key=lambda v: v.edge_points, reverse=True)


def scan_expiry(
    snapshot: ChainSnapshot,
    root: str,
    expiry: date,
    rate: float,
    min_edge: float = 0.0,
    leg_filter: LegFilter | None = None,
    costs: CostModel | None = None,
) -> ScanResult:
    tau = years_between(snapshot.as_of, expiry_datetime(root, expiry))
    legs = snapshot.legs(root, expiry)
    intervals, skipped = build_intervals(legs, rate, tau, leg_filter, snapshot.as_of)
    unverified = 0
    if leg_filter is not None:
        kept = {iv.strike for iv in intervals}
        unverified = sum(
            1 for k in kept
            if leg_filter.time_checks_unverifiable(legs[k][Right.CALL], legs[k][Right.PUT])
        )
    return ScanResult(
        root=root,
        expiry=expiry,
        as_of=snapshot.as_of,
        tau=tau,
        rate=rate,
        intervals=intervals,
        skipped=skipped,
        violations=find_violations(intervals, rate, tau, min_edge, costs),
        time_unverified=unverified,
    )
