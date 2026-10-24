from datetime import date

import pytest

from arbsentinel.cli import main
from arbsentinel.neighborhood import neighborhood, render
from arbsentinel.sources import cboe
from arbsentinel.store import LabelFileError, Store
from helpers import AS_OF, cboe_payload, make_legs, shift_call

STRIKES = [7500.0 + 25 * i for i in range(12)]
EXPIRY = date(2026, 11, 20)


def snap(payload):
    return cboe.parse_chain(payload)


def bad_snap():
    return snap(cboe_payload(shift_call(make_legs(7650.0, STRIKES), 7650.0, 6.0)))


def test_window_is_width_strikes_each_side_of_both_flagged_strikes():
    rows = neighborhood(bad_snap(), "SPXW", EXPIRY, 7650.0, 7575.0, rate=0.0, width=1)
    assert [r.strike for r in rows] == [7550.0, 7575.0, 7600.0, 7625.0, 7650.0, 7675.0]
    assert {r.strike: r.mark for r in rows if r.mark} == {7650.0: "SELL", 7575.0: "BUY"}


def test_window_clips_at_the_ends_of_the_chain():
    rows = neighborhood(bad_snap(), "SPXW", EXPIRY, 7500.0, 7525.0, rate=0.0, width=2)
    assert [r.strike for r in rows] == [7500.0, 7525.0, 7550.0, 7575.0]


def test_the_bad_strike_is_the_outlier_against_the_median():
    rows = {r.strike: r for r in neighborhood(bad_snap(), "SPXW", EXPIRY, 7650.0, 7600.0, 0.0, width=2)}
    assert rows[7650.0].mid_vs_median == pytest.approx(6.0)        # the injected call error
    assert abs(rows[7600.0].mid_vs_median) < 1e-9                  # a clean strike sits on the median


def test_skipped_strike_is_shown_with_its_reason_not_dropped():
    legs = make_legs(7650.0, STRIKES)
    from arbsentinel.models import Quote, Right
    legs[7600.0][Right.PUT] = Quote(0.0, 1.0, 10, 10)             # not two-sided
    rows = {r.strike: r for r in neighborhood(snap(cboe_payload(legs)), "SPXW", EXPIRY, 7650.0, 7625.0, 0.0, width=2)}
    assert rows[7600.0].skipped == "put_not_two_sided" and rows[7600.0].low is None
    assert "skipped: put_not_two_sided" in render(list(rows.values()))


def test_negative_width_is_rejected():
    with pytest.raises(ValueError):
        neighborhood(bad_snap(), "SPXW", EXPIRY, 7650.0, 7600.0, 0.0, width=-1)


def test_render_prints_quotes_and_marks():
    text = render(neighborhood(bad_snap(), "SPXW", EXPIRY, 7650.0, 7600.0, 0.0, width=0))
    assert "SELL" in text and "BUY" in text and "7650" in text and "7600" in text
    assert "(10x10)" in text


def test_cli_show_prints_the_incident_neighbourhood(tmp_path, capsys, monkeypatch):
    db = tmp_path / "a.db"
    with Store(db) as store:
        store.add_snapshot("cboe", AS_OF, cboe_payload(shift_call(make_legs(7650.0, STRIKES), 7650.0, 6.0)))
    assert main(["replay", "--db", str(db), "--rate-percent", "0", "--min-days", "7"]) == 0
    capsys.readouterr()
    assert main(["events", "--db", str(db), "--show", "1", "--rate-percent", "0", "--width", "1"]) == 0
    out = capsys.readouterr().out
    assert "event 1" in out and "label: (none)" in out and "11 pair(s)" in out
    assert "SELL" in out and "BUY" in out and "7650" in out


def test_cli_show_unknown_event_is_a_clean_error(tmp_path, capsys):
    db = tmp_path / "a.db"
    with Store(db):
        pass
    assert main(["events", "--db", str(db), "--show", "42", "--rate-percent", "0"]) == 1
    assert "no event with id 42" in capsys.readouterr().err


def test_store_event_context_unknown_id_raises(tmp_path):
    with Store(tmp_path / "a.db") as store:
        with pytest.raises(LabelFileError):
            store.event_context(1)

