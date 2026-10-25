"""Plain data types. No I/O and no pricing logic live here."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum


class Right(str, Enum):
    CALL = "C"
    PUT = "P"


_OCC = re.compile(r"^(?P<root>[A-Z]{1,6})(?P<ymd>\d{6})(?P<right>[CP])(?P<strike>\d{8})$")


@dataclass(frozen=True, order=True)
class Contract:
    """One listed option, identified the way OCC symbols identify it."""

    root: str
    expiry: date
    right: Right
    strike: float

    @classmethod
    def from_occ(cls, symbol: str) -> Contract:
        """Parse e.g. 'SPXW261120C07650000' (strike is price * 1000, 8 digits)."""
        m = _OCC.match(symbol)
        if m is None:
            raise ValueError(f"not an OCC option symbol: {symbol!r}")
        expiry = datetime.strptime(m["ymd"], "%y%m%d").date()
        return cls(m["root"], expiry, Right(m["right"]), int(m["strike"]) / 1000.0)


@dataclass(frozen=True)
class Quote:
    """Top-of-book quote for one option. Prices are index points, not dollars."""

    bid: float
    ask: float
    bid_size: float = 0.0
    ask_size: float = 0.0
    last_trade_time: datetime | None = None  # timezone-aware UTC when present
    # When the exchange stamped THIS quote. Cboe's delayed feed does not provide it
    # (None); Alpaca's snapshots do. Time-based filters only act when it is known.
    quote_time: datetime | None = None

    def __post_init__(self) -> None:
        # NaN compares False to everything, so a NaN size would slip past a size filter and an
        # infinite price would produce an infinite "profit". Refuse them at the door; every
        # source's parser counts a ValueError here as an unparsed row.
        for name in ("bid", "ask", "bid_size", "ask_size"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"{name} must be a finite number, got {getattr(self, name)!r}")

    @property
    def is_two_sided(self) -> bool:
        """True when a real market exists: both sides posted and not crossed.

        A zero bid means nobody is bidding, so there is no price you could sell at.
        ask < bid is a crossed quote, which is bad data rather than a market.
        """
        return self.bid > 0 and self.ask > 0 and self.ask >= self.bid


@dataclass(frozen=True)
class ChainSnapshot:
    """Every quote for one underlying at one moment, as reported by the source."""

    as_of: datetime  # timezone-aware UTC
    spot: float | None
    quotes: dict[Contract, Quote] = field(default_factory=dict)
    n_unparsed: int = 0  # rows the source gave us that we could not understand

    def expiries(self, root: str) -> list[date]:
        return sorted({c.expiry for c in self.quotes if c.root == root})

    def legs(self, root: str, expiry: date) -> dict[float, dict[Right, Quote]]:
        """Group one expiry's quotes by strike: {strike: {CALL: quote, PUT: quote}}."""
        out: dict[float, dict[Right, Quote]] = {}
        for contract, quote in self.quotes.items():
            if contract.root == root and contract.expiry == expiry:
                out.setdefault(contract.strike, {})[contract.right] = quote
        return out
