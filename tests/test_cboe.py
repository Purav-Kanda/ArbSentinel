from datetime import date, datetime, timezone

import pytest
from helpers import cboe_payload, make_legs

from arbsentinel.models import Contract, Right
from arbsentinel.sources.cboe import SourceFormatError, parse_chain


def test_occ_symbol_parses_strike_and_expiry():
    c = Contract.from_occ("SPXW261120C07650000")
    assert (c.root, c.expiry, c.right, c.strike) == ("SPXW", date(2026, 11, 20), Right.CALL, 7650.0)


def test_occ_symbol_handles_fractional_strike():
    assert Contract.from_occ("SPXW261120P00012500").strike == 12.5


@pytest.mark.parametrize("bad", ["", "SPXW261120X07650000", "SPXW26112C07650000", "spxw261120C07650000"])
def test_occ_symbol_rejects_garbage(bad):
    with pytest.raises(ValueError):
        Contract.from_occ(bad)


def test_parse_chain_basic_fields():
    snap = parse_chain(cboe_payload(make_legs(7650.0, [7600.0, 7650.0])))
    assert snap.as_of == datetime(2026, 10, 23, 22, 0, 0, tzinfo=timezone.utc)
    assert snap.spot == 7650.0
    assert len(snap.quotes) == 4 and snap.n_unparsed == 0
    assert snap.expiries("SPXW") == [date(2026, 11, 20)]


def test_last_trade_time_is_new_york_converted_to_utc():
    snap = parse_chain(cboe_payload(make_legs(7650.0, [7650.0])))
    q = next(iter(snap.quotes.values()))
    assert q.last_trade_time == datetime(2026, 10, 23, 20, 14, 59, tzinfo=timezone.utc)  # EDT, +4h


def test_bad_rows_are_counted_not_silently_dropped():
    payload = cboe_payload(make_legs(7650.0, [7650.0]))
    payload["data"]["options"] += [
        {"option": "NOT-A-SYMBOL", "bid": 1, "ask": 2},
        {"option": "SPXW261120C07700000", "bid": "n/a", "ask": 2},
        {"option": "SPXW261120C07710000", "ask": 2},  # no bid key
    ]
    snap = parse_chain(payload)
    assert snap.n_unparsed == 3 and len(snap.quotes) == 2


def test_missing_or_blank_trade_time_becomes_none():
    payload = cboe_payload(make_legs(7650.0, [7650.0]))
    payload["data"]["options"][0]["last_trade_time"] = ""
    payload["data"]["options"][1].pop("last_trade_time")
    assert all(q.last_trade_time is None for q in parse_chain(payload).quotes.values())


@pytest.mark.parametrize("broken", [
    {},
    {"timestamp": "2026-10-23 22:00:00"},
    {"timestamp": "yesterday", "data": {"options": []}},
])
def test_wrong_shape_raises_clear_error(broken):
    with pytest.raises(SourceFormatError):
        parse_chain(broken)


def test_legs_groups_calls_and_puts_by_strike():
    snap = parse_chain(cboe_payload(make_legs(7650.0, [7600.0, 7650.0])))
    legs = snap.legs("SPXW", date(2026, 11, 20))
    assert set(legs) == {7600.0, 7650.0}
    assert set(legs[7600.0]) == {Right.CALL, Right.PUT}
    assert snap.legs("SPXW", date(2030, 1, 1)) == {}
