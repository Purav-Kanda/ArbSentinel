from datetime import date, datetime, timezone

import pytest

from arbsentinel.models import Right
from arbsentinel.sources.alpaca import (
    AlpacaFormatError,
    MissingCredentialsError,
    credentials_from_env,
    parse_snapshots,
    parse_timestamp,
)

FETCHED = datetime(2026, 10, 26, 15, 0, 0, tzinfo=timezone.utc)

# Fixture in the shape documented in sources/alpaca.py. It is an ASSUMED shape (no live
# call has been made), so these tests prove the parser is consistent with that
# assumption, not that Alpaca's real payload looks like this.
PAGE = {
    "snapshots": {
        "AAPL261120C00200000": {
            "latestQuote": {"ap": 10.5, "as": 12, "bp": 10.0, "bs": 7, "t": "2026-10-26T14:59:58.123456789Z"},
            "latestTrade": {"t": "2026-10-26T14:30:00Z"},
        },
        "AAPL261120P00200000": {
            "latestQuote": {"ap": 3.2, "as": 4, "bp": 3.0, "bs": 5, "t": "2026-10-26T14:59:59Z"},
        },
    },
    "next_page_token": None,
}


def test_parses_quote_sizes_and_per_quote_times():
    snap = parse_snapshots([PAGE], FETCHED)
    assert snap.as_of == FETCHED and snap.spot is None and snap.n_unparsed == 0
    legs = snap.legs("AAPL", date(2026, 11, 20))[200.0]
    call, put = legs[Right.CALL], legs[Right.PUT]
    assert (call.bid, call.ask, call.bid_size, call.ask_size) == (10.0, 10.5, 7.0, 12.0)
    assert call.quote_time == datetime(2026, 10, 26, 14, 59, 58, 123456, tzinfo=timezone.utc)
    assert call.last_trade_time == datetime(2026, 10, 26, 14, 30, tzinfo=timezone.utc)
    assert put.last_trade_time is None and put.quote_time.second == 59


def test_multiple_pages_are_merged():
    page2 = {"snapshots": {"AAPL261120C00210000": PAGE["snapshots"]["AAPL261120C00200000"]}}
    assert len(parse_snapshots([PAGE, page2], FETCHED).quotes) == 3


def test_bad_rows_counted_and_wrong_shape_rejected():
    bad = {"snapshots": {"junk": {}, "AAPL261120C00220000": {"latestQuote": {"ap": "x"}}}}
    snap = parse_snapshots([PAGE, bad], FETCHED)
    assert snap.n_unparsed == 2 and len(snap.quotes) == 2
    with pytest.raises(AlpacaFormatError):
        parse_snapshots([{"oops": 1}], FETCHED)


def test_naive_fetch_time_rejected():
    with pytest.raises(ValueError):
        parse_snapshots([PAGE], datetime(2026, 10, 26, 15, 0, 0))


@pytest.mark.parametrize("raw,expected_us", [
    ("2026-10-26T14:59:58.1Z", 100000),
    ("2026-10-26T14:59:58.123456789Z", 123456),   # nanoseconds truncated, not rounded
    ("2026-10-26T14:59:58Z", 0),
    ("2026-10-26T10:59:58.5-04:00", 500000),
])
def test_timestamp_parsing(raw, expected_us):
    ts = parse_timestamp(raw)
    assert ts.utcoffset().total_seconds() == 0 and ts.microsecond == expected_us


@pytest.mark.parametrize("raw", [None, "", "yesterday", 5])
def test_unparseable_timestamps_become_none(raw):
    assert parse_timestamp(raw) is None


def test_credentials_come_from_environment_and_missing_is_an_error(monkeypatch):
    monkeypatch.delenv("ALPACA_API_KEY_ID", raising=False)
    monkeypatch.delenv("ALPACA_API_SECRET_KEY", raising=False)
    with pytest.raises(MissingCredentialsError):
        credentials_from_env()
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    assert credentials_from_env() == ("k", "s")
