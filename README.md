# Revision Radar

The pooled model improved on zero revision for 14 of 28 groups with at least 20 scored forecasts. US real exports showed the largest MAE improvement. Zero revision had lower error for UK, US, and euro-area GDP. [Backtest findings](analysis/findings.md) · [Results table](analysis/results.csv) · [Notebook](analysis/backtest.ipynb) · [Spec](SPEC.md)

[Download the public GDP benchmark and datasheet](https://huggingface.co/datasets/Sagnik606/statistics-revision-forecasting). It contains 908 observations from the UK Office for National Statistics and the Dallas Fed's historical OECD archive, including 33 UK first estimates with exact dates and links to their bulletins. The extended local benchmark also uses the Philadelphia Fed and ECB. Historical measurements from monthly and quarterly archives describe each archive's first observed value.

## Run the backend

```sh
python -m pip install -e ".[dev]"
python -m revision_radar.cli collect ons ecb philly oecd --ons-history
python -m revision_radar.cli collect dallas --series AUS AUT BEL CAN CHE DEU DNK ESP FIN FRA ITA JPN MEX NLD NOR NZL PRT SWE TUR
python -m revision_radar.cli build --as-of 2026-12-29
python -m revision_radar.cli backtest --start 1980-01-01
python -m revision_radar.cli profile
python -m pytest
```

The archive stores publisher bytes by SHA-256 and captures revisions in Parquet. Quarterly metrics use annualized quarter-on-quarter growth. Monthly metrics use year-on-year growth. Same-day releases from other series are embargoed because most archives lack reliable intraday timestamps. A revision enters the training set only after its 12-month target date. The backtest excludes the methodology events in [benchmark_events.csv](benchmark_events.csv).

The [revision profile](analysis/revision-profile.csv) measures how often growth changes sign and tests for a systematic average revision at each of the five maturity horizons.

## Sources

- **UK ONS.** ABMI quarterly growth triangles supply month-dated history. The first-quarterly-estimate bulletin supplies an exact local publication date and rate for live forecasting. The historical backfill matches the official release index to the first populated month in the triangle. Saved index pages can be applied to a previously collected triangle via `collect ons --ons-release-index PAGE1 PAGE2 ...`. Targets from the triangle use end-of-month conventions. [ONS dataset](https://www.ons.gov.uk/economy/grossdomesticproductgdp/datasets/revisionstrianglesforukgdpabmi), [first-estimate release archive](https://www.ons.gov.uk/economy/grossdomesticproductgdp/bulletins/gdpfirstquarterlyestimateuk/previousreleases).
- **Dallas Fed.** The archived printed OECD MEI issues supply historical snapshots. Old releases can lag the original publisher by several months. Some country workbooks have missing GDP coverage or layouts outside the supported GDP matrix. [Dallas Fed archive](https://www.dallasfed.org/research/international/oecd).
- **Philadelphia Fed and ECB.** The historical run uses 18 monthly-vintage Philadelphia Fed series, with monthly and quarterly reference periods, and day-dated ECB real GDP archive updates. The ECB vintage date records when the ECB archive changed. [Philadelphia Fed real-time dataset](https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/real-time-data-set-full-time-series-history), [ECB RTD dataflow](https://data-api.ecb.europa.eu/service/dataflow/ECB/RTD/latest).
- **ALFRED.** For the 20 configured US series, set `FRED_API_KEY` and run `python -m revision_radar.cli collect alfred`. The observations endpoint requires a key. See the ALFRED notes on when an archive date can differ from the agency release date. [FRED observations](https://fred.stlouisfed.org/docs/api/fred/series_observations.html), [ALFRED methodology](https://alfred.stlouisfed.org/help).
- **OECD.** The current SDMX registry supplies leading indicators and business tendency surveys. These are captured prospectively and used after their capture day. India is present in the leading indicator feed. A current Original Release Data and Revisions Database vintage flow could not be verified. A pre-filtered CSV archive can be ingested via `import-oecd` with `REF_AREA`, `FREQ`, `TIME_PERIOD`, `VINTAGE_PERIOD` and `OBS_VALUE` columns. Use levels or supply growth rates already in the benchmark's units. MoSPI PDF reconstruction remains a separate stretch milestone. [OECD Data Explorer](https://www.oecd.org/en/data/insights/data-explainers/2024/09/OECD-DE-FAQ.html), [MoSPI National Accounts metadata](https://mospi.gov.in/uploads/documents/productChartTable/1790598768693-Metadata%20%28National%20Accounts%29.pdf).

## Live tracker

<!-- live:start -->
0 forecasts recorded, 0 scored, 0 flagged.
<!-- live:end -->

The [daily workflow](.github/workflows/tracker.yml) runs at 20:37 UTC. It polls enabled publishers, issues forecasts for verified new releases and scores matured forecasts. Each run summary lists source status and ledger counts. A failed release source is visible in Actions while collection and forecasts from a successful source can still continue. Git publication supplies the independent timestamp, and chained SHA-256 records let readers verify the committed entries. ALFRED polling requires a repository secret named `FRED_API_KEY`. The ONS collector uses its public bulletin. Run `python -m revision_radar.cli verify-ledger` to check the local files.

## Prior work

Clements and Galvão forecast early revisions to US GDP. The OECD studies revisions across countries. Revision Radar extends those lines of research with a pooled-versus-national comparison and an auditable live ledger. [Clements and Galvão](https://www.tandfonline.com/doi/abs/10.1080/07350015.2015.1076726), [OECD cross-country GDP revisions](https://one.oecd.org/document/SDD/CSSP/WPNA%282018%292/En/pdf).
