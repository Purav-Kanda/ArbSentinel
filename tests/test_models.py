import math

import pytest
from helpers import AS_OF, cboe_payload, make_legs

from arbsentinel.models import Quote
from arbsentinel.sources import alpaca, cboe

STRIKES = [7600.0, 7650.0]


@pytest.mark.parametrize("field", ["bid", "ask", "bid_size", "ask_size"])
@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_quote_refuses_non_finite_numbers(field, bad):
    kwargs = {"bid": 1.0, "ask": 2.0, "bid_size": 5.0, "ask_size": 5.0, field: bad}
    with pytest.raises(ValueError, match=field):
        Quote(**kwargs)


def test_cboe_row_with_infinite_price_is_counted_as_unparsed_not_traded_on():
    payload = cboe_payload(make_legs(7650.0, STRIKES))
    payload["data"]["options"][0]["bid"] = float("inf")
    payload["data"]["options"][1]["bid_size"] = float("nan")
    snap = cboe.parse_chain(payload)
    assert snap.n_unparsed == 2 and len(snap.quotes) == len(payload["data"]["options"]) - 2


@pytest.mark.parametrize("spot", ["x", None, 0, -5, float("nan"), float("inf"), []])
def test_unusable_spot_becomes_none_instead_of_failing_the_snapshot(spot):
    payload = cboe_payload(make_legs(7650.0, STRIKES))
    payload["data"]["current_price"] = spot
    snap = cboe.parse_chain(payload)
    assert snap.spot is None and snap.quotes


def test_a_good_spot_is_kept():
    assert cboe.parse_chain(cboe_payload(make_legs(7650.0, STRIKES), spot=7623.68)).spot == 7623.68


def test_alpaca_row_with_nan_quote_is_counted_as_unparsed():
    page = {"snapshots": {
        "AAPL261120C00200000": {"latestQuote": {"bp": "nan", "ap": 2.0, "bs": 1, "as": 1}},
        "AAPL261120P00200000": {"latestQuote": {"bp": 1.0, "ap": 2.0, "bs": 1, "as": 1}},
    }}
    snap = alpaca.parse_snapshots([page], AS_OF)
    assert snap.n_unparsed == 1 and len(snap.quotes) == 1
