"""Builders for synthetic option chains whose true forward is known exactly."""

from __future__ import annotations

import csv
import math
from datetime import datetime, timezone

from arbsentinel.models import Quote, Right

AS_OF = datetime(2026, 10, 23, 22, 0, 0, tzinfo=timezone.utc)
EXPIRY_ISO = "2026-11-20"
EXPIRY_SYMBOL = "261120"


def make_legs(forward, strikes, rate=0.0, tau=0.08, half=0.5, put_mid=20.0):
    """Quotes obeying parity with forward `forward`; every bid/ask is mid -/+ `half`.

    With these quotes C_mid - P_mid = e^(-rT)(F - K) exactly, so any violation a test
    sees was put there on purpose.
    """
    disc = math.exp(-rate * tau)
    legs = {}
    for k in strikes:
        gap = disc * (forward - k)          # C_mid - P_mid must equal this
        p_mid = put_mid + max(0.0, -gap)    # keep both prices positive at every strike
        c_mid = p_mid + gap
        legs[k] = {
            Right.CALL: Quote(c_mid - half, c_mid + half, 10, 10),
            Right.PUT: Quote(p_mid - half, p_mid + half, 10, 10),
        }
    return legs


def shift_call(legs, strike, delta):
    """Move the call bid and ask at one strike by `delta` (positive = call too rich)."""
    q = legs[strike][Right.CALL]
    legs[strike][Right.CALL] = Quote(q.bid + delta, q.ask + delta, q.bid_size, q.ask_size)
    return legs


def cboe_payload(legs, root="SPXW", expiry_symbol=EXPIRY_SYMBOL, spot=7650.0):
    """Wrap legs in the JSON shape Cboe serves."""
    rows = []
    for k, pair in legs.items():
        for right, q in pair.items():
            rows.append({
                "option": f"{root}{expiry_symbol}{right.value}{int(round(k * 1000)):08d}",
                "bid": q.bid, "ask": q.ask, "bid_size": q.bid_size, "ask_size": q.ask_size,
                "last_trade_time": "2026-10-23T16:14:59",
            })
    return {
        "timestamp": AS_OF.strftime("%Y-%m-%d %H:%M:%S"),
        "data": {"current_price": spot, "options": rows},
    }


def read_csv(path):
    """All rows of a CSV file as dicts (the handle is closed before returning)."""
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
