"""Turn human labels on flagged events into an honest precision figure.

Precision here means: of the events a person reviewed and judged real-or-noise, what
fraction were real. It is only meaningful once EVERY event in the window is labelled, so
the report says loudly when review is incomplete, and it shows a confidence interval
because with a few dozen events the uncertainty is large.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

LABELS = ("real", "noise", "unclear")


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion. Behaves sensibly at 0, n and small n."""
    if n <= 0:
        raise ValueError("n must be positive")
    if not 0 <= successes <= n:
        raise ValueError("successes must be between 0 and n")
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True)
class PrecisionReport:
    real: int
    noise: int
    unclear: int
    unlabeled: int

    @property
    def decided(self) -> int:
        return self.real + self.noise

    @property
    def complete(self) -> bool:
        return self.unlabeled == 0

    @property
    def precision(self) -> float | None:
        return self.real / self.decided if self.decided else None

    @property
    def interval(self) -> tuple[float, float] | None:
        return wilson_interval(self.real, self.decided) if self.decided else None

    def render(self) -> str:
        total = self.real + self.noise + self.unclear + self.unlabeled
        lines = [f"events: {total}  real: {self.real}  noise: {self.noise}  "
                 f"unclear: {self.unclear}  unlabeled: {self.unlabeled}"]
        if not self.complete:
            lines.append(f"INCOMPLETE REVIEW: {self.unlabeled} events still unlabeled. "
                         "Do not quote a precision figure until every event is labelled.")
        if self.precision is None:
            lines.append("precision: n/a (no events labelled real or noise)")
        else:
            lo, hi = self.interval
            lines.append(f"confirmed precision: {self.real}/{self.decided} = {self.precision:.1%} "
                         f"(95% Wilson interval {lo:.1%} to {hi:.1%})")
            if self.unclear:
                lines.append(f"{self.unclear} 'unclear' events are excluded from that ratio; "
                             "report them alongside it.")
        return "\n".join(lines)
