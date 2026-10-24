"""Synthetic-injection recall test for the parity detector.

Idea. Take a REAL chain with no violations, corrupt one option's price by a known
amount, and check whether the detector flags exactly that strike on the expected side.
Repeat with many random strikes at several corruption sizes.

What this does and does not measure (read before quoting any number from it):
  * It measures whether the code detects an inconsistency of a known size once it is
    clear of the noise and cost floors. Recall is therefore mostly a function of the
    injection size relative to the spread, which is why results are reported as a
    CURVE over size, never as one headline number.
  * It does NOT measure how often real market violations occur or whether the
    detector's flags are real. That is precision, and needs a labelled real window.

Size unit. The injection is `multiple` times the strike's own "pair width"
W = (call ask - call bid) + (put ask - put bid), shifting the call or put bid and ask
together (the spread itself is unchanged; only the level is wrong). Each forward
interval is W wide (W = sum of the two bid/ask spreads). On an idealised chain where
every strike has the same W and the same forward, a shift d is detected exactly when
d > W, so recall is a step at 1. On a REAL chain intervals differ in width and sit at
different distances from the consensus band, so the step is smeared: some strikes are
caught below 1x, a few are missed just above it. `detection_thresholds` therefore also
reports, per strike, the smallest upward error in index points that gets flagged.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime

from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.models import Quote, Right
from arbsentinel.parity import build_intervals, find_violations

DEFAULT_MULTIPLES = (0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0)

Legs = dict[float, dict[Right, Quote]]


@dataclass(frozen=True)
class Trial:
    strike: float
    right: Right
    sign: int               # +1 = price pushed up, -1 = pushed down
    delta: float            # absolute shift in index points
    expected_side: str      # "sell" or "buy": which side of a flagged pair must be this strike
    detected: bool


@dataclass(frozen=True)
class RecallRow:
    multiple: float
    trials: int
    detected: int
    discarded: int = 0   # injections that could not form a valid quote (bid <= 0) and were resampled

    @property
    def recall(self) -> float:
        return self.detected / self.trials if self.trials else float("nan")


@dataclass(frozen=True)
class RecallReport:
    n_usable_strikes: int
    n_eligible_strikes: int       # usable and not already part of a baseline violation
    baseline_violations: int
    seed: int
    rows: list[RecallRow]
    trials: list[Trial]


def expected_side(right: Right, sign: int) -> str:
    """Which side of a flagged pair the corrupted strike must appear on.

    Call too rich  -> synthetic forward (long call, short put) too expensive -> SELL it.
    Put too rich   -> synthetic forward too cheap                            -> BUY it.
    Cheap is the mirror image.
    """
    rich = sign > 0
    if right is Right.CALL:
        return "sell" if rich else "buy"
    return "buy" if rich else "sell"


def shift_quote(legs: Legs, strike: float, right: Right, delta: float) -> Legs:
    """Copy of `legs` with one option's bid and ask both moved by `delta`."""
    out = {k: dict(v) for k, v in legs.items()}
    q = out[strike][right]
    out[strike][right] = Quote(q.bid + delta, q.ask + delta, q.bid_size, q.ask_size,
                               q.last_trade_time, q.quote_time)
    return out


def pair_width(legs: Legs, strike: float) -> float:
    c, p = legs[strike][Right.CALL], legs[strike][Right.PUT]
    return (c.ask - c.bid) + (p.ask - p.bid)


def run_recall(
    legs: Legs,
    rate: float,
    tau: float,
    as_of: datetime,
    multiples: tuple[float, ...] = DEFAULT_MULTIPLES,
    trials_per_multiple: int = 100,
    seed: int = 0,
    leg_filter: LegFilter | None = None,
    costs: CostModel | None = None,
    min_edge: float = 0.0,
) -> RecallReport:
    rng = random.Random(seed)
    intervals, _ = build_intervals(legs, rate, tau, leg_filter, as_of)
    usable = [iv.strike for iv in intervals]
    baseline = find_violations(intervals, rate, tau, min_edge, costs)
    dirty = {v.sell_strike for v in baseline} | {v.buy_strike for v in baseline}
    eligible = [k for k in usable if k not in dirty]
    if not eligible:
        raise ValueError("no eligible strikes: chain has no usable clean strikes to inject into")

    trials: list[Trial] = []
    rows: list[RecallRow] = []
    for m in multiples:
        hits = done = discarded = 0
        while done < trials_per_multiple:
            strike = rng.choice(eligible)
            right = rng.choice((Right.CALL, Right.PUT))
            sign = rng.choice((1, -1))
            delta = m * pair_width(legs, strike)
            corrupted = shift_quote(legs, strike, right, sign * delta)
            if corrupted[strike][right].bid <= 0:
                # pushing a price down can't go below zero; that is not a testable injection
                discarded += 1
                if discarded > 50 * trials_per_multiple:
                    raise ValueError(f"multiple {m} produces almost only invalid quotes; lower it")
                continue
            ivs, _ = build_intervals(corrupted, rate, tau, leg_filter, as_of)
            side = expected_side(right, sign)
            flagged = find_violations(ivs, rate, tau, min_edge, costs)
            detected = any(
                (v.sell_strike if side == "sell" else v.buy_strike) == strike for v in flagged
            )
            hits += detected
            done += 1
            trials.append(Trial(strike, right, sign, delta, side, detected))
        rows.append(RecallRow(m, done, hits, discarded))
    return RecallReport(len(usable), len(eligible), len(baseline), seed, rows, trials)


def _flagged_on_side(legs, strike, side, rate, tau, as_of, leg_filter, costs, min_edge) -> bool:
    ivs, _ = build_intervals(legs, rate, tau, leg_filter, as_of)
    return any(
        (v.sell_strike if side == "sell" else v.buy_strike) == strike
        for v in find_violations(ivs, rate, tau, min_edge, costs)
    )


def minimum_detectable_shift(
    legs: Legs,
    strike: float,
    right: Right,
    rate: float,
    tau: float,
    as_of: datetime,
    leg_filter: LegFilter | None = None,
    costs: CostModel | None = None,
    min_edge: float = 0.0,
    tol: float = 1e-3,
) -> float | None:
    """Smallest UPWARD price error (index points) at this strike/right that gets flagged.

    Found by bisection on the real engine, so it includes every floor and filter. Upward
    shifts always form valid quotes, and detection only gets easier as the shift grows,
    which is what makes bisection valid. None means nothing up to a very large shift is
    caught (e.g. the strike has no usable partner).
    """
    side = expected_side(right, +1)

    def hit(d: float) -> bool:
        return _flagged_on_side(shift_quote(legs, strike, right, d), strike, side,
                                rate, tau, as_of, leg_filter, costs, min_edge)

    ivs, _ = build_intervals(legs, rate, tau, leg_filter, as_of)
    hi = max(1.0, 2.0 * max(iv.high - iv.low for iv in ivs)) if ivs else 1.0
    if not hit(hi):
        return None
    lo = 0.0
    while hi - lo > tol:
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if hit(mid) else (mid, hi)
    return hi


def detection_thresholds(
    legs: Legs,
    rate: float,
    tau: float,
    as_of: datetime,
    n_strikes: int = 60,
    seed: int = 0,
    leg_filter: LegFilter | None = None,
    costs: CostModel | None = None,
    min_edge: float = 0.0,
) -> list[tuple[float, Right, float | None]]:
    """(strike, right, smallest detectable upward error) for a seeded sample of strikes."""
    rng = random.Random(seed)
    ivs, _ = build_intervals(legs, rate, tau, leg_filter, as_of)
    strikes = sorted(iv.strike for iv in ivs)
    sample = sorted(rng.sample(strikes, min(n_strikes, len(strikes))))
    return [
        (k, right, minimum_detectable_shift(legs, k, right, rate, tau, as_of, leg_filter, costs, min_edge))
        for k in sample for right in (Right.CALL, Right.PUT)
    ]
