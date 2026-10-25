"""Diagnostic: does the option-implied forward curve line up with the quoted spot?

This is NOT a violation detector. The main engine is deliberately spot-free (see
parity.py). This check exists because of an unexplained finding on 2026-10-23: the
forwards implied by SPXW options across 19 expiries lay on a smooth curve
F(T) = S0 * e^(c*T) whose fitted S0 sat 8.4 index points (about 11 bp) above the quoted
spot. Run it during market hours to see whether that gap is a feature of the data or an
after-hours artifact.

Method. For each expiry in the window, estimate the forward as the median midpoint of the
forward intervals of near-the-money strikes (a diagnostic may use midpoints; a violation
claim may not). Then fit ln F = ln S0 + c*T by least squares across expiries. c is
(r - q), so q = r - c is the implied dividend yield, which should look like a plausible
SPX yield if the curve is sound.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median

from arbsentinel.expiry import expiry_datetime, years_between
from arbsentinel.filters import LegFilter
from arbsentinel.models import ChainSnapshot
from arbsentinel.parity import build_intervals


@dataclass(frozen=True)
class SpotCheck:
    n_expiries: int
    spot: float
    fitted_spot: float
    carry: float             # fitted r - q
    implied_q: float         # rate - carry
    max_residual: float      # largest |observed forward - fitted curve|, index points
    atm_half_width: float    # median half-width of the near-the-money intervals, for scale

    @property
    def gap_points(self) -> float:
        return self.fitted_spot - self.spot

    @property
    def gap_bp(self) -> float:
        return (self.fitted_spot / self.spot - 1.0) * 1e4


def fit_log_linear(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Least squares of ln F on T. Returns (S0, carry) with F ~ S0 * exp(carry * T)."""
    if len(points) < 3:
        raise ValueError("need at least 3 expiries to fit a curve")
    xs = [t for t, _ in points]
    ys = [math.log(f) for _, f in points]
    if max(xs) - min(xs) < 1e-9:   # not "== 0": the mean of identical floats can differ in the last bit
        raise ValueError("all expiries have the same time to expiry")
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    return math.exp(my - slope * mx), slope


def spot_check(
    snapshot: ChainSnapshot,
    root: str,
    rate: float,
    min_days: float = 15.0,
    max_days: float = 55.0,
    moneyness: float = 0.03,
    min_strikes: int = 5,
    leg_filter: LegFilter | None = None,
) -> SpotCheck:
    if snapshot.spot is None:
        raise ValueError("snapshot has no spot price")
    leg_filter = leg_filter if leg_filter is not None else LegFilter()
    points: list[tuple[float, float]] = []
    half_widths: list[float] = []
    for day in snapshot.expiries(root):
        days_left = (expiry_datetime(root, day) - snapshot.as_of).total_seconds() / 86400
        if not (min_days <= days_left <= max_days):   # also skips weeklies that expired today
            continue
        tau = years_between(snapshot.as_of, expiry_datetime(root, day))
        intervals, _ = build_intervals(snapshot.legs(root, day), rate, tau, leg_filter, snapshot.as_of)
        near = [iv for iv in intervals if abs(iv.strike / snapshot.spot - 1) <= moneyness]
        if len(near) < min_strikes:
            continue
        points.append((tau, median((iv.low + iv.high) / 2 for iv in near)))
        half_widths.extend((iv.high - iv.low) / 2 for iv in near)
    s0, carry = fit_log_linear(points)
    residual = max(abs(f - s0 * math.exp(carry * t)) for t, f in points)
    return SpotCheck(len(points), snapshot.spot, s0, carry, rate - carry, residual, median(half_widths))
