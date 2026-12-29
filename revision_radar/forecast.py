"""Rolling-origin baselines, LightGBM forecasts and evaluation."""

import json
import math
from collections import defaultdict
from functools import lru_cache
from itertools import groupby

import numpy as np
from lightgbm import LGBMRegressor
from scipy.stats import t
from sklearn.feature_extraction import DictVectorizer

from revision_radar.benchmark import FEATURE_SERIES
from revision_radar.store import digest

TARGET = "target_rev_12"
KNOWN = "target_known_at_12"
MODEL_CONFIG = {
    "objective": "regression_l1",
    "n_estimators": 100,
    "learning_rate": 0.045,
    "num_leaves": 12,
    "min_child_samples": 15,
    "random_state": 17,
    "n_jobs": 1,
    "verbosity": -1,
    "deterministic": True,
    "force_col_wise": True,
}
MODEL_METHOD = "1.0"


def direction(value):
    return "negligible" if abs(value) < 0.1 else "up" if value > 0 else "down"


def group_key(row):
    return row["country"], row["indicator"]


def eligible(row, origin):
    return (
        row[TARGET] is not None
        and not row["benchmark_12"]
        and row["first_release_date"] < origin
        and row[KNOWN] < origin
    )


def ordered(rows):
    return sorted(rows, key=lambda row: (row["first_release_date"], *group_key(row), row["reference_period"]))


@lru_cache(maxsize=16384)
def features(snapshot):
    values = json.loads(snapshot)["features"]
    for indicator in FEATURE_SERIES:
        values.setdefault(f"lag_{indicator}", np.nan)
    return values


def fit_line(x, y):
    matrix = np.column_stack((np.ones(len(x)), x))
    return np.linalg.lstsq(matrix, y, rcond=None)[0]


def baselines(row, group):
    output = {"zero": 0.0}
    if not group:
        return output
    revisions = np.array([past[TARGET] for past in group])
    output["mean"] = float(revisions.mean())
    if len(group) >= 12:
        # AR(1) is fitted on consecutive reference periods with matured labels.
        step = 3 if row["units"] == "qoq_annualized_pp" else 1
        months = np.array(
            [past["reference_period"].year * 12 + past["reference_period"].month for past in group]
        )
        adjacent = np.diff(months) == step
        if adjacent.sum() >= 8:
            x, y = revisions[:-1][adjacent], revisions[1:][adjacent]
            target = row["reference_period"]
            gap = (target.year * 12 + target.month - months[-1]) // step
            prediction = revisions[-1]
            intercept, slope = fit_line(x, y)
            for _ in range(max(1, gap)):
                prediction = intercept + slope * prediction
            output["ar1"] = float(prediction)
        first = np.array([past["first_value"] for past in group])
        intercept, slope = fit_line(first, first + revisions)
        output["mincer_zarnowitz"] = float(intercept + (slope - 1) * row["first_value"])
    return output


class LightGBM:
    def __init__(self, rows):
        self.encoder = DictVectorizer(sparse=False)
        matrix = self.encoder.fit_transform([features(row["feature_snapshot"]) for row in rows])
        # Native Booster prediction preserves the fit-time column order.
        self.model = LGBMRegressor(**MODEL_CONFIG).fit(matrix, [row[TARGET] for row in rows]).booster_
        training = [(row["feature_hash"], row[TARGET], row[KNOWN]) for row in rows]
        self.version = digest(
            {
                "method": MODEL_METHOD,
                "model": self.model.model_to_string(),
                "columns": self.encoder.feature_names_,
                "training": training,
            }
        )

    def predict(self, rows):
        matrix = self.encoder.transform([features(row["feature_snapshot"]) for row in rows])
        return self.model.predict(matrix, num_threads=1)


def empirical_distribution(calibration, row, method):
    local = calibration.get((method, group_key(row)), ())
    similar = calibration.get((method, row["units"]), ())
    return sorted(local[-120:] if len(local) >= 25 else similar[-300:])


def interval(point, residuals, coverage):
    n = len(residuals)
    rank = math.ceil((n + 1) * coverage)
    if rank > n:
        return None, None
    half_width = sorted(map(abs, residuals))[rank - 1]
    return point - half_width, point + half_width


def forecast(rows, from_date, through=None):
    """Each release sees baselines fitted that day and LightGBM fitted at the start of its month."""
    rows = ordered(rows)
    pending = defaultdict(list)
    calibration = defaultdict(list)
    by_country = {}
    country_training = defaultdict(list)
    pooled = None
    fit_month = None
    days = groupby(
        (row for row in rows if through is None or row["first_release_date"] <= through),
        key=lambda row: row["first_release_date"],
    )
    for origin, current in days:
        if origin < from_date:
            continue
        current = list(current)
        for matured in sorted(day for day in pending if day < origin):
            for item in pending.pop(matured):
                past_row, method, error = item
                calibration[method, group_key(past_row)].append(error)
                calibration[method, past_row["units"]].append(error)
        training = [row for row in rows if eligible(row, origin)]
        month = origin.replace(day=1)
        if month != fit_month:
            fit_month = month
            fit = [row for row in training if eligible(row, month)]
            pooled = LightGBM(fit) if len(fit) >= 60 else None
            country_training = defaultdict(list)
            for row in fit:
                country_training[row["country"]].append(row)
        grouped = defaultdict(list)
        for row in training:
            grouped[group_key(row)].append(row)
        pooled_points = pooled.predict(current) if pooled else None
        daily = []
        for index, row in enumerate(current):
            points = {
                method: (value, MODEL_METHOD)
                for method, value in baselines(row, grouped[group_key(row)]).items()
            }
            if pooled is not None:
                points["pooled"] = float(pooled_points[index]), pooled.version
            country = row["country"]
            country_rows = country_training[country]
            if len(country_rows) >= 60:
                size, national = by_country.get(country, (0, None))
                if size != len(country_rows):
                    national = LightGBM(country_rows)
                    by_country[country] = len(country_rows), national
                points["per_country"] = float(national.predict([row])[0]), national.version
            for method, (point, version) in points.items():
                residuals = empirical_distribution(calibration, row, method)
                lower80, upper80 = interval(point, residuals, 0.8)
                lower95, upper95 = interval(point, residuals, 0.95)
                daily.append(
                    {
                        "row": row,
                        "method": method,
                        "model_version": version,
                        "point": point,
                        "direction": direction(point),
                        "lower80": lower80,
                        "upper80": upper80,
                        "lower95": lower95,
                        "upper95": upper95,
                        "residuals": residuals,
                    }
                )
                if row[TARGET] is not None and not row["benchmark_12"]:
                    pending[row[KNOWN]].append((row, method, row[TARGET] - point))
        yield from daily


def crps(point, errors, actual):
    if not errors:
        return None
    ensemble = np.asarray(errors) + point
    count = len(ensemble)
    pair_term = np.dot(2 * np.arange(count) - count + 1, ensemble) / count**2
    return float(np.mean(abs(ensemble - actual)) - pair_term)


def diebold_mariano(actual, predicted, lag):
    """Two-sided DM-style HAC test on paired absolute loss versus zero."""
    loss_diff = abs(actual - predicted) - abs(actual)
    n = len(loss_diff)
    if n < max(20, 2 * (lag + 1)):
        return None
    centered = loss_diff - np.mean(loss_diff)
    variance = np.dot(centered, centered) / n
    for k in range(1, lag + 1):
        variance += 2 * (1 - k / (lag + 1)) * np.dot(centered[k:], centered[:-k]) / n
    if variance <= 1e-15:
        return None
    statistic = float(np.mean(loss_diff) / math.sqrt(variance / n))
    return float(2 * t.sf(abs(statistic), n - 1))


def metrics(predictions):
    groups = defaultdict(list)
    for item in predictions:
        row = item["row"]
        if row[TARGET] is not None and not row["benchmark_12"]:
            groups[*group_key(row), row["source"], row["date_precision"], item["method"]].append(item)
    for (country, indicator, source, precision, method), group in sorted(groups.items()):
        truth = np.array([item["row"][TARGET] for item in group])
        predictions = np.array([item["point"] for item in group])
        signs = np.array([direction(value) for value in truth])
        correct = signs == np.array([item["direction"] for item in group])
        stats = {
            "country": country,
            "indicator": indicator,
            "source": source,
            "date_precision": precision,
            "method": method,
            "n": len(group),
            "mean_revision": float(np.mean(truth)),
            "mae": float(np.mean(abs(truth - predictions))),
            "rmse": float(np.sqrt(np.mean((truth - predictions) ** 2))),
            "zero_mae_paired": float(np.mean(abs(truth))),
            "zero_rmse_paired": float(np.sqrt(np.mean(truth**2))),
            "direction_accuracy": float(np.mean(correct)),
            "balanced_accuracy": float(np.mean([np.mean(correct[signs == sign]) for sign in set(signs)])),
            "dm_p": diebold_mariano(
                truth, predictions, 3 if group[0]["row"]["units"].startswith("qoq") else 11
            ),
        }
        for level in (80, 95):
            covered = [
                item[f"lower{level}"] <= item["row"][TARGET] <= item[f"upper{level}"]
                for item in group
                if item[f"lower{level}"] is not None
            ]
            stats[f"coverage_{level}"] = float(np.mean(covered)) if covered else None
            stats[f"interval_n_{level}"] = len(covered)
        scores = [crps(item["point"], item["residuals"], item["row"][TARGET]) for item in group]
        available = [score for score in scores if score is not None]
        stats["crps"] = float(np.mean(available)) if available else None
        stats["crps_n"] = len(available)
        yield stats
