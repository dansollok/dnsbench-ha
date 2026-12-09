"""Descriptive statistics on full precision values.

* Median: mean of the two middle values when n is even.
* p95: nearest rank, the value at rank ceil(0.95 * n) (1-based).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

P95_MIN_OBSERVATIONS = 20


def median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2:
        return float(s[mid])
    return (s[mid - 1] + s[mid]) / 2


def percentile_nearest_rank(values: Sequence[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    # Round away tiny float noise (0.95 * 20 = 19.000000000000004) before ceil.
    rank = math.ceil(round(pct / 100 * len(s), 9))
    rank = min(max(rank, 1), len(s))
    return float(s[rank - 1])


def p95(values: Sequence[float]) -> float | None:
    return percentile_nearest_rank(values, 95)


def mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return math.fsum(values) / len(values)


@dataclass(slots=True)
class Summary:
    count: int
    min: float | None
    median: float | None
    mean: float | None
    p95: float | None
    max: float | None
    p95_low_n: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def summarize(values: Sequence[float]) -> Summary:
    vals = [float(v) for v in values]
    return Summary(
        count=len(vals),
        min=min(vals) if vals else None,
        median=median(vals),
        mean=mean(vals),
        p95=p95(vals),
        max=max(vals) if vals else None,
        p95_low_n=0 < len(vals) < P95_MIN_OBSERVATIONS,
    )
