"""Noise handling that the math alone cannot do, and the cost floor.

Design rule: do NOT add a filter for something the interval test already handles.
Wide bid/ask spreads need no "max spread" filter, because a wide spread widens the
forward interval and so makes a violation harder to claim (see parity.py). What is
left for this module is what the intervals cannot see:

  * size       a quote with nobody behind it is not a price you can trade
  * staleness  a quote stamped long before the snapshot may be a dead quote
  * sync gap   a call and put stamped far apart may describe two different markets

Time-based checks need a per-quote timestamp. If a source has none (Cboe), those
checks cannot run, and the engine reports how many strikes went unchecked instead of
pretending they were verified.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from arbsentinel.models import Quote


@dataclass(frozen=True)
class LegFilter:
    min_size: float = 1.0                       # contracts on BOTH sides of each leg
    max_quote_age_s: float | None = None        # snapshot time minus quote time
    max_call_put_gap_s: float | None = None     # |call quote time - put quote time|

    def quote_reason(self, quote: Quote, as_of: datetime) -> str | None:
        if min(quote.bid_size, quote.ask_size) < self.min_size:
            return "size_below_min"
        stale = (
            self.max_quote_age_s is not None and quote.quote_time is not None
            and (as_of - quote.quote_time).total_seconds() > self.max_quote_age_s
        )
        return "stale_quote" if stale else None

    def pair_reason(self, call: Quote, put: Quote, as_of: datetime) -> str | None:
        for name, quote in (("call", call), ("put", put)):
            why = self.quote_reason(quote, as_of)
            if why:
                return f"{name}_{why}"
        out_of_sync = (
            self.max_call_put_gap_s is not None and call.quote_time and put.quote_time
            and abs((call.quote_time - put.quote_time).total_seconds()) > self.max_call_put_gap_s
        )
        return "call_put_time_gap" if out_of_sync else None

    def time_checks_unverifiable(self, *quotes: Quote) -> bool:
        """True if a time check is switched on but a quote has no timestamp to check."""
        wanted = self.max_quote_age_s is not None or self.max_call_put_gap_s is not None
        return wanted and any(q.quote_time is None for q in quotes)


@dataclass(frozen=True)
class CostModel:
    """Smallest profit (index points, per 1x contract) worth calling a violation.

    floor = fees + one tick + rate uncertainty, each for a stated reason:

    fees        Every leg of the trade pays a per-contract fee. A parity trade has 4
                legs (two synthetics), a vertical spread has 2. The default $0.59 is
                the SPXW fee Alpaca's index-options page listed for premiums >= $1
                (read second-hand on 2026-10-16, to be re-verified). Divided by the
                100x multiplier to convert dollars to index points.
    tick        Options trade in discrete price steps; an edge smaller than one step
                cannot be captured reliably. 0.05 is my understanding of the SPX
                increment for options under $3. TO VERIFY against Cboe's spec.
    rate term   Our r is a proxy, not the desk's discount curve. If r is off by
                `rate_uncertainty`, the forward-interval gap for two strikes dK apart
                moves by about rate_uncertainty * T * dK. Only applies to parity.
    """

    fee_per_contract_usd: float = 0.59
    multiplier: int = 100
    min_tick: float = 0.05
    rate_uncertainty: float = 0.0025   # 25 bp

    def fees_points(self, legs: int) -> float:
        return self.fee_per_contract_usd * legs / self.multiplier

    def parity_base(self) -> float:
        """Floor for a pair with no strike gap: fees on 4 legs + one tick."""
        return self.fees_points(4) + self.min_tick

    def parity_floor(self, strike_gap: float, tau: float) -> float:
        return self.parity_base() + self.rate_uncertainty * tau * abs(strike_gap)

    def vertical_floor(self) -> float:
        """2 legs, no rate dependence: American bounds do not use r at all."""
        return self.fees_points(2) + self.min_tick
