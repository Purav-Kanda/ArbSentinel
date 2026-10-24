import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.models import Quote, Right
from arbsentinel.parity import ForwardInterval, build_intervals, find_violations
from helpers import AS_OF, make_legs, shift_call

T0 = AS_OF


def q(size=10, at=None):
    return Quote(9.0, 10.0, size, size, quote_time=at)


# ---- LegFilter ------------------------------------------------------------------

def test_size_filter_boundary():
    f = LegFilter(min_size=1)
    assert f.quote_reason(Quote(9, 10, 1, 1), T0) is None
    assert f.quote_reason(Quote(9, 10, 0, 5), T0) == "size_below_min"
    assert f.quote_reason(Quote(9, 10, 5, 0), T0) == "size_below_min"


def test_stale_quote_boundary_is_inclusive_of_the_limit():
    f = LegFilter(max_quote_age_s=2.0)
    assert f.quote_reason(q(at=T0 - timedelta(seconds=2.0)), T0) is None       # exactly at limit
    assert f.quote_reason(q(at=T0 - timedelta(seconds=2.001)), T0) == "stale_quote"


def test_quote_from_the_future_is_not_called_stale():
    assert LegFilter(max_quote_age_s=1.0).quote_reason(q(at=T0 + timedelta(seconds=5)), T0) is None


def test_call_put_gap_flags_desynchronised_pair():
    f = LegFilter(max_call_put_gap_s=0.5)
    call, put = q(at=T0), q(at=T0 - timedelta(seconds=0.8))
    assert f.pair_reason(call, put, T0) == "call_put_time_gap"
    assert f.pair_reason(call, q(at=T0 - timedelta(seconds=0.5)), T0) is None  # exactly at limit


def test_pair_reason_names_the_failing_leg():
    f = LegFilter(min_size=1)
    assert f.pair_reason(Quote(9, 10, 0, 0), q(), T0) == "call_size_below_min"
    assert f.pair_reason(q(), Quote(9, 10, 0, 0), T0) == "put_size_below_min"


def test_time_filters_cannot_run_without_timestamps_and_say_so():
    f = LegFilter(max_call_put_gap_s=0.5)
    call, put = q(at=None), q(at=None)
    assert f.pair_reason(call, put, T0) is None            # no basis to reject
    assert f.time_checks_unverifiable(call, put) is True   # but it must be reported
    assert LegFilter().time_checks_unverifiable(call, put) is False  # nothing requested


def test_build_intervals_applies_filter_and_requires_as_of():
    legs = make_legs(7650.0, [7600.0, 7650.0])
    legs[7600.0][Right.CALL] = Quote(69.5, 70.5, 0, 0)
    intervals, skipped = build_intervals(legs, 0.0, 0.08, LegFilter(), T0)
    assert [i.strike for i in intervals] == [7650.0]
    assert skipped[0].reason == "call_size_below_min"
    with pytest.raises(ValueError):
        build_intervals(legs, 0.0, 0.08, LegFilter())


# ---- CostModel ------------------------------------------------------------------

def test_cost_floor_components_hand_computed():
    c = CostModel(fee_per_contract_usd=0.50, multiplier=100, min_tick=0.05, rate_uncertainty=0.01)
    assert c.fees_points(4) == pytest.approx(0.02)          # 4 legs * $0.50 / 100
    assert c.parity_base() == pytest.approx(0.07)           # fees + one tick
    assert c.parity_floor(strike_gap=100, tau=0.5) == pytest.approx(0.07 + 0.01 * 0.5 * 100)
    assert c.parity_floor(-100, 0.5) == c.parity_floor(100, 0.5)  # symmetric in the gap
    assert c.vertical_floor() == pytest.approx(0.01 + 0.05)  # 2 legs, no rate term


def test_cost_floor_suppresses_an_edge_that_beats_zero_but_not_costs():
    legs = shift_call(make_legs(7650.0, [7600.0, 7650.0, 7700.0], rate=0.0), 7650.0, 2.04)  # edge 0.04
    iv, _ = build_intervals(legs, 0.0, 0.08)
    assert len(find_violations(iv, 0.0, 0.08)) == 2                       # raw: flagged
    assert find_violations(iv, 0.0, 0.08, costs=CostModel()) == []         # floor ~0.07+: not flagged


def test_floor_grows_with_strike_distance():
    # same raw edge (0.5), but the far partner must clear a bigger rate-uncertainty term
    c = CostModel(fee_per_contract_usd=0, min_tick=0, rate_uncertainty=0.01)  # floor = 0.01*tau*gap
    near, far = ForwardInterval(100.0, 10.5, 11.0), ForwardInterval(110.0, 9.0, 10.0)
    # sell near (low 10.5) vs buy far (high 10.0): edge 0.5 over gap 10 -> floor 0.01*1*10=0.1 -> flagged
    assert len(find_violations([near, far], 0.0, 1.0, costs=c)) == 1
    far2 = ForwardInterval(1000.0, 9.0, 10.0)  # gap 900 -> floor 9.0 -> not flagged
    assert find_violations([near, far2], 0.0, 1.0, costs=c) == []


def test_violation_records_the_floor_it_cleared():
    legs = shift_call(make_legs(7650.0, [7600.0, 7650.0], rate=0.0), 7650.0, 6.0)
    iv, _ = build_intervals(legs, 0.0, 0.08)
    v = find_violations(iv, 0.0, 0.08, costs=CostModel())[0]
    assert v.floor_points == pytest.approx(CostModel().parity_floor(50, 0.08))
    assert v.edge_points > v.floor_points


# ---- fast pair search == brute force --------------------------------------------

def _brute(intervals, rate, tau, min_edge, costs):
    disc = math.exp(-rate * tau)
    out = set()
    for s in intervals:
        for b in intervals:
            if s.strike == b.strike:
                continue
            floor = min_edge
            if costs:
                floor = max(floor, costs.parity_floor(s.strike - b.strike, tau))
            if disc * (s.low - b.high) > floor:
                out.add((s.strike, b.strike))
    return out


@pytest.mark.parametrize("seed", range(25))
def test_fast_search_matches_brute_force_on_random_chains(seed):
    rng = random.Random(seed)
    n = rng.randint(2, 40)
    ivs = []
    for k in range(n):
        mid = rng.uniform(-3, 3)
        half = rng.uniform(0.0, 2.0)
        ivs.append(ForwardInterval(float(100 + 5 * k), mid - half, mid + half))
    rate, tau = rng.uniform(0, 0.06), rng.uniform(0.01, 1.0)
    min_edge = rng.choice([0.0, 0.1, 0.5])
    costs = rng.choice([None, CostModel(), CostModel(rate_uncertainty=0.05)])
    got = {(v.sell_strike, v.buy_strike) for v in find_violations(ivs, rate, tau, min_edge, costs)}
    assert got == _brute(ivs, rate, tau, min_edge, costs)


def test_fast_search_handles_empty_input():
    assert find_violations([], 0.0, 1.0) == []


def test_an_interval_never_pairs_with_itself_even_if_malformed():
    # low > high cannot come from a real quote, but if one ever slipped in, it must not
    # be reported as a violation against its own strike
    broken = ForwardInterval(100.0, 11.0, 10.0)
    assert find_violations([broken], 0.0, 1.0) == []
