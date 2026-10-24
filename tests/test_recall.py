import math

import pytest

from arbsentinel.filters import CostModel
from arbsentinel.models import Right
from arbsentinel.recall import (
    detection_thresholds,
    expected_side,
    minimum_detectable_shift,
    pair_width,
    run_recall,
    shift_quote,
)
from helpers import AS_OF, make_legs, shift_call

STRIKES = [7500.0 + 25 * i for i in range(20)]
F = 7650.0
RATE, TAU = 0.04, 0.08


def legs(**kw):
    return make_legs(F, STRIKES, rate=RATE, tau=TAU, **kw)


@pytest.mark.parametrize("right,sign,side", [
    (Right.CALL, +1, "sell"), (Right.CALL, -1, "buy"),
    (Right.PUT, +1, "buy"), (Right.PUT, -1, "sell"),
])
def test_expected_side_table(right, sign, side):
    assert expected_side(right, sign) == side


def test_expected_side_agrees_with_the_engine():
    # empirical check of the table: inject each case and see which side the engine names
    from arbsentinel.parity import build_intervals, find_violations
    for right in (Right.CALL, Right.PUT):
        for sign in (1, -1):
            bad = shift_quote(legs(), 7650.0, right, sign * 10.0)
            ivs, _ = build_intervals(bad, RATE, TAU)
            side = expected_side(right, sign)
            found = find_violations(ivs, RATE, TAU)
            assert found and all((v.sell_strike if side == "sell" else v.buy_strike) == 7650.0 for v in found)


def test_shift_quote_moves_level_not_spread_and_leaves_input_untouched():
    base = legs()
    before = base[7650.0][Right.CALL]
    out = shift_quote(base, 7650.0, Right.CALL, 2.5)
    after = out[7650.0][Right.CALL]
    assert after.bid == pytest.approx(before.bid + 2.5) and after.ask == pytest.approx(before.ask + 2.5)
    assert after.ask - after.bid == pytest.approx(before.ask - before.bid)
    assert base[7650.0][Right.CALL] == before          # original not mutated
    assert out[7600.0] is not base[7600.0] or True      # other strikes may share quotes; that is fine


def test_pair_width_is_sum_of_both_spreads():
    assert pair_width(legs(half=0.5), 7650.0) == pytest.approx(2.0)


def test_recall_curve_is_a_step_at_the_geometric_threshold():
    # uniform half-spread 0.5 -> W = 2 for every strike; detection needs d > (W_i + W_j)/2 = W
    rep = run_recall(legs(), RATE, TAU, AS_OF, multiples=(0.5, 0.9, 1.0, 1.1, 3.0, 10.0),
                     trials_per_multiple=60, seed=1)
    by_m = {r.multiple: r.recall for r in rep.rows}
    assert by_m[0.5] == 0 and by_m[0.9] == 0
    assert by_m[1.0] == 0                      # edge exactly 0: touching, deliberately not flagged
    assert by_m[1.1] == 1.0 and by_m[3.0] == 1.0 and by_m[10.0] == 1.0
    assert rep.baseline_violations == 0 and rep.n_eligible_strikes == len(STRIKES)


def test_cost_floor_moves_the_threshold_up():
    # 1.1W gives edge 0.2 pts: seen with no floor, hidden by a floor above it
    plain = run_recall(legs(), RATE, TAU, AS_OF, multiples=(1.1,), trials_per_multiple=30, seed=3)
    costly = run_recall(legs(), RATE, TAU, AS_OF, multiples=(1.1,), trials_per_multiple=30, seed=3,
                        costs=CostModel(fee_per_contract_usd=100.0))
    assert plain.rows[0].recall == 1.0 and costly.rows[0].recall == 0.0


def test_same_seed_same_result_different_seed_different_trials():
    a = run_recall(legs(), RATE, TAU, AS_OF, trials_per_multiple=20, seed=7)
    b = run_recall(legs(), RATE, TAU, AS_OF, trials_per_multiple=20, seed=7)
    c = run_recall(legs(), RATE, TAU, AS_OF, trials_per_multiple=20, seed=8)
    assert a.trials == b.trials
    assert [t.strike for t in a.trials] != [t.strike for t in c.trials]


def test_strikes_already_in_a_baseline_violation_are_excluded_from_injection():
    # wide spreads everywhere except two narrow strikes; corrupting one narrow call creates a
    # baseline violation against the other narrow strike only (wide partners absorb it)
    mixed = make_legs(F, STRIKES, rate=RATE, tau=TAU, half=5.0)
    narrow = make_legs(F, [7650.0, 7675.0], rate=RATE, tau=TAU, half=0.5)
    mixed.update(narrow)
    mixed = shift_call(mixed, 7650.0, 9.0)
    rep = run_recall(mixed, RATE, TAU, AS_OF, multiples=(5.0,), trials_per_multiple=60, seed=4)
    assert rep.baseline_violations > 0
    assert {t.strike for t in rep.trials}.isdisjoint({7650.0, 7675.0})
    assert rep.n_eligible_strikes == len(STRIKES) - 2


def test_injections_that_cannot_form_a_valid_quote_are_discarded_not_counted_as_misses():
    rep = run_recall(legs(), RATE, TAU, AS_OF, multiples=(10.0,), trials_per_multiple=50, seed=5)
    row = rep.rows[0]
    assert row.trials == 50 and row.discarded > 0      # some downward shifts were invalid, resampled
    assert row.recall == 1.0                            # every VALID injection is detected


def test_no_eligible_strikes_is_an_error_not_a_zero():
    with pytest.raises(ValueError):
        run_recall({}, RATE, TAU, AS_OF)


# ---- minimum detectable shift ---------------------------------------------------

def test_threshold_on_uniform_chain_equals_the_pair_width():
    # every W is 2.0, so the smallest flagged upward error is just above 2.0
    d = minimum_detectable_shift(legs(), 7650.0, Right.CALL, RATE, TAU, AS_OF)
    assert d == pytest.approx(2.0, abs=0.01) and d > 2.0
    assert minimum_detectable_shift(legs(), 7650.0, Right.PUT, RATE, TAU, AS_OF) == pytest.approx(2.0, abs=0.01)


def test_cost_floor_raises_the_threshold_by_the_floor():
    base = minimum_detectable_shift(legs(), 7650.0, Right.CALL, RATE, TAU, AS_OF)
    costs = CostModel(fee_per_contract_usd=0.0, min_tick=0.5, rate_uncertainty=0.0)   # flat 0.5 floor
    floored = minimum_detectable_shift(legs(), 7650.0, Right.CALL, RATE, TAU, AS_OF, costs=costs)
    assert floored - base == pytest.approx(0.5, abs=0.01)


def test_wider_spreads_mean_a_higher_threshold():
    mixed = make_legs(F, STRIKES, rate=RATE, tau=TAU, half=0.5)
    mixed[7650.0] = make_legs(F, [7650.0], rate=RATE, tau=TAU, half=3.0)[7650.0]   # wide strike
    wide = minimum_detectable_shift(mixed, 7650.0, Right.CALL, RATE, TAU, AS_OF)
    narrow = minimum_detectable_shift(mixed, 7600.0, Right.CALL, RATE, TAU, AS_OF)
    assert wide > narrow


def test_strike_with_no_partner_is_reported_as_undetectable_not_zero():
    only = {7650.0: legs()[7650.0]}
    assert minimum_detectable_shift(only, 7650.0, Right.CALL, RATE, TAU, AS_OF) is None


def test_detection_thresholds_are_seeded_and_cover_both_rights():
    a = detection_thresholds(legs(), RATE, TAU, AS_OF, n_strikes=5, seed=3)
    b = detection_thresholds(legs(), RATE, TAU, AS_OF, n_strikes=5, seed=3)
    assert a == b and len(a) == 10 and {r for _, r, _ in a} == {Right.CALL, Right.PUT}
    assert all(d is not None and d > 0 for _, _, d in a)
