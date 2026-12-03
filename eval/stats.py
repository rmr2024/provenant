"""Confidence intervals for benchmark rates."""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Hashable, Sequence


def cluster_bootstrap_ci(
    values: Sequence[float],
    clusters: Sequence[Hashable] | None = None,
    n_resamples: int = 10_000,
    alpha: float = 0.05,
    seed: int = 2026,
) -> tuple[float, float, float]:
    """Mean and percentile bootstrap (1 - alpha) CI, resampling whole clusters (e.g. user tasks).

    With one value per cluster this is the ordinary bootstrap. Returns (mean, low, high).
    """
    if not values:
        return float("nan"), float("nan"), float("nan")
    clusters = list(clusters) if clusters is not None else list(range(len(values)))
    groups: dict[Hashable, list[float]] = defaultdict(list)
    for v, c in zip(values, clusters, strict=True):
        groups[c].append(float(v))
    sums = [(sum(g), len(g)) for g in groups.values()]
    rng = random.Random(seed)
    k = len(sums)
    stats = []
    for _ in range(n_resamples):
        s = n = 0.0
        for _ in range(k):
            gs, gn = sums[rng.randrange(k)]
            s += gs
            n += gn
        stats.append(s / n)
    stats.sort()
    lo = stats[int((alpha / 2) * n_resamples)]
    hi = stats[min(n_resamples - 1, int((1 - alpha / 2) * n_resamples))]
    return sum(values) / len(values), lo, hi


def fmt_rate(values, clusters=None) -> str:
    mean, lo, hi = cluster_bootstrap_ci(values, clusters)
    k = int(sum(values))
    return f"{mean:.1%} ({k}/{len(values)}; 95% CI {lo:.1%}–{hi:.1%})"
