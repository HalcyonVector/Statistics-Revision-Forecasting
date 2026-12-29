---
license: other
language:
  - en
pretty_name: Revision Radar Economic Vintage Benchmark
configs:
  - config_name: default
    data_files:
      - split: train
        path: benchmark.parquet
---

# Revision Radar Economic Vintage Benchmark

The dataset measures how estimates of real GDP growth changed after their earliest available publication in two historical archives. One row identifies a country, indicator and reference period. The split name `train` is the Hub viewer default. For modelling, partition by `first_release_date` and admit a label only after its `target_known_at_*` date.

## Provenance and reuse

- UK GDP from the ONS ABMI quarterly chained-volume revision triangles. Contains public sector information licensed under the Open Government Licence v3.0. The benchmark annualizes the published quarter-on-quarter rate. [ONS ABMI](https://www.ons.gov.uk/economy/grossdomesticproductgdp/datasets/revisionstrianglesforukgdpabmi), [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).
- Historical GDP observations from the Federal Reserve Bank of Dallas Real-Time Historical Dataset for the OECD. The underlying figures are transcribed from public-domain OECD MEI issues. Use the country workbook link in `origin` to locate the source. [Dallas Fed archive and attribution](https://www.dallasfed.org/research/international/oecd).

## Fields and construction

- `reference_period` is the first day of the observation quarter. `first_release_date` is the earliest eligible archive appearance. Historical snapshots normally use month-end dates. ONS first-estimate bulletins and the official release index supply exact local publication dates. Archived index dates are used when their month matches the first vintage in the triangle. `first_release_url` links to the bulletin when available. `date_precision` describes the vintage archive, and `first_release_verified` flags rows with exact first-release timing. [ONS release archive](https://www.ons.gov.uk/economy/grossdomesticproductgdp/bulletins/gdpfirstquarterlyestimateuk/previousreleases).
- `first_value` and `value_at_1`, `value_at_3`, `value_at_12`, `value_at_24` and `value_at_36` are growth rates in percent. Their differences `target_rev_*` are percentage points. Horizon clocks start at first appearance. A missing target leaves its `target_known_at_*` null.
- Dallas Fed releases are quarterly and often lag domestic publication by several months. An absent older Dallas cell carries forward the last reported level, consistent with how the publication archive truncates older observations. The benchmark computes the current period and base period from the same as-of information set.
- `feature_snapshot` is JSON with the input values, availability dates and covariates available at prediction time. `feature_hash` fingerprints that JSON. `raw_sha256` identifies the publisher files retained by the collector. `source`, `native_id`, `units` and `origin` identify the publisher input and transform.
- `benchmark_*` flags windows that cross methodology events recorded by the project. This registry is incomplete. Primary evaluation excludes the flagged windows.

## Intended use

Use for historical statistical revision analysis and shared-sample forecasting comparisons. Source coverage, vintage precision, seasonal conventions and frequency differ. A figure at 12 months is an evaluation target tied to a fixed horizon. Some countries lack enough scored releases for reliable inference. The archive data and derived features need source attribution. Report source and precision with country-level results.
