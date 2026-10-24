import csv
import sqlite3
from datetime import date

import pytest

from arbsentinel.pipeline import Event
from arbsentinel.review import PrecisionReport, wilson_interval
from arbsentinel.store import LabelFileError, Store
from helpers import AS_OF


def ev(sell=7650.0, buy=7600.0, edge=1.0):
    return Event("parity", "SPXW", date(2026, 11, 20), sell, buy, edge, 0.1, f"s{sell}b{buy}")


@pytest.fixture
def store():
    with Store(":memory:") as s:
        yield s


# ---- Wilson interval -----------------------------------------------------------

def test_wilson_known_value():
    lo, hi = wilson_interval(8, 10)
    assert lo == pytest.approx(0.490, abs=0.002) and hi == pytest.approx(0.943, abs=0.002)


@pytest.mark.parametrize("k,n", [(0, 5), (5, 5), (1, 1), (0, 1)])
def test_wilson_stays_inside_zero_one_at_the_extremes(k, n):
    lo, hi = wilson_interval(k, n)
    assert 0.0 <= lo <= k / n <= hi <= 1.0
    assert hi - lo > 0.2        # tiny samples must look uncertain, not perfect


def test_wilson_narrows_with_more_data():
    w_small = wilson_interval(8, 10)
    w_big = wilson_interval(80, 100)
    assert (w_big[1] - w_big[0]) < (w_small[1] - w_small[0])


@pytest.mark.parametrize("k,n", [(0, 0), (-1, 5), (6, 5)])
def test_wilson_rejects_bad_input(k, n):
    with pytest.raises(ValueError):
        wilson_interval(k, n)


# ---- PrecisionReport -----------------------------------------------------------

def test_precision_excludes_unclear_and_flags_incomplete_review():
    rep = PrecisionReport(real=6, noise=2, unclear=3, unlabeled=4)
    assert rep.precision == 0.75 and rep.decided == 8 and not rep.complete
    text = rep.render()
    assert "INCOMPLETE REVIEW" in text and "6/8" in text and "unclear" in text


def test_precision_na_when_nothing_decided():
    rep = PrecisionReport(real=0, noise=0, unclear=2, unlabeled=0)
    assert rep.precision is None and rep.interval is None and "n/a" in rep.render()


def test_complete_review_has_no_warning():
    assert "INCOMPLETE" not in PrecisionReport(5, 5, 0, 0).render()


# ---- Store ---------------------------------------------------------------------

def test_snapshot_roundtrip_and_duplicate_ignored(store):
    payload = {"timestamp": "x", "data": {"options": [1, 2, 3]}}
    sid = store.add_snapshot("cboe", AS_OF, payload)
    assert sid is not None
    assert store.add_snapshot("cboe", AS_OF, payload) is None      # same source+time: not stored twice
    assert store.count_snapshots() == 1
    (got_id, as_of, got), = list(store.snapshots())
    assert got_id == sid and got == payload and as_of.startswith("2026-10-23T22:00:00")


def test_n_pairs_is_stored_and_exported(store, tmp_path):
    sid = store.add_snapshot("cboe", AS_OF, {})
    e = ev()
    store.add_events(sid, "c", [Event(e.kind, e.root, e.expiry, e.sell_strike, e.buy_strike,
                                       e.edge_points, e.floor_points, e.summary, n_pairs=7)])
    store.export_events_csv(tmp_path / "x.csv")
    assert list(csv.DictReader(open(tmp_path / "x.csv")))[0]["n_pairs"] == "7"


def test_snapshot_content_hash_roundtrip(store):
    assert store.last_content_hash("cboe") is None
    store.add_snapshot("cboe", AS_OF, {}, content_hash="abc")
    assert store.last_content_hash("cboe") == "abc" and store.last_content_hash("other") is None


def test_events_idempotent_per_snapshot_and_config(store):
    sid = store.add_snapshot("cboe", AS_OF, {})
    assert store.add_events(sid, "cfgA", [ev(), ev(7700.0, 7600.0)]) == 2
    assert store.add_events(sid, "cfgA", [ev()]) == 0                # replay again: no duplicates
    assert store.add_events(sid, "cfgB", [ev()]) == 1                # different settings: kept separately
    assert store.count_events() == 3


def test_events_need_a_real_snapshot(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.add_events(999, "cfg", [ev()])


def _export(store, tmp_path, **kw):
    path = tmp_path / "events.csv"
    return store.export_events_csv(path, **kw), path


def test_export_label_import_roundtrip_and_precision(store, tmp_path):
    sid = store.add_snapshot("cboe", AS_OF, {})
    store.add_events(sid, "c", [ev(7650.0, 7600.0), ev(7700.0, 7600.0), ev(7750.0, 7600.0), ev(7800.0, 7600.0)])
    n, path = _export(store, tmp_path)
    assert n == 4
    rows = list(csv.DictReader(open(path)))
    assert rows[0]["label"] == "" and "SPXW" in rows[0]["root"]
    for row, label in zip(rows, ["real", "NOISE", "unclear", ""]):   # case-insensitive, blank = skip
        row["label"] = label
    rows[1]["note"] = "call quote 40s stale"
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    assert store.import_labels_csv(path) == 3
    rep = store.precision_report()
    assert (rep.real, rep.noise, rep.unclear, rep.unlabeled) == (1, 1, 1, 1)
    assert not rep.complete
    n2, _ = _export(store, tmp_path, only_unlabeled=True)
    assert n2 == 1


def test_bad_label_changes_nothing(store, tmp_path):
    sid = store.add_snapshot("cboe", AS_OF, {})
    store.add_events(sid, "c", [ev(7650.0, 7600.0), ev(7700.0, 7600.0)])
    _, path = _export(store, tmp_path)
    rows = list(csv.DictReader(open(path)))
    rows[0]["label"], rows[1]["label"] = "real", "maybe"
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    with pytest.raises(LabelFileError):
        store.import_labels_csv(path)
    assert store.precision_report().real == 0           # the valid first row was NOT applied


def test_unknown_id_rejects_the_whole_file_including_valid_rows(store, tmp_path):
    sid = store.add_snapshot("cboe", AS_OF, {})
    store.add_events(sid, "c", [ev()])
    real_id = store.db.execute("SELECT id FROM events").fetchone()[0]
    bad = tmp_path / "x.csv"
    bad.write_text(f"id,label\n{real_id},real\n12345,noise\n")
    with pytest.raises(LabelFileError):
        store.import_labels_csv(bad)
    assert store.precision_report().real == 0 and store.precision_report().unlabeled == 1


def test_missing_columns_rejected(store, tmp_path):
    bad = tmp_path / "x.csv"
    bad.write_text("foo,bar\n1,2\n")
    with pytest.raises(LabelFileError):
        store.import_labels_csv(bad)
