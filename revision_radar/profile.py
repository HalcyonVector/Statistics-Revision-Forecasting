"""Describe systematic revision and growth sign changes at each maturity horizon."""

import math
from collections import defaultdict

import numpy as np
from scipy.stats import false_discovery_control, t

from revision_radar.benchmark import HORIZONS
from revision_radar.forecast import direction


def bias_interval(rows, horizon, step):
    """Bartlett HAC interval for a mean with gaps kept on the reference-period grid."""
    lag = math.ceil(horizon / step) - 1
    count = len(rows)
    if count < max(20, 2 * (lag + 1)):
        return None, None, None
    values = {}
    for row in rows:
        period = row["reference_period"]
        index = period.year * 12 + period.month
        values[index] = row[f"target_rev_{horizon}"]
    if len(values) != count:
        raise ValueError("Revision profile contains duplicate reference periods")
    mean = sum(values.values()) / count
    centered = {index: value - mean for index, value in values.items()}
    variance = sum(value * value for value in centered.values())
    for offset in range(1, lag + 1):
        covariance = sum(
            value * centered.get(index - step * offset, 0.0) for index, value in centered.items()
        )
        variance += 2 * (1 - offset / (lag + 1)) * covariance
    if variance <= 1e-15:
        return None, None, None
    error = math.sqrt(variance / (count * (count - 1)))
    half_width = float(t.ppf(0.975, count - 1)) * error
    p_value = float(2 * t.sf(abs(mean / error), count - 1))
    return mean - half_width, mean + half_width, p_value


def revision_profile(rows):
    dimensions = ("country", "indicator", "source", "date_precision", "units")
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[key] for key in dimensions)].append(row)
    for horizon in HORIZONS:
        results = []
        target = f"target_rev_{horizon}"
        final = f"value_at_{horizon}"
        for key, group in sorted(groups.items()):
            matured = [row for row in group if row[target] is not None]
            ordinary = [row for row in matured if not row[f"benchmark_{horizon}"]]
            values = [row[target] for row in ordinary]
            count = len(values)
            flags = [direction(value) for value in values]
            step = 3 if key[-1] == "qoq_annualized_pp" else 1
            lower, upper, p_value = bias_interval(ordinary, horizon, step)
            down = sum(row["first_value"] > 0 > row[final] for row in ordinary)
            up = sum(row["first_value"] < 0 < row[final] for row in ordinary)
            results.append(
                {
                    **dict(zip(dimensions, key, strict=True)),
                    "horizon_months": horizon,
                    "total_releases": len(group),
                    "target_available": len(matured),
                    "benchmark_excluded": len(matured) - count,
                    "n": count,
                    "verified_first_releases": sum(row["first_release_verified"] for row in ordinary),
                    "mean_revision_pp": sum(values) / count if count else None,
                    "median_revision_pp": float(np.median(values)) if count else None,
                    "mean_absolute_revision_pp": sum(map(abs, values)) / count if count else None,
                    "revised_up": flags.count("up"),
                    "revised_down": flags.count("down"),
                    "negligible": flags.count("negligible"),
                    "growth_to_contraction": down,
                    "contraction_to_growth": up,
                    "growth_sign_flip_rate": (down + up) / count if count else None,
                    "mean_ci95_lower_pp": lower,
                    "mean_ci95_upper_pp": upper,
                    "bias_p": p_value,
                    "bias_q": None,
                }
            )
        tested = [result for result in results if result["bias_p"] is not None]
        if tested:
            adjusted = false_discovery_control([result["bias_p"] for result in tested], method="by")
            for result, value in zip(tested, adjusted, strict=True):
                result["bias_q"] = float(value)
        yield from results
