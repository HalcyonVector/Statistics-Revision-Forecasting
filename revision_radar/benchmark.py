"""Build release-day features and fixed-horizon labels from distinct vintage clocks."""

import csv
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta

import pyarrow as pa

from revision_radar.store import canonical, digest, month_end, shift_months, write_table

HORIZONS = (1, 3, 12, 24, 36)
# Prefer day-level coverage for the same target. Other histories remain in the capture store.
SOURCE_ORDER = {"alfred": 0, "ons": 1, "ecb": 2, "philly": 3, "oecd_archive": 4, "dallas": 5}
FEATURE_SERIES = (
    "real_gdp",
    "payrolls",
    "industrial_production",
    "retail_sales",
    "cpi",
    "cli",
    "business_orders",
)


class History:
    def __init__(self, series, meta, rows):
        self.series = series
        self.coverage = max(row.available for row in rows)
        self.raw = meta["raw"]
        self.origin = meta["origin"]
        self.by_period = defaultdict(list)
        for row in rows:
            self.by_period[row.period].append(row)
        self.periods = sorted(self.by_period)
        self.dates = {period: [row.available for row in rows] for period, rows in self.by_period.items()}

    def observation(self, period, cutoff):
        index = bisect_right(self.dates.get(period, ()), cutoff) - 1
        return self.by_period[period][index] if index >= 0 else None

    def growth(self, period, cutoff):
        current = self.observation(period, cutoff)
        if current is None or current.value is None:
            return None
        evidence = {
            "current": {"period": current.period, "available": current.available, "value": current.value}
        }
        if self.series.transform == "published_growth":
            return current.value, evidence
        lag = self.series.step if self.series.transform == "annualized" else 12
        previous = self.observation(shift_months(period, -lag), cutoff)
        if previous is None or previous.value is None or min(current.value, previous.value) <= 0:
            return None
        power = 12 / lag
        change = 100 * ((current.value / previous.value) ** power - 1)
        evidence["base"] = {
            "period": previous.period,
            "available": previous.available,
            "value": previous.value,
        }
        return change, evidence

    def first(self, reference):
        period_end = month_end(shift_months(reference, self.series.step - 1))
        for row in self.by_period[reference]:
            if row.value is None:
                continue
            # Archive initialisations publish a back history on one date. Exclude those backfills.
            max_lag = 183 if self.series.precision == "quarter" else 120
            if not 0 < (row.available - period_end).days <= max_lag:
                return None
            value = self.growth(reference, row.available)
            return (row.available, period_end, value) if value is not None else None
        return None


def benchmark_events(path):
    events = defaultdict(list)
    if path is not None:
        with path.open(encoding="utf-8", newline="") as file:
            for row in csv.DictReader(file):
                events[row["source"], row["native_id"]].append(date.fromisoformat(row["date"]))
    return events


def build(store, asof: date, events_file=None):
    histories = [History(series, meta, rows) for series, meta, rows in store.captures()]
    histories.sort(key=lambda item: SOURCE_ORDER.get(item.series.source, 99))
    events = benchmark_events(events_file)
    first_prints = defaultdict(dict)
    for history in histories:
        series = history.series
        key = (series.country, series.indicator)
        for reference in history.periods:
            first = history.first(reference)
            if first and first[0] <= asof:
                first_prints[key].setdefault(reference, (history, first))
    latest = {}
    for key, releases in first_prints.items():
        latest[key] = sorted(
            (first[0], reference, first[2][0], history) for reference, (history, first) in releases.items()
        )
    for _, releases in sorted(first_prints.items()):
        for reference, (history, first) in sorted(releases.items()):
            if history.series.predictor_only:
                continue
            yield build_row(history, reference, first, latest, events, asof)


def build_row(history, reference, first, latest, events, asof):
    release, period_end, (first_value, input_rows) = first
    series = history.series
    features = {
        "first_value": first_value,
        "release_lag_days": (release - period_end).days,
        "period_month": reference.month,
        "seasonally_adjusted": int(series.seasonal),
        "country": series.country,
        "indicator": series.indicator,
        "precision": series.precision,
        "source": series.source,
    }
    snapshot = {"release": release, "series": series.native_id, "inputs": input_rows, "predictors": {}}
    for indicator in FEATURE_SERIES:
        candidates = latest.get((series.country, indicator), ())
        before = bisect_right(candidates, release - timedelta(days=1), key=lambda item: item[0])
        if not before:
            continue
        vintage, period, value, publisher = candidates[before - 1]
        if (release - vintage).days <= 180:
            features[f"lag_{indicator}"] = value
            snapshot["predictors"][indicator] = {
                "period": period,
                "available": vintage,
                "value": value,
                "source": publisher.series.source,
                "native_id": publisher.series.native_id,
            }
    snapshot["features"] = features
    first_observation = history.observation(reference, release)
    result = {
        "country": series.country,
        "indicator": series.indicator,
        "reference_period": reference,
        "first_value": first_value,
        "first_release_date": release,
        "source": series.source,
        "native_id": series.native_id,
        "date_precision": series.precision,
        "first_release_verified": series.verified_first_release or first_observation.verified_release,
        "first_release_url": first_observation.publication_url,
        "units": "qoq_annualized_pp" if series.step == 3 else "yoy_pp",
        "origin": history.origin,
        "feature_snapshot": canonical(snapshot),
        "feature_hash": digest(snapshot),
        "raw_sha256": history.raw,
    }
    source_events = events[series.source, series.native_id]
    for horizon in HORIZONS:
        due = shift_months(release, horizon)
        if series.precision != "day":
            due = month_end(due)
        endpoint = history.growth(reference, due) if due <= min(asof, history.coverage) else None
        value = endpoint[0] if endpoint is not None else None
        result[f"value_at_{horizon}"] = value
        result[f"target_rev_{horizon}"] = round(value - first_value, 10) if value is not None else None
        result[f"target_known_at_{horizon}"] = due if value is not None else None
        result[f"benchmark_{horizon}"] = any(release < event <= due for event in source_events)
    return result


BENCHMARK_SCHEMA = pa.schema(
    [
        ("country", pa.string()),
        ("indicator", pa.string()),
        ("reference_period", pa.date32()),
        ("first_value", pa.float64()),
        ("first_release_date", pa.date32()),
        ("source", pa.string()),
        ("native_id", pa.string()),
        ("date_precision", pa.string()),
        ("first_release_verified", pa.bool_()),
        ("first_release_url", pa.string()),
        ("units", pa.string()),
        ("origin", pa.string()),
        ("feature_snapshot", pa.string()),
        ("feature_hash", pa.string()),
        ("raw_sha256", pa.list_(pa.string())),
        *(
            field
            for h in HORIZONS
            for field in (
                (f"value_at_{h}", pa.float64()),
                (f"target_rev_{h}", pa.float64()),
                (f"target_known_at_{h}", pa.date32()),
                (f"benchmark_{h}", pa.bool_()),
            )
        ),
    ]
)


def save_benchmark(path, store, asof, events_file):
    rows = list(build(store, asof, events_file))
    if not rows:
        raise ValueError("No benchmark releases in the vintage store")
    write_table(path, pa.Table.from_pylist(rows, schema=BENCHMARK_SCHEMA))
    return len(rows)
