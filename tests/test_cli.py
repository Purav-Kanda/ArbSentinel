import json

from helpers import cboe_payload, make_legs, shift_call

from arbsentinel.cli import main

STRIKES = [7600.0, 7650.0, 7700.0]


def _write(tmp_path, legs):
    path = tmp_path / "chain.json"
    path.write_text(json.dumps(cboe_payload(legs)))
    return str(path)


def test_scan_reports_injected_violation(tmp_path, capsys):
    path = _write(tmp_path, shift_call(make_legs(7650.0, STRIKES), 7650.0, 3.0))
    code = main(["scan", "--file", path, "--rate-percent", "0", "--expiry", "2026-11-20"])
    out = capsys.readouterr().out
    assert code == 0
    assert "violations: 2" in out and "sell K=7650" in out and "INCONSISTENT" in out


def test_scan_clean_chain(tmp_path, capsys):
    path = _write(tmp_path, make_legs(7650.0, STRIKES))
    main(["scan", "--file", path, "--rate-percent", "0", "--expiry", "2026-11-20"])
    out = capsys.readouterr().out
    assert "violations: 0" in out and "consistent" in out and "INCONSISTENT" not in out


def test_default_expiry_requires_one_far_enough_out(tmp_path):
    path = _write(tmp_path, make_legs(7650.0, STRIKES))
    # the only expiry is 28 days out, so asking for 14+ works...
    main(["scan", "--file", path, "--rate-percent", "0"])
    # ...and a root with no expiries at all fails with a clear message, not a traceback
    assert main(["scan", "--file", path, "--rate-percent", "0", "--root", "NOPE"]) == 1


def test_network_failures_give_a_clean_error_not_a_traceback(tmp_path, monkeypatch, capsys):
    from arbsentinel import cli
    from arbsentinel.rates import RateUnavailableError
    from arbsentinel.sources import cboe

    def boom(*a, **k):
        raise RateUnavailableError("could not get DGS3MO from FRED: timed out")

    monkeypatch.setattr(cli, "fetch_risk_free_rate", boom)
    path = _write(tmp_path, make_legs(7650.0, STRIKES))
    assert main(["scan", "--file", path, "--expiry", "2026-11-20"]) == 1
    assert "FRED" in capsys.readouterr().err

    def down(*a, **k):
        raise cboe.SourceUnavailableError("could not fetch Cboe chain _SPX: offline")

    monkeypatch.setattr(cboe, "fetch_payload", down)
    assert main(["scan", "--rate-percent", "0"]) == 1
    assert "Cboe" in capsys.readouterr().err


def test_unsupported_root_is_a_clean_error(tmp_path, capsys):
    path = _write(tmp_path, make_legs(7650.0, STRIKES))
    # SPX (AM-settled) is in the file only if requested; here the root simply has no data
    assert main(["scan", "--file", path, "--rate-percent", "0", "--root", "SPX", "--expiry", "2026-11-20"]) == 1
    assert "not supported" in capsys.readouterr().err


def test_no_command_prints_help_and_fails(capsys):
    assert main([]) == 2


def test_python_dash_m_entry_point_runs():
    import subprocess
    import sys
    done = subprocess.run([sys.executable, "-m", "arbsentinel", "status", "--help"], capture_output=True, text=True)
    assert done.returncode == 0 and "--db" in done.stdout
    bare = subprocess.run([sys.executable, "-m", "arbsentinel"], capture_output=True, text=True)
    assert bare.returncode == 2 and "usage" in bare.stdout.lower()
