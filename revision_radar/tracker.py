"""Append-only forecast and outcome ledgers."""

import json
from datetime import UTC, datetime

import pyarrow as pa
import pyarrow.parquet as pq
from filelock import FileLock

from revision_radar.forecast import KNOWN, TARGET, direction, forecast
from revision_radar.store import digest, shift_months, write_table

PREDICTIONS = pa.schema(
    [
        ("id", pa.string()),
        ("country", pa.string()),
        ("indicator", pa.string()),
        ("source", pa.string()),
        ("native_id", pa.string()),
        ("reference_period", pa.date32()),
        ("release_date", pa.date32()),
        ("recorded_at", pa.timestamp("us", tz="UTC")),
        ("first_value", pa.float64()),
        ("feature_snapshot", pa.string()),
        ("feature_hash", pa.string()),
        ("method", pa.string()),
        ("model_version", pa.string()),
        ("point", pa.float64()),
        ("direction", pa.string()),
        ("lower80", pa.float64()),
        ("upper80", pa.float64()),
        ("lower95", pa.float64()),
        ("upper95", pa.float64()),
        ("previous_hash", pa.string()),
        ("prediction_hash", pa.string()),
    ]
)
SCORES = pa.schema(
    [
        ("id", pa.string()),
        ("scored_at", pa.timestamp("us", tz="UTC")),
        ("prediction_hash", pa.string()),
        ("known_at", pa.date32()),
        ("benchmark", pa.bool_()),
        ("status", pa.string()),
        ("actual_revision", pa.float64()),
        ("actual_value", pa.float64()),
        ("model_absolute_error", pa.float64()),
        ("zero_absolute_error", pa.float64()),
        ("covered80", pa.bool_()),
        ("covered95", pa.bool_()),
        ("direction_correct", pa.bool_()),
    ]
)


def release_id(row):
    return digest([row[key] for key in ("country", "indicator", "source", "native_id", "reference_period")])


def read(path):
    return pq.read_table(path).to_pylist() if path.exists() else []


def verify_ledger(predictions):
    previous = None
    ids = set()
    for row in predictions:
        if row["id"] in ids or previous != row["previous_hash"]:
            raise ValueError(f"Invalid ledger sequence at {row['id']}")
        if digest(json.loads(row["feature_snapshot"])) != row["feature_hash"]:
            raise ValueError(f"Invalid feature hash for {row['id']}")
        payload = {key: value for key, value in row.items() if key != "prediction_hash"}
        if digest(payload) != row["prediction_hash"]:
            raise ValueError(f"Invalid prediction hash for {row['id']}")
        ids.add(row["id"])
        previous = row["prediction_hash"]


def verify_scores(predictions, scores):
    hashes = {row["id"]: row["prediction_hash"] for row in predictions}
    seen = set()
    for row in scores:
        identity = row["id"]
        if identity in seen or hashes.get(identity) != row["prediction_hash"]:
            raise ValueError(f"Score does not match a unique registered prediction for {identity}")
        seen.add(identity)


def update(directory, rows, now=None):
    now = now or datetime.now(UTC)
    today = now.date()
    directory.mkdir(parents=True, exist_ok=True)
    predictions_path = directory / "predictions.parquet"
    scores_path = directory / "scores.parquet"
    with FileLock(directory / "ledger.lock"):
        predictions = read(predictions_path)
        verify_ledger(predictions)
        scores = read(scores_path)
        verify_scores(predictions, scores)
        existing = {item["id"] for item in predictions}
        live = {
            release_id(row)
            for row in rows
            if row["first_release_verified"] and row["first_release_date"] == today
        } - existing
        new = []
        if live:
            start = shift_months(today, -120)
            for item in forecast(rows, start, today):
                row = item["row"]
                identity = release_id(row)
                if identity not in live or item["method"] != "pooled":
                    continue
                data = {
                    "id": identity,
                    "release_date": today,
                    "recorded_at": now,
                    **{
                        key: row[key]
                        for key in (
                            "country",
                            "indicator",
                            "source",
                            "native_id",
                            "reference_period",
                            "first_value",
                            "feature_snapshot",
                            "feature_hash",
                        )
                    },
                    **{
                        key: item[key]
                        for key in (
                            "method",
                            "model_version",
                            "point",
                            "direction",
                            "lower80",
                            "upper80",
                            "lower95",
                            "upper95",
                        )
                    },
                }
                data["previous_hash"] = (
                    (predictions + new)[-1]["prediction_hash"] if predictions or new else None
                )
                data["prediction_hash"] = digest(data)
                new.append(data)
        if new or not predictions_path.exists():
            predictions.extend(new)
            write_table(predictions_path, pa.Table.from_pylist(predictions, schema=PREDICTIONS))

        known_ids = {item["id"] for item in scores}
        benchmark = {release_id(row): row for row in rows}
        graded = []
        for item in predictions:
            identity = item["id"]
            row = benchmark.get(identity)
            if identity in known_ids or row is None or row[TARGET] is None or row[KNOWN] > today:
                continue
            if row["first_release_date"] != item["release_date"]:
                continue
            original = item["first_value"]
            actual = round(row["value_at_12"] - original, 10)
            flagged = row["benchmark_12"]
            graded.append(
                {
                    "id": identity,
                    "scored_at": now,
                    "prediction_hash": item["prediction_hash"],
                    "known_at": row[KNOWN],
                    "benchmark": flagged,
                    "status": "benchmark_revision" if flagged else "scored",
                    "actual_revision": actual,
                    "actual_value": row["value_at_12"],
                    "model_absolute_error": abs(actual - item["point"]),
                    "zero_absolute_error": abs(actual),
                    "covered80": item["lower80"] <= actual <= item["upper80"]
                    if item["lower80"] is not None
                    else None,
                    "covered95": item["lower95"] <= actual <= item["upper95"]
                    if item["lower95"] is not None
                    else None,
                    "direction_correct": item["direction"] == direction(actual),
                }
            )
        if graded or not scores_path.exists():
            write_table(scores_path, pa.Table.from_pylist([*scores, *graded], schema=SCORES))
    return len(new), len(graded)


def leaderboard(directory):
    predictions = read(directory / "predictions.parquet")
    verify_ledger(predictions)
    scores = read(directory / "scores.parquet")
    verify_scores(predictions, scores)
    ordinary = [item for item in scores if item["status"] == "scored"]
    flagged = len(scores) - len(ordinary)
    text = f"{len(predictions)} forecasts recorded, {len(ordinary)} scored, {flagged} flagged."
    if ordinary:
        model = sum(item["model_absolute_error"] for item in ordinary) / len(ordinary)
        zero = sum(item["zero_absolute_error"] for item in ordinary) / len(ordinary)
        text += f" Live MAE is {model:.3f} pp for the model and {zero:.3f} pp for zero revision."
    return text
