"""Checks to run BEFORE a long unattended recording, so a bad setup fails now, not at 3pm.

A recording of a volatile session cannot be repeated, so the cost of discovering a problem
mid-run is high. Each check returns ok / warn / fail with a plain sentence. Everything that
touches the outside world is passed in, so the checks are unit-testable without a network.

  fail  the recording would not work or would be lost
  warn  it will probably work, but you should know about this
  ok    nothing to report
"""

from __future__ import annotations

import gzip
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from arbsentinel.marketclock import next_open, session_state
from arbsentinel.models import ChainSnapshot

MIN_PYTHON = (3, 10)
SYNCED_FOLDER_MARKERS = ("onedrive", "dropbox", "google drive", "icloud")


@dataclass(frozen=True)
class Check:
    name: str
    status: str   # "ok" | "warn" | "fail"
    detail: str


def check_python(version: tuple[int, int]) -> Check:
    if version < MIN_PYTHON:
        need = ".".join(map(str, MIN_PYTHON))
        return Check("python", "fail", f"Python {version[0]}.{version[1]} is too old; need {need}+")
    return Check("python", "ok", f"Python {version[0]}.{version[1]}")


def check_db_location(db_path: Path) -> Check:
    """The folder must be writable; a cloud-synced folder is risky for a database that is always open."""
    folder = db_path.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder):
            pass
    except OSError as exc:
        return Check("database folder", "fail", f"cannot write to {folder}: {exc}")
    lowered = str(db_path.resolve()).lower()
    if any(marker in lowered for marker in SYNCED_FOLDER_MARKERS):
        return Check("database folder", "warn",
                     f"{folder} looks like a cloud-synced folder. A SQLite file that is written every few "
                     "minutes can get locked or create sync conflicts there. Use a plain local folder, "
                     "for example C:\\arbdata\\arb.db.")
    return Check("database folder", "ok", f"{folder} is writable and not cloud-synced")


def snapshot_bytes(payload: dict) -> int:
    """Rough on-disk size of one stored snapshot (the store gzips the JSON)."""
    return len(gzip.compress(json.dumps(payload).encode()))


def _mb(n: float) -> str:
    return f"{n / 1e6:,.0f} MB"


def check_disk(free_bytes: int, per_snapshot: int, polls: int) -> Check:
    need = per_snapshot * polls
    msg = f"{polls} polls x {_mb(per_snapshot)} is about {_mb(need)}; {_mb(free_bytes)} free"
    if free_bytes < need * 2:
        return Check("disk space", "fail", msg + " (need at least twice the estimate)")
    if free_bytes < need * 5:
        return Check("disk space", "warn", msg)
    return Check("disk space", "ok", msg)


def check_chain(fetch: Callable[[], dict], parse: Callable[[dict], ChainSnapshot]) -> tuple[Check, dict | None]:
    try:
        payload = fetch()
        snap = parse(payload)
    except Exception as exc:  # noqa: BLE001 - any failure here means "the feed is not usable"
        return Check("Cboe feed", "fail", f"{type(exc).__name__}: {exc}"), None
    if not snap.quotes:
        return Check("Cboe feed", "fail", "reachable but the chain has no usable quotes"), payload
    note = f"{len(snap.quotes):,} quotes, stamped {snap.as_of.isoformat()}"
    if snap.n_unparsed:
        return Check("Cboe feed", "warn", f"{note}; {snap.n_unparsed} rows could not be parsed"), payload
    return Check("Cboe feed", "ok", note), payload


def check_rate(fetch: Callable[[], object]) -> Check:
    try:
        obs = fetch()
    except Exception as exc:  # noqa: BLE001
        return Check("FRED rate", "warn",
                     f"{type(exc).__name__}: {exc}. Recording does not need it; replay does "
                     "(pass --rate-percent to override).")
    return Check("FRED rate", "ok", f"{obs.percent}% on {obs.day}")


def check_market(now: datetime) -> Check:
    state = session_state(now)
    if state == "open":
        return Check("market", "ok", "open now")
    opens = next_open(now)
    hours = (opens - now).total_seconds() / 3600
    return Check("market", "ok", f"closed now ({state.replace('_', ' ')}); next open "
                                 f"{opens.strftime('%a %Y-%m-%d %H:%M %Z')}, in {hours:.1f} h")


def run_preflight(
    *,
    db_path: Path,
    polls: int,
    python_version: tuple[int, int],
    fetch_chain: Callable[[], dict],
    parse_chain: Callable[[dict], ChainSnapshot],
    fetch_rate: Callable[[], object],
    free_bytes: Callable[[Path], int],
    now: datetime,
) -> list[Check]:
    checks = [check_python(python_version), check_db_location(db_path)]
    chain_check, payload = check_chain(fetch_chain, parse_chain)
    checks.append(chain_check)
    if payload is not None and checks[1].status != "fail":
        checks.append(check_disk(free_bytes(db_path.parent), snapshot_bytes(payload), polls))
    checks.append(check_rate(fetch_rate))
    checks.append(check_market(now))
    return checks


def render(checks: list[Check]) -> str:
    tag = {"ok": "[ ok ]", "warn": "[warn]", "fail": "[FAIL]"}
    lines = [f"{tag[c.status]} {c.name}: {c.detail}" for c in checks]
    failed = sum(c.status == "fail" for c in checks)
    warned = sum(c.status == "warn" for c in checks)
    lines.append("")
    lines.append("NOT READY: fix the [FAIL] lines first." if failed else
                 f"Ready{' (read the [warn] lines)' if warned else ''}.")
    return "\n".join(lines)


def ready(checks: list[Check]) -> bool:
    return all(c.status != "fail" for c in checks)
