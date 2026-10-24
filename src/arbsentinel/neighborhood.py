"""Show the quotes around a flagged incident so a human can label it.

Labelling means answering "is this a real mispricing or a bad quote?". That needs the
actual quotes next to the strikes that were flagged, plus their neighbours, not a one-line
summary. This module only formats what the detector already computed; it decides nothing.

The "mid vs median" column is for the reader's eye only. It is the distance of a strike's
interval midpoint from the median midpoint of the whole expiry, so an outlier strike stands
out. It is never used to flag anything (midpoints are not tradable prices).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from statistics import median

from arbsentinel.expiry import expiry_datetime, years_between
from arbsentinel.filters import LegFilter
from arbsentinel.models import ChainSnapshot, Quote, Right
from arbsentinel.parity import build_intervals


@dataclass(frozen=True)
class Row:
    strike: float
    call: Quote
    put: Quote
    low: float | None          # None when the strike was skipped
    high: float | None
    skipped: str | None
    mid_vs_median: float | None
    mark: str                  # "SELL", "BUY" or ""


def _window(strikes: list[float], center: float, width: int) -> set[float]:
    if center not in strikes:
        return set()
    i = strikes.index(center)
    return set(strikes[max(0, i - width): i + width + 1])


def neighborhood(
    snapshot: ChainSnapshot,
    root: str,
    expiry: date,
    sell_strike: float,
    buy_strike: float,
    rate: float,
    leg_filter: LegFilter | None = None,
    width: int = 4,
) -> list[Row]:
    """Rows for `width` strikes either side of the sell and buy strikes, in strike order."""
    if width < 0:
        raise ValueError("width must be >= 0")
    legs = snapshot.legs(root, expiry)
    tau = years_between(snapshot.as_of, expiry_datetime(root, expiry))
    intervals, skipped = build_intervals(legs, rate, tau, leg_filter, snapshot.as_of)
    by_strike = {iv.strike: iv for iv in intervals}
    why = {s.strike: s.reason for s in skipped}
    centre = median((iv.low + iv.high) / 2 for iv in intervals) if intervals else None

    complete = sorted(k for k, pair in legs.items() if Right.CALL in pair and Right.PUT in pair)
    keep = _window(complete, sell_strike, width) | _window(complete, buy_strike, width)
    rows = []
    for k in sorted(keep):
        iv = by_strike.get(k)
        rows.append(Row(
            strike=k, call=legs[k][Right.CALL], put=legs[k][Right.PUT],
            low=iv.low if iv else None, high=iv.high if iv else None,
            skipped=None if iv else why.get(k, "unknown"),
            mid_vs_median=((iv.low + iv.high) / 2 - centre) if iv and centre is not None else None,
            mark="SELL" if k == sell_strike else "BUY" if k == buy_strike else "",
        ))
    return rows


def render(rows: list[Row]) -> str:
    head = (f"{'strike':>8}  {'call bid/ask (sizes)':<26}{'put bid/ask (sizes)':<26}"
            f"{'fwd low':>9}{'fwd high':>10}{'mid vs median':>15}  note")
    out = [head]
    for r in rows:
        def q(x: Quote) -> str:
            return f"{x.bid:g}/{x.ask:g} ({x.bid_size:g}x{x.ask_size:g})"
        if r.skipped:
            fwd = f"{'-':>9}{'-':>10}{'-':>15}"
            note = f"skipped: {r.skipped}"
        else:
            fwd = f"{r.low:>9.2f}{r.high:>10.2f}{r.mid_vs_median:>+15.2f}"
            note = r.mark
        out.append(f"{r.strike:>8g}  {q(r.call):<26}{q(r.put):<26}{fwd}  {note}".rstrip())
    return "\n".join(out)
