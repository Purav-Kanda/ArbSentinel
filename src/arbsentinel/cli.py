"""Command line: scan | spotcheck | scan-american | recall | record | replay | events | status | precision."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from arbsentinel import neighborhood, pipeline
from arbsentinel.expiry import UnsupportedRootError
from arbsentinel.filters import CostModel, LegFilter
from arbsentinel.marketclock import session_state
from arbsentinel.models import ChainSnapshot
from arbsentinel.rates import RateUnavailableError, fetch_risk_free_rate, to_continuous
from arbsentinel.recall import DEFAULT_MULTIPLES, detection_thresholds, run_recall
from arbsentinel.sources import alpaca, cboe
from arbsentinel.spotcheck import spot_check
from arbsentinel.store import LabelFileError, Store

EXPECTED_ERRORS = (
    cboe.SourceUnavailableError, cboe.SourceFormatError, RateUnavailableError, UnsupportedRootError,
    alpaca.MissingCredentialsError, alpaca.AlpacaFormatError, LabelFileError, OSError, ValueError,
)


# ---- argument plumbing ----------------------------------------------------------

def _common_scan_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--root", default="SPXW")
    p.add_argument("--file", type=Path, help="read a saved Cboe JSON instead of fetching")
    p.add_argument("--rate-percent", type=float, help="override the FRED rate (percent, e.g. 4.22)")
    p.add_argument("--min-edge", type=float, default=0.0, help="extra floor, index points")
    p.add_argument("--min-days", type=float, default=7.0)
    p.add_argument("--max-days", type=float, default=60.0)
    p.add_argument("--raw", action="store_true", help="no size filter and no cost floor (see everything)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="arbsentinel")
    sub = p.add_subparsers(dest="command")

    scan = sub.add_parser("scan", help="check European put-call parity on a live or saved SPX chain")
    _common_scan_args(scan)
    scan.add_argument("--expiry", type=date.fromisoformat, help="one expiry, YYYY-MM-DD (default: window)")
    scan.add_argument("--top", type=int, default=5, help="violations to print per expiry")

    am = sub.add_parser("scan-american", help="vertical-bound check on American single-name options (Alpaca)")
    am.add_argument("--underlying", required=True)
    am.add_argument("--feed", default="indicative")
    am.add_argument("--min-days", type=int, default=7)
    am.add_argument("--max-days", type=int, default=60)
    am.add_argument("--min-edge", type=float, default=0.0)
    am.add_argument("--top", type=int, default=5)
    am.add_argument("--raw", action="store_true")

    sp = sub.add_parser("spotcheck", help="compare the option-implied forward curve with the quoted spot (diagnostic)")
    _common_scan_args(sp)

    rc = sub.add_parser("recall", help="synthetic-injection recall curve on a saved or live clean chain")
    _common_scan_args(rc)
    rc.add_argument("--expiry", type=date.fromisoformat, required=True)
    rc.add_argument("--trials", type=int, default=100, help="injections per size")
    rc.add_argument("--seed", type=int, default=0)

    rec = sub.add_parser("record", help="poll the live chain and store raw snapshots in SQLite")
    rec.add_argument("--db", type=Path, required=True)
    rec.add_argument("--count", type=int, default=1)
    rec.add_argument("--interval", type=float, default=300.0, help="seconds between polls")
    rec.add_argument("--market-hours-only", action="store_true",
                     help="wait for the open, poll only 9:30-16:15 ET, stop at the close or on a weekend")

    rep = sub.add_parser("replay", help="rescan stored snapshots and save flagged events")
    _common_scan_args(rep)
    rep.add_argument("--db", type=Path, required=True)

    ev = sub.add_parser("events", help="export events for labelling, or import labels")
    ev.add_argument("--db", type=Path, required=True)
    grp = ev.add_mutually_exclusive_group(required=True)
    grp.add_argument("--export", type=Path)
    grp.add_argument("--import", dest="import_", type=Path)
    grp.add_argument("--show", type=int, metavar="EVENT_ID",
                     help="print the quotes around one incident, to help label it")
    ev.add_argument("--width", type=int, default=4, help="strikes shown either side (with --show)")
    ev.add_argument("--rate-percent", type=float,
                    help="rate for --show (percent); default is FRED today, which may differ from the replay's")
    ev.add_argument("--unlabeled-only", action="store_true")
    ev.add_argument("--config-id", help="required when events exist for more than one scan setting")

    st = sub.add_parser("status", help="what a database holds: snapshots, time span, labelling progress")
    st.add_argument("--db", type=Path, required=True)

    pr = sub.add_parser("precision", help="confirmed precision from labelled events")
    pr.add_argument("--db", type=Path, required=True)
    pr.add_argument("--config-id", help="required when events exist for more than one scan setting")
    return p


def _config(args) -> pipeline.ScanConfig:
    return pipeline.ScanConfig(
        root=args.root, min_days=args.min_days, max_days=args.max_days, min_edge=args.min_edge,
        leg_filter=None if args.raw else LegFilter(), costs=None if args.raw else CostModel(),
    )


def _rate(args) -> tuple[float, str]:
    if args.rate_percent is not None:
        return to_continuous(args.rate_percent), f"override {args.rate_percent}%"
    obs = fetch_risk_free_rate()
    return obs.continuous, f"FRED DGS3MO {obs.percent}% on {obs.day}"


def _snapshot(args) -> ChainSnapshot:
    payload = json.loads(args.file.read_text()) if args.file else cboe.fetch_payload()
    return cboe.parse_chain(payload)


def _describe_filters(cfg: pipeline.ScanConfig) -> str:
    if cfg.leg_filter is None and cfg.costs is None:
        return "filters: RAW (no size filter, no cost floor)"
    parts = []
    if cfg.leg_filter:
        parts.append(f"min size {cfg.leg_filter.min_size:g}")
    if cfg.costs:
        parts.append(f"cost floor base {cfg.costs.parity_base():.3f} pts + rate term")
    return "filters: " + ", ".join(parts)


# ---- commands -------------------------------------------------------------------

def _cmd_scan(args) -> int:
    snapshot = _snapshot(args)
    rate, note = _rate(args)
    cfg = _config(args)
    results, _ = pipeline.scan_snapshot(snapshot, cfg, rate, [args.expiry] if args.expiry else None)
    if not results:
        print(f"error: no {args.root} expiry between {cfg.min_days:g} and {cfg.max_days:g} days out", file=sys.stderr)
        return 1
    age = (datetime.now(timezone.utc) - snapshot.as_of).total_seconds() / 60
    print(f"snapshot {snapshot.as_of.isoformat()} ({age:.0f} min old), unparsed rows: {snapshot.n_unparsed}")
    print(f"r={rate:.4%} ({note}); {_describe_filters(cfg)}")
    for res in results:
        print(f"\n{res.root} {res.expiry}  T={res.tau * 365:.1f}d")
        print(f"strikes used: {len(res.intervals)}  skipped: {dict(Counter(s.reason for s in res.skipped)) or 0}")
        if res.time_unverified:
            print(f"time filters could not be checked on {res.time_unverified} strikes (source has no quote timestamps)")
        band = res.consensus_band
        if band:
            print(f"forward consensus band: low={band[0]:.2f} high={band[1]:.2f} "
                  f"({'consistent' if band[0] <= band[1] else 'INCONSISTENT'})")
        n_inc = len(pipeline.group_incidents(res.violations))
        print(f"violations: {len(res.violations)} pair(s) in {n_inc} incident(s)")
        for v in res.violations[: args.top]:
            print(f"  sell K={v.sell_strike:g} / buy K={v.buy_strike:g}  edge={v.edge_points:.2f} "
                  f"(floor {v.floor_points:.2f}) pts")
    return 0


def _cmd_scan_american(args) -> int:
    pages, fetched_at = alpaca.fetch_pages(args.underlying, args.feed)
    snapshot = alpaca.parse_snapshots(pages, fetched_at)
    leg_filter = None if args.raw else LegFilter(max_quote_age_s=60.0, max_call_put_gap_s=5.0)
    costs = None if args.raw else CostModel()
    print(f"{args.underlying}: {len(snapshot.quotes)} quotes, unparsed {snapshot.n_unparsed}, "
          f"feed {args.feed} (UNVERIFIED parser, see sources/alpaca.py)")
    roots = sorted({c.root for c in snapshot.quotes})
    for root in roots:
        for day, found, skipped in pipeline.scan_american_snapshot(
                snapshot, root, args.min_days, args.max_days, args.min_edge, leg_filter, costs):
            print(f"\n{root} {day}: {len(found)} violations, {len(skipped)} legs skipped "
                  f"{dict(Counter(s.reason for s in skipped)) or ''}")
            for v in found[: args.top]:
                print(f"  {v.bound.value} K={v.low_strike:g}/{v.high_strike:g} edge={v.edge_points:.3f} "
                      f"(floor {v.floor_points:.3f})")
    return 0


def _cmd_recall(args) -> int:
    snapshot = _snapshot(args)
    rate, note = _rate(args)
    cfg = _config(args)
    from arbsentinel.expiry import expiry_datetime, years_between
    tau = years_between(snapshot.as_of, expiry_datetime(args.root, args.expiry))
    legs = snapshot.legs(args.root, args.expiry)
    rep = run_recall(legs, rate, tau, snapshot.as_of, DEFAULT_MULTIPLES, args.trials, args.seed,
                     cfg.leg_filter, cfg.costs, cfg.min_edge)
    print(f"{args.root} {args.expiry} snapshot {snapshot.as_of.isoformat()}  r={rate:.4%} ({note})")
    print(_describe_filters(cfg))
    print(f"usable strikes {rep.n_usable_strikes}, eligible {rep.n_eligible_strikes}, "
          f"baseline violations {rep.baseline_violations}, seed {rep.seed}")
    print("injection size = multiple of that strike's call+put spread width; recall by size:")
    print("  multiple  trials  detected  recall  discarded")
    for r in rep.rows:
        print(f"  {r.multiple:>8g}  {r.trials:>6}  {r.detected:>8}  {r.recall:>6.1%}  {r.discarded:>9}")
    _print_thresholds(legs, rate, tau, snapshot.as_of, cfg, args.seed)
    print("NOTE: synthetic recall only. It shows the detector finds inconsistencies of a known "
          "size on a clean chain; it says nothing about whether real flags are real (precision).")
    return 0


def _print_thresholds(legs, rate, tau, as_of, cfg, seed) -> None:
    """Smallest detectable upward pricing error, in points and dollars, by distance from the forward."""
    from statistics import median

    from arbsentinel.parity import build_intervals

    ivs, _ = build_intervals(legs, rate, tau, cfg.leg_filter, as_of)
    if not ivs:
        return
    fwd = (max(i.low for i in ivs) + min(i.high for i in ivs)) / 2
    rows = detection_thresholds(legs, rate, tau, as_of, 60, seed, cfg.leg_filter, cfg.costs, cfg.min_edge)
    print(f"\nsmallest detectable upward pricing error (60 sampled strikes x call/put; forward ~{fwd:.0f}):")
    print("  distance from forward   n   median pts  (= $ per contract)   min     max   undetectable")
    for name, lo, hi in (("< 1%", 0.0, 0.01), ("1% to 3%", 0.01, 0.03), (">= 3%", 0.03, 9.9)):
        bucket = [d for k, _, d in rows if lo <= abs(k - fwd) / fwd < hi]
        found = [d for d in bucket if d is not None]
        if bucket:
            stats = (f"{median(found):>9.2f}  {median(found) * 100:>14,.0f}  {min(found):>8.2f} {max(found):>7.2f}"
                     if found else "        -                -         -       -")
            print(f"  {name:<22} {len(bucket):>3}  {stats}   {len(bucket) - len(found)}")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _cmd_spotcheck(args) -> int:
    snapshot = _snapshot(args)
    rate, note = _rate(args)
    res = spot_check(snapshot, args.root, rate, args.min_days, args.max_days)
    age = (datetime.now(timezone.utc) - snapshot.as_of).total_seconds() / 60
    print(f"snapshot {snapshot.as_of.isoformat()} ({age:.0f} min old), r={rate:.4%} ({note})")
    print(f"expiries fitted: {res.n_expiries}   max residual of forwards vs fitted curve: {res.max_residual:.2f} pts")
    print(f"implied dividend yield q = {res.implied_q:.2%}  (a sound curve should give a plausible SPX yield)")
    print(f"quoted spot  {res.spot:.2f}")
    print(f"fitted spot  {res.fitted_spot:.2f}")
    print(f"gap          {res.gap_points:+.2f} pts ({res.gap_bp:+.1f} bp); "
          f"near-the-money interval half-width is {res.atm_half_width:.2f} pts")
    print("This is a diagnostic, not a violation detector. A gap several times the half-width means "
          "the spot and the options are not describing the same moment or the same index level.")
    return 0


def _cmd_record(args) -> int:
    stored = unchanged = failed = polls = 0
    with Store(args.db) as store:
        while polls < args.count:
            if args.market_hours_only:
                state = session_state(_utcnow())
                if state in ("after", "closed_day"):
                    print(f"market {state.replace('_', ' ')}: stopping")
                    break
                if state == "before":
                    print("before the open: waiting")
                    time.sleep(args.interval)
                    continue
            polls += 1
            try:
                payload = cboe.fetch_payload()
                snap = cboe.parse_chain(payload)
                fingerprint = cboe.content_fingerprint(payload)
                if fingerprint == store.last_content_hash("cboe"):
                    unchanged += 1
                    print(f"[{polls}/{args.count}] {snap.as_of.isoformat()} unchanged since last snapshot, skipped")
                else:
                    sid = store.add_snapshot("cboe", snap.as_of, payload, fingerprint)
                    stored += bool(sid)
                    print(f"[{polls}/{args.count}] {snap.as_of.isoformat()} "
                          f"{'stored' if sid else 'duplicate time, skipped'} ({len(snap.quotes)} quotes)")
            except (cboe.SourceUnavailableError, cboe.SourceFormatError) as exc:
                failed += 1  # a long recording must survive one bad poll
                print(f"[{polls}/{args.count}] poll failed: {exc}", file=sys.stderr)
            if polls < args.count:
                time.sleep(args.interval)
        print(f"done: {stored} stored, {unchanged} unchanged, {failed} failed, "
              f"{store.count_snapshots()} snapshots in {args.db}")
    return 1 if polls and not (stored or unchanged) else 0


def _cmd_replay(args) -> int:
    rate, note = _rate(args)
    cfg = _config(args)
    config_id = cfg.fingerprint(rate)
    new = total = 0
    with Store(args.db) as store:
        n = 0
        for sid, _, payload in store.snapshots("cboe"):
            n += 1
            _, events = pipeline.scan_snapshot(cboe.parse_chain(payload), cfg, rate)
            total += len(events)
            new += store.add_events(sid, config_id, events)
        print(f"replayed {n} snapshots with r={rate:.4%} ({note}); {_describe_filters(cfg)}")
        print(f"config {config_id}: {total} incidents flagged, {new} newly stored")
        print("note: one rate is applied to every snapshot, not that day's historical rate.")
    return 0


def _show_event(store: Store, args) -> int:
    row, payload = store.event_context(args.show)
    if row["kind"] != "parity":
        print(f"error: --show supports parity incidents only (this one is {row['kind']})", file=sys.stderr)
        return 1
    rate, note = _rate(args)
    snapshot = cboe.parse_chain(payload)
    rows = neighborhood.neighborhood(
        snapshot, row["root"], date.fromisoformat(row["expiry"]), row["sell_strike"], row["buy_strike"],
        rate, LegFilter(), args.width)
    print(f"event {row['id']}  label: {row['label'] or '(none)'}  {row['n_pairs']} pair(s)  "
          f"top edge {row['edge_points']:.3f} vs floor {row['floor_points']:.3f} pts")
    print(f"snapshot {row['snapshot_as_of']}  r={rate:.4%} ({note})")
    print(neighborhood.render(rows))
    return 0


def _cmd_events(args) -> int:
    with Store(args.db) as store:
        if args.show is not None:
            return _show_event(store, args)
        if args.export:
            n = store.export_events_csv(args.export, args.unlabeled_only, args.config_id)
            print(f"exported {n} events to {args.export}; fill the 'label' column with real/noise/unclear")
        else:
            print(f"applied {store.import_labels_csv(args.import_)} labels")
    return 0


def _cmd_status(args) -> int:
    with Store(args.db) as store:
        info = store.summary()
    print(f"snapshots: {info['snapshots']}")
    if info["snapshots"]:
        print(f"span: {info['first']} to {info['last']}")
    if not info["configs"]:
        print("events: none yet (run replay)")
    for c in info["configs"]:
        print(f"config {c['config_id']}: {c['events']} incident(s), {c['labelled']} labelled, "
              f"{c['events'] - c['labelled']} to go")
    return 0


def _cmd_precision(args) -> int:
    with Store(args.db) as store:
        print(store.precision_report(args.config_id).render())
    return 0


COMMANDS = {
    "scan": _cmd_scan, "spotcheck": _cmd_spotcheck, "scan-american": _cmd_scan_american, "recall": _cmd_recall,
    "record": _cmd_record, "replay": _cmd_replay, "events": _cmd_events, "status": _cmd_status, "precision": _cmd_precision,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    try:
        return COMMANDS[args.command](args)
    except EXPECTED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
