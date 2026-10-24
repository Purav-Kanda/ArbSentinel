import math
from datetime import date

import pytest

from arbsentinel.rates import RateUnavailableError, parse_fred_csv, to_continuous

CSV = "observation_date,DGS3MO\n2026-10-20,4.26\n2026-10-21,4.25\n2026-10-22,4.22\n"


def test_takes_latest_observation():
    obs = parse_fred_csv(CSV)
    assert (obs.day, obs.percent) == (date(2026, 10, 22), 4.22)


def test_skips_trailing_missing_values():
    obs = parse_fred_csv(CSV + "2026-10-23,.\n2026-10-24,\n")
    assert obs.percent == 4.22


def test_old_header_name_also_works():
    assert parse_fred_csv("DATE,DGS3MO\n2026-10-22,4.22\n").percent == 4.22


@pytest.mark.parametrize("text", ["observation_date,DGS3MO\n", "observation_date,DGS3MO\n2026-10-23,.\n", ""])
def test_no_usable_data_raises(text):
    with pytest.raises(RateUnavailableError):
        parse_fred_csv(text)


def test_continuous_conversion_matches_hand_formula():
    # 1 + 0.0422 * 0.25 = 1.01055 ; r = ln(1.01055) / 0.25
    assert to_continuous(4.22) == pytest.approx(4 * math.log(1.01055))


def test_zero_rate_stays_zero_and_continuous_is_below_simple():
    assert to_continuous(0.0) == 0.0
    assert to_continuous(4.22) < 0.0422
