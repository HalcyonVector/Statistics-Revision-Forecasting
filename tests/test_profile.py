from datetime import date

import numpy as np
import pytest

from revision_radar.benchmark import HORIZONS
from revision_radar.profile import bias_interval, revision_profile
from revision_radar.store import shift_months


def test_profile_keeps_sign_changes_separate_from_revision_direction():
    sample = []
    for index in range(26):
        initial, change = (0.2, -0.4) if index == 0 else (-0.2, 0.4) if index == 1 else (2, 0.5)
        row = {
            "country": "GBR",
            "indicator": "real_gdp",
            "source": "ons",
            "date_precision": "month",
            "units": "qoq_annualized_pp",
            "reference_period": shift_months(date(2012, 1, 1), 3 * index),
            "first_value": initial,
            "first_release_verified": index < 2,
        }
        for horizon in HORIZONS:
            row[f"target_rev_{horizon}"] = change if index != 25 else None
            row[f"value_at_{horizon}"] = initial + change if index != 25 else None
            row[f"benchmark_{horizon}"] = index == 24
        sample.append(row)
    (profile,) = [row for row in revision_profile(sample) if row["horizon_months"] == 12]
    assert profile["total_releases"] == 26
    assert profile["target_available"] == 25
    assert profile["benchmark_excluded"] == 1
    assert profile["n"] == 24
    assert profile["verified_first_releases"] == 2
    assert (profile["revised_up"], profile["revised_down"]) == (23, 1)
    assert (profile["growth_to_contraction"], profile["contraction_to_growth"]) == (1, 1)
    assert profile["growth_sign_flip_rate"] == pytest.approx(2 / 24)
    assert 0 <= profile["bias_p"] <= profile["bias_q"] <= 1


def test_bias_interval_respects_gaps_between_reference_periods():
    rows = [{"reference_period": date(1990 + i, 1, 1), "target_rev_12": float(i % 5)} for i in range(25)]
    low, high, _ = bias_interval(rows, 12, 3)
    small_sample_sd = np.std([r["target_rev_12"] for r in rows], ddof=1)
    assert (high - low) / 2 == pytest.approx(2.06389856 * small_sample_sd / 5)
    assert bias_interval(rows[:10], 12, 3) == (None, None, None)
