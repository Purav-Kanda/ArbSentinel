import math

import pytest
from helpers import AS_OF

from arbsentinel.american import Bound, find_vertical_violations
from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.models import Quote, Right


def legs_from(calls=None, puts=None):
    """{strike: (bid, ask)} for each right -> legs dict with size 10 everywhere."""
    out = {}
    for right, table in ((Right.CALL, calls or {}), (Right.PUT, puts or {})):
        for k, (b, a) in table.items():
            out.setdefault(k, {})[right] = Quote(b, a, 10, 10)
    return out


CLEAN_CALLS = {100.0: (14.9, 15.1), 105.0: (11.4, 11.6), 110.0: (8.4, 8.6)}
CLEAN_PUTS = {100.0: (2.9, 3.1), 105.0: (5.4, 5.6), 110.0: (8.9, 9.1)}


def only(violations, bound):
    return [v for v in violations if v.bound == bound]


def test_clean_american_chain_has_no_violations():
    found, skipped = find_vertical_violations(legs_from(CLEAN_CALLS, CLEAN_PUTS))
    assert found == [] and skipped == []


def test_call_monotone_violation_edge_by_hand():
    # higher-strike call bid 8.0 above lower-strike call ask 7.0: buy 100c @7, sell 105c @8 -> +1
    found, _ = find_vertical_violations(legs_from(calls={100.0: (6.8, 7.0), 105.0: (8.0, 8.2)}))
    assert len(found) == 1 and found[0].bound is Bound.CALL_MONOTONE
    assert found[0].edge_points == pytest.approx(1.0)
    assert (found[0].low_strike, found[0].high_strike) == (100.0, 105.0)


def test_call_slope_violation_edge_by_hand():
    # sell 100c @20, buy 105c @12: receive 8 for a spread that can cost at most 5 -> +3
    found, _ = find_vertical_violations(legs_from(calls={100.0: (20.0, 20.2), 105.0: (11.8, 12.0)}))
    assert [v.bound for v in found] == [Bound.CALL_SLOPE]
    assert found[0].edge_points == pytest.approx(3.0)


def test_put_monotone_violation_edge_by_hand():
    # lower-strike put bid 6 above higher-strike put ask 4: sell 100p @6, buy 105p @4 -> +2
    found, _ = find_vertical_violations(legs_from(puts={100.0: (6.0, 6.2), 105.0: (3.8, 4.0)}))
    assert [v.bound for v in found] == [Bound.PUT_MONOTONE]
    assert found[0].edge_points == pytest.approx(2.0)


def test_put_slope_violation_edge_by_hand():
    # sell 105p @15, buy 100p @8: receive 7... must be <= width 5 -> +2
    found, _ = find_vertical_violations(legs_from(puts={100.0: (7.8, 8.0), 105.0: (15.0, 15.2)}))
    assert [v.bound for v in found] == [Bound.PUT_SLOPE]
    assert found[0].edge_points == pytest.approx(2.0)


def test_spread_inside_the_width_is_not_discounted_for_american_options():
    # call spread worth 4.95 on width 5. A European bound with r=5%, T=1 would be
    # 5*e^-0.05 = 4.756 and would (wrongly, for American) flag this. We must not.
    legs = legs_from(calls={100.0: (14.95, 14.95), 105.0: (9.9, 10.0)})
    european_discounted = 5 * math.exp(-0.05)
    assert european_discounted < 14.95 - 10.0
    found, _ = find_vertical_violations(legs)
    assert found == []


def test_quotes_that_overlap_within_their_spreads_are_noise_not_violations():
    # mids are inverted (8.0 vs 8.075) but 105c bid 7.95 < 100c ask 8.1: nothing tradable
    found, _ = find_vertical_violations(legs_from(calls={100.0: (7.9, 8.1), 105.0: (7.95, 8.2)}))
    assert found == []


def test_only_lower_to_higher_strike_pairs_are_checked_once():
    calls = {100.0: (6.8, 7.0), 105.0: (8.0, 8.2), 110.0: (9.0, 9.2)}
    found, _ = find_vertical_violations(legs_from(calls=calls))
    pairs = sorted((v.low_strike, v.high_strike) for v in only(found, Bound.CALL_MONOTONE))
    assert pairs == [(100.0, 105.0), (100.0, 110.0), (105.0, 110.0)]
    assert all(v.low_strike < v.high_strike for v in found)


def test_unusable_legs_are_skipped_and_reported():
    legs = legs_from(calls={100.0: (0.0, 7.0), 105.0: (6.0, 5.0), 110.0: (4.0, 4.2)})
    found, skipped = find_vertical_violations(legs)
    assert found == []
    assert {(s.strike, s.reason) for s in skipped} == {(100.0, "not_two_sided"), (105.0, "not_two_sided")}


def test_size_filter_applies_to_vertical_checks():
    legs = legs_from(calls={100.0: (6.8, 7.0), 105.0: (8.0, 8.2)})
    legs[105.0][Right.CALL] = Quote(8.0, 8.2, 0, 0)
    found, skipped = find_vertical_violations(legs, leg_filter=LegFilter(), as_of=AS_OF)
    assert found == [] and skipped[0].reason == "size_below_min"
    with pytest.raises(ValueError):
        find_vertical_violations(legs, leg_filter=LegFilter())


def test_min_edge_and_cost_floor_are_strict():
    legs = legs_from(calls={100.0: (6.8, 7.0), 105.0: (8.0, 8.2)})  # edge exactly 1.0
    assert len(find_vertical_violations(legs, min_edge=0.99)[0]) == 1
    assert find_vertical_violations(legs, min_edge=1.0)[0] == []
    big_fee = CostModel(fee_per_contract_usd=100.0)   # 2 legs * $100 / 100 + tick = 2.05
    assert find_vertical_violations(legs, costs=big_fee)[0] == []
    found, _ = find_vertical_violations(legs, costs=CostModel())
    assert found[0].floor_points == pytest.approx(CostModel().vertical_floor())


def test_violations_sorted_and_negative_min_edge_rejected():
    legs = legs_from(calls={100.0: (6.8, 7.0), 105.0: (8.0, 8.2), 110.0: (12.0, 12.2)})
    found, _ = find_vertical_violations(legs)
    edges = [v.edge_points for v in found]
    assert edges == sorted(edges, reverse=True)
    with pytest.raises(ValueError):
        find_vertical_violations(legs, min_edge=-0.1)
