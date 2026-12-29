import json
from datetime import UTC, date, datetime

import pytest

from revision_radar import tracker
from revision_radar.benchmark import build
from revision_radar.forecast import KNOWN, TARGET, crps, eligible, interval
from revision_radar.sources import (
    ONS_FIRST,
    ONS_QUARTERLY,
    alfred_rows,
    ons_archive_releases,
    ons_first_release,
    reconcile_ons_archive,
)
from revision_radar.store import Series, Store, Vintage, canonical, digest


def day(text):
    return date.fromisoformat(text)


def test_growth_uses_same_vintage_and_features_exclude_other_same_day_data(tmp_path):
    store = Store(tmp_path)
    collected = datetime(2025, 6, 6, tzinfo=UTC)
    q4, q1 = day("2023-10-01"), day("2024-01-01")
    first, revision, beyond = day("2024-04-25"), day("2025-04-10"), day("2025-05-01")
    store.save(
        Series("alfred", "GDP", "USA", "real_gdp", 3, "annualized", "day", True, True),
        collected,
        "test",
        [],
        [
            Vintage(q4, day("2024-01-25"), 100),
            Vintage(q4, first, 110),
            Vintage(q1, first, 121),
            Vintage(q4, revision, 121),
            Vintage(q1, revision, 133.1),
            Vintage(q1, beyond, 900),
        ],
    )
    store.save(
        Series("alfred", "IP", "USA", "industrial_production", 1, "published_growth", "day", True),
        collected,
        "test",
        [],
        [
            Vintage(day("2024-02-01"), day("2024-03-20"), 2),
            Vintage(day("2024-03-01"), first, 5),
        ],
    )
    events = tmp_path / "benchmark_events.csv"
    events.write_text("source,native_id,date\nalfred,GDP,2024-09-01\n", encoding="utf-8")
    row = next(
        row
        for row in build(store, day("2025-06-06"), events)
        if row["reference_period"] == q1 and row["indicator"] == "real_gdp"
    )
    snapshot = json.loads(row["feature_snapshot"])
    assert row["first_value"] == pytest.approx((1.1**4 - 1) * 100)
    assert row[TARGET] == 0
    assert row[KNOWN] == day("2025-04-25")
    assert row["benchmark_12"] is True
    assert row["target_rev_24"] is None
    assert snapshot["predictors"]["industrial_production"]["value"] == 2
    assert digest(snapshot) == row["feature_hash"]


def test_real_time_period_gap_becomes_unavailable():
    vintages = alfred_rows(
        [
            {
                "date": "2024-01-01",
                "realtime_start": "2024-02-01",
                "realtime_end": "2024-02-28",
                "value": "7",
            },
            {
                "date": "2024-01-01",
                "realtime_start": "2024-03-02",
                "realtime_end": "9999-12-31",
                "value": "9",
            },
        ]
    )
    assert Vintage(day("2024-01-01"), day("2024-02-29"), None) in vintages


def test_ons_figures_are_tied_to_the_bulletin_release_day():
    class Bulletin:
        def get(self, url):
            if url == ONS_FIRST:
                return (
                    b'"datePublished": "2026-08-12T23:00:00.000Z" '
                    b'href="/generator?uri=/bulletins/gdpfirstquarterlyestimateuk/apriltojune2026/a1&format=csv"'
                )
            return (
                b'"Notes","quarter-on-previous-quarter growth"\n'
                b'"","Quarter on quarter (left hand side)","Quarter on previous year\'s quarter"\n'
                b'"2026 Q1 ","0.5","1.2"\n"2026 Q2 ","0.7","1.9"\n'
            )

    release = ons_first_release(Bulletin())
    assert release.period == day("2026-04-01")
    assert release.available == day("2026-08-13")
    assert release.value == pytest.approx(100 * (1.007**4 - 1))
    assert release.verified_release


def test_ons_archive_links_follow_pagination_and_deduplicate():
    prefix = "/economy/grossdomesticproductgdp/bulletins/gdpfirstquarterlyestimateuk"

    class Archive:
        def get(self, url, params=None):
            assert url == f"{ONS_QUARTERLY}/previousreleases"
            if params:
                assert params == {"page": 2}
                return (
                    f'<a href="{prefix}/januarytomarch2026" '
                    'data-gtm-search-result-release-date="20260514">Older</a>'
                ).encode()
            link = (
                f'<a href="{prefix}/apriltojune2026" '
                'data-gtm-search-result-release-date="20260813">Newest</a>'
            )
            return f"Page 1 of 2 {link}{link}".encode()

    releases = ons_archive_releases(Archive())
    assert releases == [
        (f"{ONS_QUARTERLY}/apriltojune2026", day("2026-08-13")),
        (f"{ONS_QUARTERLY}/januarytomarch2026", day("2026-05-14")),
    ]
    triangle = [
        Vintage(day("2026-01-01"), day("2026-05-31"), 0.5),
        Vintage(day("2026-04-01"), day("2026-08-31"), 0.8),
    ]
    (first,) = reconcile_ons_archive(triangle, releases, day("2026-08-13"))
    assert first == Vintage(day("2026-01-01"), day("2026-05-14"), 0.5, True, releases[1][0])
    assert not list(reconcile_ons_archive(triangle, [(releases[1][0], day("2026-06-01"))], day("2026-08-13")))


def test_training_embargo_and_distribution_scores():
    row = {
        "first_release_date": day("2023-01-01"),
        KNOWN: day("2024-01-01"),
        TARGET: 0.5,
        "benchmark_12": False,
    }
    assert not eligible(row, day("2024-01-01"))
    assert eligible(row, day("2024-01-02"))
    assert not eligible({**row, "benchmark_12": True}, day("2024-01-02"))
    assert interval(0, [1] * 18, 0.95) == (None, None)
    assert interval(0, [1] * 19, 0.95) == (-1, 1)
    assert crps(0, [-1, 1], 0) == pytest.approx(0.5)


def test_live_prediction_and_score_are_idempotent(monkeypatch, tmp_path):
    first = day("2024-04-25")
    snapshot = {"features": {"first_value": 1.0}}
    row = {
        "country": "USA",
        "indicator": "real_gdp",
        "source": "alfred",
        "native_id": "GDPC1",
        "reference_period": day("2024-01-01"),
        "first_release_date": first,
        "first_release_verified": True,
        "first_value": 1.0,
        "feature_snapshot": canonical(snapshot),
        "feature_hash": digest(snapshot),
        TARGET: None,
        KNOWN: None,
        "benchmark_12": False,
    }

    def fake_forecast(rows, start, through):
        yield {
            "row": rows[0],
            "method": "pooled",
            "model_version": "demo",
            "point": 0.3,
            "direction": "up",
            "lower80": 0.1,
            "upper80": 0.4,
            "lower95": 0.0,
            "upper95": 1.0,
        }

    monkeypatch.setattr(tracker, "forecast", fake_forecast)
    today = datetime(2024, 4, 25, 17, tzinfo=UTC)
    assert tracker.update(tmp_path, [row], today) == (1, 0)
    assert tracker.update(tmp_path, [row], today) == (0, 0)
    predictions = tracker.read(tmp_path / "predictions.parquet")
    tracker.verify_ledger(predictions)
    with pytest.raises(ValueError, match="Invalid prediction hash"):
        tracker.verify_ledger([{**predictions[0], "point": 0.35}])
    mature = {**row, "first_value": 1.2, "value_at_12": 1.5, TARGET: 0.3, KNOWN: day("2025-04-25")}
    assert tracker.update(tmp_path, [mature], datetime(2025, 4, 24, tzinfo=UTC)) == (0, 0)
    assert tracker.update(tmp_path, [mature], datetime(2025, 4, 25, tzinfo=UTC)) == (0, 1)
    assert tracker.update(tmp_path, [mature], datetime(2025, 4, 26, tzinfo=UTC)) == (0, 0)
    assert tracker.read(tmp_path / "scores.parquet")[0]["actual_revision"] == 0.5
    assert tracker.read(tmp_path / "predictions.parquet") == predictions
