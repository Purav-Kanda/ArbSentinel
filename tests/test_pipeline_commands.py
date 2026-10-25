import json
import re
from datetime import date, datetime, timezone

import pytest
from helpers import AS_OF, cboe_payload, make_legs, read_csv, shift_call, write_csv

from arbsentinel import cli
from arbsentinel.cli import main
from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.pipeline import ScanConfig, expiries_in_window, scan_snapshot
from arbsentinel.sources import alpaca, cboe
from arbsentinel.store import Store

STRIKES = [7500.0 + 25 * i for i in range(12)]
F = 7650.0


def bad_payload():
    return cboe_payload(shift_call(make_legs(F, STRIKES), 7650.0, 6.0))


def clean_payload():
    return cboe_payload(make_legs(F, STRIKES))


# ---- pipeline ------------------------------------------------------------------

def test_window_selects_expiries_by_days_to_expiry():
    snap = cboe.parse_chain(clean_payload())          # one expiry, 28 days out
    assert expiries_in_window(snap, ScanConfig(min_days=7, max_days=60)) == [date(2026, 11, 20)]
    assert expiries_in_window(snap, ScanConfig(min_days=30, max_days=60)) == []
    assert expiries_in_window(snap, ScanConfig(min_days=0, max_days=27.9)) == []


def test_one_bad_strike_is_one_incident_with_every_pair_counted():
    snap = cboe.parse_chain(bad_payload())
    results, events = scan_snapshot(snap, ScanConfig(), rate=0.0)
    assert len(results[0].violations) == len(STRIKES) - 1     # 11 pairs ...
    assert len(events) == 1 and events[0].n_pairs == 11        # ... but one cause
    top = events[0]
    for needle in ("INCIDENT 11 pair(s)", "likely culprit K=7650", "in 11 pairs", "SELL K=7650", "BUY K=",
                   "C ", "P ", "last-trade(UTC)", "edge", "floor", "T=28.0d", "2026-10-23"):
        assert needle in top.summary
    assert top.kind == "parity" and top.sell_strike == 7650.0


def test_config_fingerprint_changes_with_any_flagging_setting():
    base = ScanConfig().fingerprint(0.04)
    assert base == ScanConfig().fingerprint(0.04)                         # stable
    assert base != ScanConfig().fingerprint(0.05)                          # rate matters
    assert base != ScanConfig(min_edge=0.5).fingerprint(0.04)
    assert base != ScanConfig(costs=CostModel(min_tick=0.1)).fingerprint(0.04)
    assert base != ScanConfig(leg_filter=None).fingerprint(0.04)
    assert base == ScanConfig().fingerprint(0.04 + 1e-9)                   # sub-micro rate noise ignored


def test_group_incidents_connects_pairs_that_share_a_strike():
    from arbsentinel.parity import ParityViolation as V
    from arbsentinel.pipeline import group_incidents, likely_culprit
    star = [V(5.0, k, 0, 0, 1.0 + k / 100) for k in (1.0, 2.0, 3.0)]            # one bad strike, 3 partners
    other = [V(50.0, 60.0, 0, 0, 9.0)]                                           # unrelated pair
    chain = [V(7.0, 8.0, 0, 0, 0.5), V(8.0, 9.0, 0, 0, 0.4)]                    # linked through 8.0
    groups = group_incidents(star + other + chain)
    assert [len(g) for g in groups] == [1, 3, 2]                                # sorted by biggest edge: 9.0, 1.03, 0.5
    assert likely_culprit(star) == (5.0, 3)
    assert likely_culprit(chain)[0] == 8.0                                      # appears in both pairs
    assert group_incidents([]) == []


def test_culprit_ties_break_on_total_edge():
    from arbsentinel.parity import ParityViolation as V
    from arbsentinel.pipeline import likely_culprit
    pair = [V(1.0, 2.0, 0, 0, 2.0)]                                              # both strikes in 1 pair, equal sums
    assert likely_culprit(pair)[1] == 1
    tie = [V(1.0, 2.0, 0, 0, 1.0), V(3.0, 4.0, 0, 0, 5.0)]
    assert likely_culprit(tie)[0] in (3.0, 4.0)                                  # the bigger-edge pair wins the tie


def test_raw_scan_finds_what_the_cost_floor_hides():
    legs = shift_call(make_legs(F, STRIKES), 7650.0, 2.04)               # edge 0.04: real but below costs
    snap = cboe.parse_chain(cboe_payload(legs))
    _, raw = scan_snapshot(snap, ScanConfig(leg_filter=None, costs=None), 0.0)
    _, filtered = scan_snapshot(snap, ScanConfig(), 0.0)
    assert len(raw) > 0 and filtered == []


# ---- scan / recall commands -----------------------------------------------------

def _file(tmp_path, payload):
    path = tmp_path / "chain.json"
    path.write_text(json.dumps(payload))
    return str(path)


def test_scan_raw_flag_changes_what_is_reported(tmp_path, capsys):
    path = _file(tmp_path, cboe_payload(shift_call(make_legs(F, STRIKES), 7650.0, 2.04)))
    main(["scan", "--file", path, "--rate-percent", "0"])
    assert "violations: 0" in capsys.readouterr().out
    main(["scan", "--file", path, "--rate-percent", "0", "--raw"])
    out = capsys.readouterr().out
    assert "RAW" in out and "violations: 11 pair(s) in 1 incident(s)" in out


def test_scan_reports_unverifiable_time_filters(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "LegFilter", lambda: LegFilter(max_call_put_gap_s=1.0))
    path = _file(tmp_path, clean_payload())
    main(["scan", "--file", path, "--rate-percent", "0"])
    assert "could not be checked on 12 strikes" in capsys.readouterr().out


def test_recall_command_prints_curve_and_the_caveat(tmp_path, capsys):
    path = _file(tmp_path, clean_payload())
    code = main(["recall", "--file", path, "--rate-percent", "0", "--expiry", "2026-11-20", "--trials", "20"])
    out = capsys.readouterr().out
    assert code == 0 and "recall by size" in out and "synthetic recall only" in out
    curve = {}
    for ln in out.splitlines():
        m = re.match(r"^\s+([\d.]+)\s+\d+\s+\d+\s+([\d.]+)%", ln)   # "multiple trials detected recall%"
        if m:
            curve[float(m[1])] = float(m[2])
    assert curve[3.0] == 100.0 and curve[0.5] == 0.0
    assert "smallest detectable upward pricing error" in out


# ---- record ---------------------------------------------------------------------

def _record(monkeypatch, items):
    seq = iter(items)

    def fake_fetch():
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    sleeps = []
    monkeypatch.setattr(cboe, "fetch_payload", fake_fetch)
    monkeypatch.setattr(cli.time, "sleep", sleeps.append)
    return sleeps


def test_record_stores_skips_unchanged_content_survives_a_failed_poll(tmp_path, monkeypatch, capsys):
    # the second poll has a NEW fetch timestamp but identical quotes (what Cboe does after the close)
    sleeps = _record(monkeypatch, [clean_payload(), _stamped(clean_payload(), 30),
                                   cboe.SourceUnavailableError("boom")])
    db = tmp_path / "x.db"
    assert main(["record", "--db", str(db), "--count", "3", "--interval", "10"]) == 0
    out = capsys.readouterr()
    assert "stored" in out.out and "unchanged since last snapshot" in out.out and "poll failed" in out.err
    assert sleeps == [10.0, 10.0]                       # sleeps between polls, not after the last
    with Store(db) as s:
        assert s.count_snapshots() == 1


def test_record_stores_a_snapshot_when_the_market_actually_moved(tmp_path, monkeypatch):
    moved = shift_call(make_legs(F, STRIKES), 7650.0, 1.0)
    _record(monkeypatch, [clean_payload(), _stamped(cboe_payload(moved), 30)])
    db = tmp_path / "x.db"
    main(["record", "--db", str(db), "--count", "2", "--interval", "0"])
    with Store(db) as s:
        assert s.count_snapshots() == 2


def test_record_exits_nonzero_when_every_poll_fails(tmp_path, monkeypatch):
    _record(monkeypatch, [cboe.SourceUnavailableError("offline")])
    assert main(["record", "--db", str(tmp_path / "x.db"), "--count", "1"]) == 1


def _clock(monkeypatch, *iso_times):
    times = iter(datetime.fromisoformat(t) for t in iso_times)
    monkeypatch.setattr(cli, "_utcnow", lambda: next(times))


def test_market_hours_mode_waits_for_the_open_polls_then_stops_at_the_close(tmp_path, monkeypatch, capsys):
    sleeps = _record(monkeypatch, [clean_payload(), shift_payload(1.0), shift_payload(2.0)])
    _clock(monkeypatch,
           "2026-10-26T13:00:00+00:00",   # 09:00 ET Monday: before the open
           "2026-10-26T14:30:00+00:00",   # 10:30 ET: open
           "2026-10-26T14:35:00+00:00",   # open
           "2026-10-26T20:20:00+00:00")   # 16:20 ET: after the close
    db = tmp_path / "x.db"
    code = main(["record", "--db", str(db), "--count", "50", "--interval", "5", "--market-hours-only"])
    out = capsys.readouterr().out
    assert code == 0 and "before the open: waiting" in out and "market closed for the day: stopping" in out
    with Store(db) as s:
        assert s.count_snapshots() == 2                  # only the two in-hours polls
    assert sleeps == [5.0, 5.0, 5.0]


def test_market_hours_mode_does_nothing_on_a_weekend(tmp_path, monkeypatch, capsys):
    _clock(monkeypatch, "2026-10-24T15:00:00+00:00")     # Saturday
    assert main(["record", "--db", str(tmp_path / "x.db"), "--market-hours-only"]) == 0
    assert "market closed today: stopping" in capsys.readouterr().out


def shift_payload(delta):
    return _stamped(cboe_payload(shift_call(make_legs(F, STRIKES), 7600.0, delta)), int(delta * 10))


# ---- replay -> events -> precision, end to end ----------------------------------

def _stamped(payload, second):
    out = json.loads(json.dumps(payload))
    out["timestamp"] = f"2026-10-23 22:00:{second:02d}"
    return out


def test_replay_label_precision_workflow(tmp_path, capsys):
    db = tmp_path / "w.db"
    with Store(db) as s:
        for sec in range(6):                              # six snapshots, one incident each
            p = _stamped(bad_payload(), sec)
            s.add_snapshot("cboe", cboe.parse_chain(p).as_of, p)
    assert main(["replay", "--db", str(db), "--rate-percent", "0"]) == 0
    assert "6 incidents flagged, 6 newly stored" in capsys.readouterr().out
    assert main(["replay", "--db", str(db), "--rate-percent", "0"]) == 0          # rerun: idempotent
    assert "6 incidents flagged, 0 newly stored" in capsys.readouterr().out

    main(["precision", "--db", str(db)])
    assert "INCOMPLETE REVIEW" in capsys.readouterr().out

    out_csv = tmp_path / "ev.csv"
    assert main(["events", "--db", str(db), "--export", str(out_csv)]) == 0
    rows = read_csv(out_csv)
    assert len(rows) == 6 and rows[0]["n_pairs"] == "11"
    for i, row in enumerate(rows):
        row["label"] = "real" if i % 3 == 0 else "noise"
    write_csv(out_csv, rows)
    assert main(["events", "--db", str(db), "--import", str(out_csv)]) == 0
    capsys.readouterr()
    main(["precision", "--db", str(db)])
    out = capsys.readouterr().out
    assert "INCOMPLETE" not in out and "confirmed precision: 2/6" in out and "Wilson" in out


def test_different_scan_settings_are_never_blended(tmp_path, capsys):
    db = tmp_path / "w.db"
    with Store(db) as s:
        s.add_snapshot("cboe", cboe.parse_chain(bad_payload()).as_of, bad_payload())
    main(["replay", "--db", str(db), "--rate-percent", "0"])
    main(["replay", "--db", str(db), "--rate-percent", "0", "--raw"])
    out = capsys.readouterr().out
    config_ids = [ln.split()[1].rstrip(":") for ln in out.splitlines() if ln.startswith("config ")]
    assert len(set(config_ids)) == 2
    assert main(["precision", "--db", str(db)]) == 1                  # refuses to blend
    assert "--config-id" in capsys.readouterr().err
    assert main(["events", "--db", str(db), "--export", str(tmp_path / "e.csv")]) == 1
    capsys.readouterr()
    assert main(["precision", "--db", str(db), "--config-id", config_ids[0]]) == 0
    assert main(["events", "--db", str(db), "--export", str(tmp_path / "e.csv"), "--config-id", config_ids[1]]) == 0
    assert main(["precision", "--db", str(db), "--config-id", "nope"]) == 1


def test_bad_label_file_is_a_clean_error(tmp_path, capsys):
    db = tmp_path / "w.db"
    with Store(db):
        pass
    bad = tmp_path / "bad.csv"
    bad.write_text("id,label\n1,real\n")
    assert main(["events", "--db", str(db), "--import", str(bad)]) == 1
    assert "unknown event ids" in capsys.readouterr().err


# ---- scan-american (fixture shaped like the ASSUMED Alpaca payload) --------------

def test_scan_american_flags_a_call_monotonicity_break(monkeypatch, capsys):
    fetched = datetime(2026, 10, 26, 15, 0, 0, tzinfo=timezone.utc)

    def quote(bid, ask):
        return {"latestQuote": {"bp": bid, "ap": ask, "bs": 5, "as": 5, "t": "2026-10-26T14:59:58Z"}}

    page = {"snapshots": {
        "AAPL261120C00100000": quote(6.8, 7.0),
        "AAPL261120C00105000": quote(8.0, 8.2),     # higher strike call priced above the lower one
        "AAPL261120C00110000": quote(2.0, 2.2),
    }}
    monkeypatch.setattr(alpaca, "fetch_pages", lambda *a, **k: ([page], fetched))
    assert main(["scan-american", "--underlying", "AAPL"]) == 0
    out = capsys.readouterr().out
    assert "call_monotone K=100/105" in out and "UNVERIFIED" in out


def test_scan_american_without_keys_is_a_clean_error(monkeypatch, capsys):
    monkeypatch.delenv("ALPACA_API_KEY_ID", raising=False)
    monkeypatch.delenv("ALPACA_API_SECRET_KEY", raising=False)
    assert main(["scan-american", "--underlying", "AAPL"]) == 1
    assert "ALPACA_API_KEY_ID" in capsys.readouterr().err


def test_status_reports_snapshots_and_labelling_progress(tmp_path, capsys):
    db = tmp_path / "a.db"
    with Store(db) as store:
        store.add_snapshot("cboe", AS_OF, cboe_payload(shift_call(make_legs(7650.0, STRIKES), 7650.0, 6.0)))
    assert main(["status", "--db", str(db)]) == 0
    assert "snapshots: 1" in capsys.readouterr().out
    assert main(["replay", "--db", str(db), "--rate-percent", "0"]) == 0
    capsys.readouterr()
    assert main(["status", "--db", str(db)]) == 0
    assert "1 incident(s), 0 labelled, 1 to go" in capsys.readouterr().out

    labels = tmp_path / "e.csv"
    main(["events", "--db", str(db), "--export", str(labels)])
    rows = read_csv(labels)
    rows[0]["label"] = "real"
    write_csv(labels, rows)
    main(["events", "--db", str(db), "--import", str(labels)])
    capsys.readouterr()
    main(["status", "--db", str(db)])
    assert "1 incident(s), 1 labelled, 0 to go" in capsys.readouterr().out


def test_status_on_an_empty_database(tmp_path, capsys):
    db = tmp_path / "a.db"
    with Store(db):
        pass
    assert main(["status", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "snapshots: 0" in out and "events: none yet" in out


# ---- long-dated guard -----------------------------------------------------------

def far_payload():
    return cboe_payload(make_legs(F, STRIKES), expiry_symbol="270930")      # 342 days after AS_OF


def test_window_past_the_tenor_limit_is_refused_unless_allowed():
    from arbsentinel.pipeline import MAX_PARITY_DAYS, LongDatedError
    with pytest.raises(LongDatedError, match="allow-long-dated"):
        ScanConfig(max_days=MAX_PARITY_DAYS + 1)
    ScanConfig(max_days=MAX_PARITY_DAYS)                                    # the limit itself is allowed
    assert ScanConfig(max_days=400, allow_long_dated=True).max_days == 400


def test_inverted_window_is_refused():
    with pytest.raises(ValueError, match="above max_days"):
        ScanConfig(min_days=30, max_days=10)


def test_explicit_far_expiry_is_refused_even_with_a_default_window():
    from arbsentinel.pipeline import LongDatedError
    snap = cboe.parse_chain(far_payload())
    with pytest.raises(LongDatedError):
        scan_snapshot(snap, ScanConfig(), 0.0, [date(2027, 9, 30)])
    results, _ = scan_snapshot(snap, ScanConfig(allow_long_dated=True), 0.0, [date(2027, 9, 30)])
    assert results[0].tau * 365 > 300


def test_cli_explains_the_limit_and_the_flag_overrides_it(tmp_path, capsys):
    path = tmp_path / "far.json"
    path.write_text(json.dumps(far_payload()))
    args = ["scan", "--file", str(path), "--rate-percent", "0", "--expiry", "2027-09-30"]
    assert main(args) == 1
    assert "past the 120-day limit" in capsys.readouterr().err
    assert main(args + ["--allow-long-dated"]) == 0
    assert "SPXW 2027-09-30" in capsys.readouterr().out
    assert main(["scan", "--file", str(path), "--rate-percent", "0", "--max-days", "400"]) == 1
    capsys.readouterr()
