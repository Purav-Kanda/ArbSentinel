"""Cboe delayed-quotes source.

Parsing is a pure function of a dict so it can be tested with no network; the one
function that touches the network is kept separate and tiny.

Facts verified by hand on 2026-10-16 and 2026-10-23, not guaranteed by Cboe:
  * top-level "timestamp" is UTC and close to the fetch time (e.g. 22:00:31 at 18:00 ET), but on a
    live run it drifted from our own fetch time by tens of seconds, so it is when Cboe produced the response
  * "last_trade_time" strings are America/New_York wall-clock times
  * quotes are ~15 minutes delayed and there is ONE timestamp for the whole chain,
    so per-quote timestamps do not exist in this feed
This is a public CDN endpoint behind Cboe's own website, not a documented API.
"""

from __future__ import annotations

import hashlib
import json
import math
import urllib.request
from datetime import datetime, timezone

from arbsentinel.expiry import NEW_YORK
from arbsentinel.models import ChainSnapshot, Contract, Quote

URL = "https://cdn.cboe.com/api/global/delayed_quotes/options/{symbol}.json"


class SourceFormatError(ValueError):
    """The payload does not look like the Cboe chain format we expect."""


class SourceUnavailableError(RuntimeError):
    """The network call failed (offline, timeout, HTTP error)."""


def fetch_payload(symbol: str = "_SPX", timeout: float = 60.0) -> dict:
    req = urllib.request.Request(
        URL.format(symbol=symbol),
        headers={"User-Agent": "arbsentinel/0.1 (open-source research project)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # follows the 307 to cdn-api
            return json.load(resp)
    except (OSError, ValueError) as exc:
        raise SourceUnavailableError(f"could not fetch Cboe chain {symbol}: {exc}") from exc


def content_fingerprint(payload: dict) -> str:
    """Hash of the market content only (not the fetch timestamp).

    Cboe stamps each response with roughly the time it was generated, so two polls after the close
    differ in `timestamp` but hold identical quotes. Comparing this fingerprint is how a
    recorder tells "the market moved" from "I asked again".
    """
    try:
        rows = sorted(
            (r["option"], r["bid"], r["ask"], r.get("bid_size"), r.get("ask_size"))
            for r in payload["data"]["options"]
        )
    except (KeyError, TypeError) as exc:
        raise SourceFormatError(f"cannot fingerprint payload: {exc!r}") from exc
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()[:16]


def _parse_trade_time(raw: object) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        local = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=NEW_YORK)
    except ValueError:
        return None
    return local.astimezone(timezone.utc)


def _parse_spot(raw: object) -> float | None:
    """The quoted index level, or None if absent or unusable. The detector never needs it."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def parse_chain(payload: dict) -> ChainSnapshot:
    try:
        as_of = datetime.strptime(payload["timestamp"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        data = payload["data"]
        rows = data["options"]
    except (KeyError, TypeError, ValueError) as exc:
        raise SourceFormatError(f"unexpected Cboe payload shape: {exc!r}") from exc

    spot = _parse_spot(data.get("current_price"))
    quotes: dict[Contract, Quote] = {}
    unparsed = 0
    for row in rows:
        try:
            contract = Contract.from_occ(row["option"])
            quotes[contract] = Quote(
                bid=float(row["bid"]),
                ask=float(row["ask"]),
                bid_size=float(row.get("bid_size") or 0.0),
                ask_size=float(row.get("ask_size") or 0.0),
                last_trade_time=_parse_trade_time(row.get("last_trade_time")),
            )
        except (KeyError, TypeError, ValueError):
            unparsed += 1  # counted and reported, never silently dropped
    return ChainSnapshot(
        as_of=as_of,
        spot=spot,
        quotes=quotes,
        n_unparsed=unparsed,
    )
