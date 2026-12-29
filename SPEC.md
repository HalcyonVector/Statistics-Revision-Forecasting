# Statistics Revision Forecasting

*(working name in chat: Revision Radar)*

Official economic numbers (GDP, jobs, industrial production, retail sales, inflation) are first published as estimates and revised for months or years afterwards. Sometimes the revision flips the story: "growth" becomes "contraction". This project builds a cross-country benchmark of first releases vs mature values, trains models that predict the revision **on the day the first number comes out**, and runs a live tracker that publishes a prediction for every new release and scores itself later.

Depends on: `00_Open_Gov_Data_Layer.md` (collectors, history tracking, Parquet store).

## Why it's worth building

- **Surprising finding:** which countries and which statistics are systematically biased on first release (always revised up? always down?), and whether that is predictable.
- **Live tool:** every new release gets a predicted revision with an interval, posted before the truth is known.
- **Hard ML:** small, noisy, non-stationary targets; strict real-time (no look-ahead) feature construction; pooling across countries vs per-country models; calibrated intervals.
- **Prior work exists** (e.g. Clements and Galvão on predicting early US GDP revisions; OECD cross-country revision studies), but it is mostly single-country econometrics. A multi-country, multi-indicator, ML-vs-econometrics benchmark with a live, pre-registered prediction log is the new part. Say this honestly in the README and cite the prior work.

## Data sources

All free. Verify each endpoint while building the plugin; note the result in the plugin docstring.

| Source | What it gives | Access |
|---|---|---|
| **ALFRED (St. Louis Fed)** | Every past vintage of US series (GDP, payrolls, CPI, INDPRO, retail sales, etc.) | FRED API with `realtime_start` / `realtime_end`, and `fred/series/vintagedates`. Free API key. |
| **OECD MEI Original Release Data and Revisions Database** | Vintages of key monthly/quarterly indicators for OECD members and some non-members | OECD Data Explorer SDMX API. Check which countries/indicators are covered (check for India). |
| **Dallas Fed Real-Time Historical Dataset for the OECD** | Older OECD vintages (pre-1999) that splice onto the OECD database | Download files |
| **ECB / Euro Area real-time data** | Euro area vintages | Check ECB Data Portal for a real-time database before relying on it |
| **UK ONS revisions triangles** | Revision triangles for GDP and components | ONS downloads |
| **India (stretch, high interest)** | MoSPI first/second/third revised estimates of GDP; IIP revisions | No vintage API. Archive MoSPI press release PDFs and parse them (the data layer's PDF parsing). Treat as a separate milestone. |

Also collect **real-time predictors**, stored as-of release time:
- Other indicators' first releases available on that date (e.g. payroll first print when predicting GDP revision).
- OECD Composite Leading Indicators and Business Tendency Surveys (free).
- Release metadata: days between reference period end and release, whether it's an advance/flash estimate, seasonal adjustment flag, benchmark revision dates.

## Core dataset (the benchmark)

One row per **(country, indicator, reference_period)**:

| column | meaning |
|---|---|
| `first_value` | value as first published |
| `first_release_date` | date of first publication |
| `value_at_h` for h in {1, 3, 12, 24, 36} months | value as it stood h months after first release |
| `target_rev_h` | `value_at_h - first_value`, in growth-rate percentage points for growth series |
| features | built **only from data that existed on `first_release_date`** |

Rules:
- Work in growth rates (q/q annualized or y/y), not levels, so units are comparable across countries.
- Flag and separately handle **benchmark revisions** (methodology changes that shift everything). Either exclude or model them as a separate target; don't let them dominate the error.
- Store the as-of snapshot used to build each feature row, with its hash, so any row can be audited.

## ML tasks

1. **Point forecast:** predict `target_rev_12` (main target) at first release.
2. **Direction:** classify sign of the revision (up / down / negligible with a threshold, e.g. |rev| < 0.1 pp).
3. **Interval:** 80% and 95% prediction intervals (quantile gradient boosting or conformal prediction on top of the point model).

### Baselines (must beat these)

- **Zero revision** (assumes first release is efficient). This is the important one.
- Historical mean revision per (country, indicator).
- AR model on that series' own past revisions.
- Mincer-Zarnowitz regression of final on first release.

### Models

- LightGBM / XGBoost global model pooled across all countries with country and indicator as features.
- Per-country models, to compare against pooling.
- Small hierarchical Bayesian model (PyMC) as an interpretable comparison, optional.

### Evaluation

- **Rolling-origin backtest** by first-release date. No random splits. Training data at each origin only includes revisions that were *already known* at that origin (a 12-month revision of last quarter is not known yet; this is the classic leakage trap here).
- Metrics: MAE and RMSE in pp, direction accuracy and balanced accuracy, interval coverage and CRPS.
- Diebold-Mariano test vs the zero-revision baseline, per country and indicator.
- Results table: where revisions are predictable, where they are not. Both are findings.
- Profile all maturity horizons for average revision and growth-to-contraction or contraction-to-growth flips. Use calendar-spaced HAC standard errors and correct the bias tests for comparisons across series within each horizon.

## Live tracker

- Daily job checks for new first releases (ALFRED `series/updates`, OECD, ONS).
- For each new release: compute features as of the release date, predict, write to `predictions.parquet` with a SHA-256 hash of inputs, model version, prediction and previous entry, and commit it. Publish the commit before the target matures so observers can independently timestamp it. The hash verifies the contents against that published commitment.
- When the h-month value arrives, score the prediction automatically.
- Public outputs: README leaderboard (model vs zero baseline, live), a small static site (GitHub Pages) with a chart per indicator: first release, predicted revision band, actual revised value.

## Deliverables

1. Data layer plugins for the sources above, with history tracking.
2. Benchmark dataset published on Hugging Face with a datasheet.
3. Backtest notebook + results table + write-up of the main findings (which countries' first prints are biased).
4. Live tracker with pre-registered prediction log.
5. README that leads with the finding, not the tech.

## Milestones

1. **Week 1:** ALFRED plugin, build US benchmark for ~20 core series, zero/mean/AR baselines.
2. **Week 2:** OECD revisions plugin, multi-country benchmark, LightGBM global model, rolling backtest.
3. **Week 3:** intervals, DM tests, findings write-up, HF dataset.
4. **Week 4:** live tracker + GitHub Pages site.
5. **Stretch:** India MoSPI vintages from archived PDFs.

## Pitfalls to watch

- Look-ahead leakage in both features and training labels (see Evaluation).
- Series ID changes and base-year changes in vintages.
- Very few observations per country for quarterly GDP; that's why the pooled model matters.
- Don't oversell: if the model only beats zero for some series, say exactly which.

## Implementation scope

- The backend, research outputs, dataset and forecast ledger are in scope. The GitHub Pages site and all frontend work are out of scope for this implementation.
- Historical archive snapshots carry their original date precision and a first-release verification flag. An archive's first observed value can support an archival revision benchmark. Only day-dated observations supported by a release source are eligible for the live ledger.
- Backfill ONS quarterly publication dates where the publisher's release index and the retrospective triangle agree on the release month. Preserve the source bulletin link. A same-day forecast uses the first estimate as published in the bulletin.
- The published dataset includes redistribution-cleared sources. See the datasheet and the README for source coverage, historical limitations and deployment status.
