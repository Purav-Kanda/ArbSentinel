"""Alpaca options snapshots (free tier uses the "indicative" feed).

STATUS: UNVERIFIED AGAINST THE LIVE API. No API key was available when this was
written, so the response shape below comes from reading Alpaca's documentation and
from memory of their v1beta1 snapshots endpoint:

    {"snapshots": {"AAPL261120C00200000": {"latestQuote": {"ap":..,"as":..,"bp":..,"bs":..,"t":".."},
                                            "latestTrade": {"t": ".."}}, ...},
     "next_page_token": null}

The parser is written defensively and tested against a fixture in this shape. The first
real call may disagree; if it does, fix the parser and record it in DESIGN_DECISIONS.md.

Alpaca's indicative feed is documented as modified, not true OPRA quotes, so results on
it are not the same thing as results on a consolidated feed.

Unlike Cboe, each quote carries its own timestamp ("t"), which is what lets the
staleness and call/put sync-gap filters actually run on this source.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from arbsentinel.models import ChainSnapshot, Contract, Quote

URL = "https://data.alpaca.markets/v1beta1/options/snapshots/{underlying}"


class MissingCredentialsError(RuntimeError):
    pass


class AlpacaFormatError(ValueError):
    pass


def parse_timestamp(raw: object) -> datetime | None:
    """RFC 3339 with 'Z' and up to nanosecond digits -> aware UTC (microsecond precision)."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip().replace("Z", "+00:00")
    if "." in text:
        head, rest = text.split(".", 1)
        digits = ""
        while rest and rest[0].isdigit():
            digits, rest = digits + rest[0], rest[1:]
        text = f"{head}.{digits[:6].ljust(6, '0')}{rest}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_snapshots(pages: list[dict], fetched_at: datetime) -> ChainSnapshot:
    """Merge one or more response pages into a ChainSnapshot taken at `fetched_at`."""
    if fetched_at.tzinfo is None:
        raise ValueError("fetched_at must be timezone-aware")
    quotes: dict[Contract, Quote] = {}
    unparsed = 0
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("snapshots"), dict):
            raise AlpacaFormatError("response has no 'snapshots' object")
        for symbol, snap in page["snapshots"].items():
            try:
                contract = Contract.from_occ(symbol)
                lq = snap["latestQuote"]
                trade_time = parse_timestamp((snap.get("latestTrade") or {}).get("t"))
                quotes[contract] = Quote(
                    bid=float(lq["bp"]),
                    ask=float(lq["ap"]),
                    bid_size=float(lq.get("bs") or 0.0),
                    ask_size=float(lq.get("as") or 0.0),
                    last_trade_time=trade_time,
                    quote_time=parse_timestamp(lq.get("t")),
                )
            except (KeyError, TypeError, ValueError):
                unparsed += 1
    return ChainSnapshot(as_of=fetched_at, spot=None, quotes=quotes, n_unparsed=unparsed)


def credentials_from_env() -> tuple[str, str]:
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise MissingCredentialsError(
            "set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY (see .env.example)"
        )
    return key, secret


def fetch_pages(underlying: str, feed: str = "indicative", max_pages: int = 50,
                timeout: float = 30.0) -> tuple[list[dict], datetime]:
    key, secret = credentials_from_env()
    pages: list[dict] = []
    token: str | None = None
    fetched_at = datetime.now(timezone.utc)
    for _ in range(max_pages):
        params = {"feed": feed, "limit": "1000"}
        if token:
            params["page_token"] = token
        req = urllib.request.Request(
            URL.format(underlying=underlying) + "?" + urllib.parse.urlencode(params),
            headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            page = json.load(resp)
        pages.append(page)
        token = page.get("next_page_token")
        if not token:
            break
    return pages, fetched_at
