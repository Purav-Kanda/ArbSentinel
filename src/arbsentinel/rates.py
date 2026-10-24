"""Risk-free rate from FRED. Never hardcoded.

Uses FRED's keyless CSV endpoint for the 3-month Treasury constant-maturity series
(DGS3MO), so no secret has to be stored for the core SPX check.
"""

from __future__ import annotations

import csv
import io
import math
import urllib.request
from dataclasses import dataclass
from datetime import date

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
TENOR_YEARS = 0.25  # 3-month bill


class RateUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class RateObservation:
    day: date
    percent: float  # as FRED publishes it, e.g. 4.22

    @property
    def continuous(self) -> float:
        return to_continuous(self.percent)


def to_continuous(percent: float, tenor_years: float = TENOR_YEARS) -> float:
    """Turn a quoted simple annual yield into a continuously compounded rate.

    Treasury bill yields are quoted as simple annualised rates: 1 dollar grows to
    1 + y*tau over tau years. Our pricing uses exp(r*T), so r = ln(1 + y*tau) / tau.
    For 4.22% the difference is only ~3 bp, but it is the correct convention.
    """
    return math.log1p(percent / 100.0 * tenor_years) / tenor_years


def parse_fred_csv(text: str) -> RateObservation:
    """Latest non-missing observation. FRED writes '.' (or blank) for holidays."""
    rows = list(csv.reader(io.StringIO(text)))
    for row in reversed(rows[1:]):  # rows[0] is the header
        if len(row) >= 2 and row[1].strip() not in ("", "."):
            return RateObservation(date.fromisoformat(row[0]), float(row[1]))
    raise RateUnavailableError("no usable observation in FRED response")


def fetch_risk_free_rate(series: str = "DGS3MO", timeout: float = 15.0) -> RateObservation:
    # No custom User-Agent on purpose: FRED's CSV endpoint hung on a custom one in
    # testing and answers Python's default. If it ever blocks us, use the official
    # API with a key rather than trying to look like a browser.
    try:
        with urllib.request.urlopen(FRED_URL.format(series=series), timeout=timeout) as resp:
            return parse_fred_csv(resp.read().decode("utf-8"))
    except (OSError, ValueError) as exc:  # URLError, timeouts, bad CSV values
        raise RateUnavailableError(f"could not get {series} from FRED: {exc}") from exc
