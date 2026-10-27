import math
from datetime import date

import pytest
from helpers import AS_OF, make_legs, shift_call

from arbsentinel.expiry import UnsupportedRootError, expiry_datetime
from arbsentinel.models import ChainSnapshot, Contract, Quote, Right
from arbsentinel.parity import (
    ForwardInterval,
    InvalidQuote,
    build_intervals,
    find_violations,
    forward_interval,
    scan_expiry,
)

STRIKES = [7600.0, 7625.0, 7650.0, 7675.0, 7700.0]
F = 7650.0


# ---- forward_interval: the math, checked by hand --------------------------------

def test_interval_hand_computed_zero_rate():
    call, put = Quote(12, 13), Quote(4, 5)
    iv = forward_interval(call, put, strike=100.0, rate=0.0, tau=1.0)
    assert iv.low == 100 + (12 - 5) == 107   # sell synthetic: call at bid, put at ask
    assert iv.high == 100 + (13 - 4) == 109  # buy synthetic: call at ask, put at bid


def test_interval_scales_by_e_to_rT():
    call, put = Quote(12, 13), Quote(4, 5)
    iv = forward_interval(call, put, strike=100.0, rate=math.log(2), tau=1.0)  # e^(rT) = 2
    assert iv.low == pytest.approx(100 + 2 * 7)
    assert iv.high == pytest.approx(100 + 2 * 9)


def test_interval_uses_tradable_sides_not_mid():
    # mid-based forward would be 100 + (12.5 - 4.5) = 108, strictly inside [107, 109]
    iv = forward_interval(Quote(12, 13), Quote(4, 5), 100.0, 0.0, 1.0)
    assert iv.low < 108 < iv.high


def test_interval_contains_true_forward_for_consistent_quotes():
    legs = make_legs(F, STRIKES, rate=0.04, tau=0.08)
    for k, pair in legs.items():
        iv = forward_interval(pair[Right.CALL], pair[Right.PUT], k, 0.04, 0.08)
        assert iv.low < F < iv.high


@pytest.mark.parametrize("bad", [Quote(0.0, 5.0), Quote(5.0, 0.0), Quote(6.0, 5.0)])
def test_forward_interval_rejects_unusable_quotes(bad):
    good = Quote(4, 5)
    with pytest.raises(InvalidQuote):
        forward_interval(bad, good, 100.0, 0.0, 1.0)
    with pytest.raises(InvalidQuote):
        forward_interval(good, bad, 100.0, 0.0, 1.0)


def test_forward_interval_rejects_non_positive_tau():
    with pytest.raises(ValueError):
        forward_interval(Quote(1, 2), Quote(1, 2), 100.0, 0.0, 0.0)


# ---- build_intervals: skipping is explicit --------------------------------------

def test_build_intervals_reports_why_each_strike_was_skipped():
    legs = make_legs(F, [7600.0, 7625.0, 7650.0, 7675.0, 7700.0])
    del legs[7600.0][Right.PUT]
    del legs[7625.0][Right.CALL]
    legs[7650.0][Right.CALL] = Quote(0.0, 3.0)   # no bid
    legs[7675.0][Right.PUT] = Quote(9.0, 8.0)    # crossed
    intervals, skipped = build_intervals(legs, 0.0, 0.08)
    assert [i.strike for i in intervals] == [7700.0]
    assert {s.strike: s.reason for s in skipped} == {
        7600.0: "missing_put", 7625.0: "missing_call",
        7650.0: "call_not_two_sided", 7675.0: "put_not_two_sided",
    }


# ---- find_violations: detection, direction, size --------------------------------

def _violations(legs, rate=0.04, tau=0.08, min_edge=0.0):
    intervals, _ = build_intervals(legs, rate, tau)
    return find_violations(intervals, rate, tau, min_edge)


def test_clean_chain_has_no_violations():
    assert _violations(make_legs(F, STRIKES, rate=0.04)) == []


def test_rich_call_is_flagged_as_the_sell_side_with_exact_edge():
    # Shifting one call by d moves both ends of its interval by d*e^(rT). With every
    # leg half-spread h, a clean pair's gap is 4h, so edge = d - 4h = 3 - 2 = 1.
    legs = shift_call(make_legs(F, STRIKES, rate=0.04), 7650.0, 3.0)
    found = _violations(legs)
    assert len(found) == len(STRIKES) - 1
    assert all(v.sell_strike == 7650.0 for v in found)
    assert all(v.edge_points == pytest.approx(1.0) for v in found)


def test_cheap_call_is_flagged_as_the_buy_side():
    legs = shift_call(make_legs(F, STRIKES, rate=0.04), 7650.0, -3.0)
    found = _violations(legs)
    assert len(found) == len(STRIKES) - 1
    assert all(v.buy_strike == 7650.0 for v in found)


def test_mispricing_smaller_than_the_spread_is_not_flagged():
    # d = 1.5 < 4h = 2: the quotes' own width explains it, so it is noise.
    legs = shift_call(make_legs(F, STRIKES, rate=0.04), 7650.0, 1.5)
    assert _violations(legs) == []


def test_intervals_that_only_touch_are_not_a_violation():
    # r = 0 and halves keep the arithmetic exact: d = 4h = 2.0 gives edge == 0.
    legs = shift_call(make_legs(F, STRIKES, rate=0.0), 7650.0, 2.0)
    assert _violations(legs, rate=0.0) == []


def test_min_edge_is_a_strict_floor():
    legs = shift_call(make_legs(F, STRIKES, rate=0.0), 7650.0, 3.0)  # edge 1.0
    assert len(_violations(legs, rate=0.0, min_edge=0.9)) == 4
    assert _violations(legs, rate=0.0, min_edge=1.0) == []
    assert _violations(legs, rate=0.0, min_edge=2.0) == []


def test_violations_are_sorted_largest_edge_first():
    legs = shift_call(make_legs(F, STRIKES, rate=0.0), 7600.0, 5.0)
    legs = shift_call(legs, 7700.0, 3.0)
    edges = [v.edge_points for v in _violations(legs, rate=0.0)]
    assert edges == sorted(edges, reverse=True)
    assert edges[0] == pytest.approx(3.0)


def test_negative_min_edge_rejected():
    with pytest.raises(ValueError):
        find_violations([], 0.0, 0.1, min_edge=-1.0)


def test_single_strike_cannot_violate_itself():
    assert find_violations([ForwardInterval(100.0, 107.0, 109.0)], 0.0, 1.0) == []


# ---- scan_expiry: end to end on a snapshot --------------------------------------

def _snapshot(legs, root="SPXW", expiry=date(2026, 11, 20)):
    quotes = {Contract(root, expiry, r, k): q for k, pair in legs.items() for r, q in pair.items()}
    return ChainSnapshot(as_of=AS_OF, spot=F, quotes=quotes)


def test_scan_expiry_finds_injected_violation_and_reports_band():
    legs = shift_call(make_legs(F, STRIKES, rate=0.04), 7650.0, 3.0)
    res = scan_expiry(_snapshot(legs), "SPXW", date(2026, 11, 20), rate=0.04)
    assert len(res.violations) == 4
    low, high = res.consensus_band
    assert low > high  # inconsistent market: no single forward fits


def test_scan_expiry_clean_chain_band_is_consistent():
    res = scan_expiry(_snapshot(make_legs(F, STRIKES, rate=0.04)), "SPXW", date(2026, 11, 20), 0.04)
    low, high = res.consensus_band
    assert res.violations == [] and low <= F <= high
    expected_tau = (expiry_datetime("SPXW", date(2026, 11, 20)) - AS_OF).total_seconds() / (365 * 86400)
    assert res.tau == pytest.approx(expected_tau)


def test_scan_expiry_rejects_roots_it_cannot_model():
    snap = _snapshot(make_legs(F, STRIKES), root="SPX")
    with pytest.raises(UnsupportedRootError):
        scan_expiry(snap, "SPX", date(2026, 11, 20), 0.04)


def test_scan_expiry_rejects_expired_contracts():
    snap = _snapshot(make_legs(F, STRIKES), expiry=date(2026, 10, 22))
    with pytest.raises(ValueError):
        scan_expiry(snap, "SPXW", date(2026, 10, 22), 0.04)


def test_the_worked_example_in_the_design_doc_is_what_the_code_computes():
    """DESIGN_DECISIONS.md section 6.2 does this by hand with rate 0. If the code disagrees, the doc is wrong."""
    from arbsentinel.models import Quote
    from arbsentinel.parity import find_violations, forward_interval

    a = forward_interval(Quote(50, 51, 10, 10), Quote(49, 50, 10, 10), 7650.0, rate=0.0, tau=0.08)
    b = forward_interval(Quote(25, 26, 10, 10), Quote(75, 76, 10, 10), 7700.0, rate=0.0, tau=0.08)
    assert (a.low, a.high) == (7650.0, 7652.0)
    assert (b.low, b.high) == (7649.0, 7651.0)
    assert find_violations([a, b], rate=0.0, tau=0.08) == []                     # overlap: nothing wrong

    bad = forward_interval(Quote(29, 30, 10, 10), Quote(75, 76, 10, 10), 7700.0, rate=0.0, tau=0.08)
    assert (bad.low, bad.high) == (7653.0, 7655.0)
    (v,) = find_violations([a, bad], rate=0.0, tau=0.08)
    assert (v.sell_strike, v.buy_strike, v.edge_points) == (7700.0, 7650.0, 1.0)  # the 1 point gap
