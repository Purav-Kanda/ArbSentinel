"""Vertical-spread bounds that are valid for AMERICAN options (inequality form).

Why not parity. The European equality C - P = e^(-rT)(F - K) needs the holder to be
unable to exercise early. An American option can be exercised any time, so parity only
becomes an inequality, and with dividends even the discounted European inequalities can
fail. The mistake to avoid is applying the European formula and calling it done.

What does hold for American options on any underlying, dividends or not, for strikes
K1 < K2 (each argued by a dominance/no-arbitrage trade that survives early exercise):

    calls   C(K1) >= C(K2)                  lower strike call is worth at least as much
            C(K1) - C(K2) <= K2 - K1        a call spread can't pay more than its width
    puts    P(K2) >= P(K1)                  higher strike put is worth at least as much
            P(K2) - P(K1) <= K2 - K1

Note the width K2 - K1 is NOT discounted by e^(-rT): early exercise could happen right
away, so the clean discounted bound is not safe for American options. Consequence: these
bounds are weaker (looser) than the European ones, so this check catches fewer
violations. That is the honest price of being correct. It also needs no interest rate.

Tradable sides, same rule as parity: the trade that exploits a bound buys at the ask and
sells at the bid, and the edge is what is left after crossing the spread.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.models import Quote, Right


class Bound(str, Enum):
    CALL_MONOTONE = "call_monotone"   # C(K1) >= C(K2)
    CALL_SLOPE = "call_slope"         # C(K1) - C(K2) <= K2 - K1
    PUT_MONOTONE = "put_monotone"     # P(K2) >= P(K1)
    PUT_SLOPE = "put_slope"           # P(K2) - P(K1) <= K2 - K1


@dataclass(frozen=True)
class VerticalViolation:
    bound: Bound
    low_strike: float
    high_strike: float
    edge_points: float          # profit per share, after crossing both spreads
    floor_points: float = 0.0


@dataclass(frozen=True)
class SkippedLeg:
    right: Right
    strike: float
    reason: str


def _usable(
    legs: dict[float, dict[Right, Quote]],
    right: Right,
    leg_filter: LegFilter | None,
    as_of: datetime | None,
) -> tuple[list[tuple[float, Quote]], list[SkippedLeg]]:
    if leg_filter is not None and as_of is None:
        raise ValueError("as_of is required when a leg_filter is given")
    good: list[tuple[float, Quote]] = []
    skipped: list[SkippedLeg] = []
    for strike in sorted(legs):
        quote = legs[strike].get(right)
        if quote is None:
            continue  # a missing leg on one side is normal for single names, not worth reporting
        if not quote.is_two_sided:
            skipped.append(SkippedLeg(right, strike, "not_two_sided"))
        elif leg_filter is not None and (why := leg_filter.quote_reason(quote, as_of)):
            skipped.append(SkippedLeg(right, strike, why))
        else:
            good.append((strike, quote))
    return good, skipped


def find_vertical_violations(
    legs: dict[float, dict[Right, Quote]],
    min_edge: float = 0.0,
    leg_filter: LegFilter | None = None,
    as_of: datetime | None = None,
    costs: CostModel | None = None,
) -> tuple[list[VerticalViolation], list[SkippedLeg]]:
    """Check every strike pair, per right. Returns (violations by edge desc, skipped legs)."""
    if min_edge < 0:
        raise ValueError("min_edge must be >= 0")
    floor = max(min_edge, costs.vertical_floor() if costs else 0.0)
    found: list[VerticalViolation] = []
    skipped: list[SkippedLeg] = []

    def keep(bound: Bound, lo: float, hi: float, edge: float) -> None:
        if edge > floor:
            found.append(VerticalViolation(bound, lo, hi, edge, floor))

    calls, sk = _usable(legs, Right.CALL, leg_filter, as_of)
    skipped += sk
    for i, (k1, c1) in enumerate(calls):
        for k2, c2 in calls[i + 1:]:
            # buy the K1 call at its ask, sell the K2 call at its bid: should never profit
            keep(Bound.CALL_MONOTONE, k1, k2, c2.bid - c1.ask)
            # sell the K1 call at its bid, buy the K2 call at its ask: receipts must not top the width
            keep(Bound.CALL_SLOPE, k1, k2, c1.bid - c2.ask - (k2 - k1))

    puts, sk = _usable(legs, Right.PUT, leg_filter, as_of)
    skipped += sk
    for i, (k1, p1) in enumerate(puts):
        for k2, p2 in puts[i + 1:]:
            # buy the K2 put at its ask, sell the K1 put at its bid: should never profit
            keep(Bound.PUT_MONOTONE, k1, k2, p1.bid - p2.ask)
            # sell the K2 put at its bid, buy the K1 put at its ask: receipts must not top the width
            keep(Bound.PUT_SLOPE, k1, k2, p2.bid - p1.ask - (k2 - k1))

    return sorted(found, key=lambda v: v.edge_points, reverse=True), skipped
