import math
from datetime import date

import pytest

from arbsentinel.expiry import expiry_datetime, years_between
from arbsentinel.models import ChainSnapshot, Contract
from arbsentinel.spotcheck import fit_log_linear, spot_check
from helpers import AS_OF, make_legs

S0, CARRY, RATE = 7600.0, 0.03, 0.04
EXPIRIES = [date(2026, 11, 13), date(2026, 11, 20), date(2026, 11, 27), date(2026, 12, 4), date(2026, 12, 11)]
STRIKES = [7400.0 + 25 * i for i in range(17)]          # 7400..7800: all within 3% of spot 7600


def chain(expiries=EXPIRIES, spot=S0, carry=CARRY):
    quotes = {}
    for day in expiries:
        tau = years_between(AS_OF, expiry_datetime("SPXW", day)) if day > date(2026, 10, 23) else 0.0
        forward = S0 * math.exp(carry * tau)
        legs = make_legs(forward, STRIKES, rate=RATE, tau=max(tau, 0.01))
        for k, pair in legs.items():
            for right, q in pair.items():
                quotes[Contract("SPXW", day, right, k)] = q
    return ChainSnapshot(as_of=AS_OF, spot=spot, quotes=quotes)


def test_fit_recovers_exact_parameters():
    pts = [(t, 7000.0 * math.exp(0.02 * t)) for t in (0.05, 0.1, 0.2, 0.4)]
    s0, c = fit_log_linear(pts)
    assert s0 == pytest.approx(7000.0) and c == pytest.approx(0.02)


@pytest.mark.parametrize("pts", [[], [(0.1, 7000.0)], [(0.1, 7000.0), (0.2, 7001.0)]])
def test_fit_needs_three_expiries(pts):
    with pytest.raises(ValueError):
        fit_log_linear(pts)


def test_fit_rejects_identical_times():
    with pytest.raises(ValueError):
        fit_log_linear([(0.1, 7000.0)] * 3)


def test_spot_check_recovers_curve_and_implied_dividend_yield():
    res = spot_check(chain(), "SPXW", RATE)
    assert res.n_expiries == 5
    assert res.fitted_spot == pytest.approx(S0, rel=1e-6)
    assert res.carry == pytest.approx(CARRY, rel=1e-4)
    assert res.implied_q == pytest.approx(RATE - CARRY, abs=1e-6)
    assert res.max_residual < 1e-3
    assert res.gap_points == pytest.approx(0.0, abs=1e-3)


def test_spot_check_reports_a_gap_between_spot_and_the_options():
    res = spot_check(chain(spot=S0 - 10.0), "SPXW", RATE)        # quoted spot 10 pts BELOW the curve
    assert res.gap_points == pytest.approx(10.0, abs=0.01)
    assert res.gap_bp == pytest.approx(10.0 / (S0 - 10.0) * 1e4, rel=1e-3)
    assert res.atm_half_width == pytest.approx(1.0, abs=0.01)    # half-spread 0.5 per leg -> interval half-width 1


def test_expired_expiry_still_listed_in_the_chain_is_skipped_not_fatal():
    # real bug found on the 2026-10-23 snapshot: a weekly that expired at 4pm is still in the file
    snap = chain(EXPIRIES + [date(2026, 10, 23)])
    assert spot_check(snap, "SPXW", RATE).n_expiries == 5


def test_window_excludes_expiries_that_are_too_near_or_too_far():
    # days to expiry: 11-13 is 21, 11-20 is 28, 11-27 is 35, 12-04 is 42, 12-11 is 49
    res = spot_check(chain(), "SPXW", RATE, min_days=25, max_days=45)
    assert res.n_expiries == 3


def test_too_few_expiries_in_window_is_an_error():
    with pytest.raises(ValueError):
        spot_check(chain(), "SPXW", RATE, min_days=25, max_days=30)


def test_missing_spot_is_an_error():
    with pytest.raises(ValueError):
        spot_check(chain(spot=None), "SPXW", RATE)


def test_expiries_with_too_few_near_the_money_strikes_are_dropped():
    res = spot_check(chain(), "SPXW", RATE, moneyness=0.0001, min_strikes=1)   # only the 7600 strike is near
    assert res.n_expiries == 5
    with pytest.raises(ValueError):
        spot_check(chain(), "SPXW", RATE, moneyness=0.0001, min_strikes=5)     # nobody has 5 -> nothing to fit
