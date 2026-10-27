from datetime import datetime
from types import SimpleNamespace

import pytest
from helpers import cboe_payload, make_legs

from arbsentinel import preflight as pf
from arbsentinel.cli import main
from arbsentinel.sources import cboe

STRIKES = [7600.0, 7650.0, 7700.0]
NOW = datetime.fromisoformat("2026-10-27T20:25:00+00:00")        # Tue 16:25 ET, market closed


def good_payload():
    return cboe_payload(make_legs(7650.0, STRIKES))


def run(tmp_path, **override):
    args = {
        "db_path": tmp_path / "arb.db", "polls": 81, "python_version": (3, 12),
        "fetch_chain": good_payload, "parse_chain": cboe.parse_chain,
        "fetch_rate": lambda: SimpleNamespace(percent=4.22, day="2026-10-26"),
        "free_bytes": lambda folder: 50_000_000_000, "now": NOW,
    }
    args.update(override)
    return {c.name: c for c in pf.run_preflight(**args)}


def test_everything_fine_is_ready(tmp_path):
    checks = run(tmp_path)
    assert {c.status for c in checks.values()} == {"ok"}
    assert pf.ready(list(checks.values()))
    assert "closed now" in checks["market"].detail and "Wed 2026-10-28 09:30" in checks["market"].detail


def test_old_python_fails():
    assert pf.check_python((3, 9)).status == "fail"
    assert pf.check_python((3, 10)).status == "ok"


@pytest.mark.parametrize("folder", ["OneDrive", "Dropbox", "Google Drive"])
def test_a_cloud_synced_folder_is_a_warning(tmp_path, folder):
    check = pf.check_db_location(tmp_path / folder / "Desktop" / "arb.db")
    assert check.status == "warn" and "C:\\arbdata" in check.detail


def test_unwritable_folder_fails(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    check = pf.check_db_location(blocker / "sub" / "arb.db")      # a file where a folder is needed
    assert check.status == "fail" and "cannot write" in check.detail


def test_db_check_leaves_no_files_behind(tmp_path):
    pf.check_db_location(tmp_path / "new" / "arb.db")
    assert list((tmp_path / "new").iterdir()) == []


@pytest.mark.parametrize("free,status", [(100, "fail"), (199, "fail"), (200, "warn"), (499, "warn"), (500, "ok")])
def test_disk_thresholds_are_2x_and_5x_the_estimate(free, status):
    assert pf.check_disk(free, per_snapshot=10, polls=10).status == status      # estimate = 100


def test_dead_feed_fails_and_skips_the_disk_estimate(tmp_path):
    def boom():
        raise cboe.SourceUnavailableError("offline")
    checks = run(tmp_path, fetch_chain=boom)
    assert checks["Cboe feed"].status == "fail" and "offline" in checks["Cboe feed"].detail
    assert "disk space" not in checks


def test_empty_chain_fails(tmp_path):
    empty = {**good_payload(), "data": {"current_price": 1.0, "options": []}}
    assert run(tmp_path, fetch_chain=lambda: empty)["Cboe feed"].status == "fail"


def test_unparseable_rows_are_a_warning(tmp_path):
    payload = good_payload()
    payload["data"]["options"].append({"option": "garbage"})
    check = run(tmp_path, fetch_chain=lambda: payload)["Cboe feed"]
    assert check.status == "warn" and "1 rows could not be parsed" in check.detail


def test_rate_failure_is_only_a_warning_because_recording_does_not_need_it(tmp_path):
    def boom():
        raise OSError("dns")
    checks = run(tmp_path, fetch_rate=boom)
    assert checks["FRED rate"].status == "warn" and pf.ready(list(checks.values()))


def test_market_open_is_reported(tmp_path):
    open_now = datetime.fromisoformat("2026-10-28T15:00:00+00:00")
    assert run(tmp_path, now=open_now)["market"].detail == "open now"


def test_render_says_not_ready_when_anything_failed(tmp_path):
    text = pf.render(list(run(tmp_path, python_version=(3, 8)).values()))
    assert "[FAIL] python" in text and "NOT READY" in text
    ok_text = pf.render(list(run(tmp_path).values()))
    assert ok_text.strip().endswith("Ready.")


def test_snapshot_size_estimate_is_compressed_json_size():
    size = pf.snapshot_bytes(good_payload())
    assert 0 < size < len(str(good_payload()))


def test_cli_exit_code_follows_readiness(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cboe, "fetch_payload", good_payload)
    monkeypatch.setattr("arbsentinel.cli.fetch_risk_free_rate", lambda: SimpleNamespace(percent=4.0, day="d"))
    assert main(["preflight", "--db", str(tmp_path / "arb.db"), "--polls", "3"]) == 0
    assert "Ready" in capsys.readouterr().out

    def boom():
        raise cboe.SourceUnavailableError("offline")
    monkeypatch.setattr(cboe, "fetch_payload", boom)
    assert main(["preflight", "--db", str(tmp_path / "arb.db")]) == 1
    assert "NOT READY" in capsys.readouterr().out
