# Forecasts helped some trade series and struggled to improve the first GDP estimate

The pooled LightGBM model reduced 12-month revision MAE for 15 of the 28 country–indicator–source groups with at least 20 scored forecasts. Its largest gains were for US real exports, durable consumption and real imports. Zero revision had lower MAE for UK and euro-area GDP. US real GDP was effectively tied.

| Publisher archive and series | Scored forecasts | Mean revision, pp | Pooled MAE, pp | Zero MAE, pp | DM-style p |
|---|---:|---:|---:|---:|---:|
| Philadelphia Fed, US real exports | 183 | +1.066 | 3.205 | 3.382 | 0.001 |
| Philadelphia Fed, US durable consumption | 183 | +0.080 | 2.266 | 2.412 | 0.002 |
| Philadelphia Fed, US real imports | 183 | +0.664 | 3.622 | 3.757 | 0.028 |
| Dallas Fed, Japan real GDP | 71 | +0.477 | 1.660 | 1.789 | 0.014 |
| Philadelphia Fed, US real GDP | 183 | +0.089 | 0.795 | 0.796 | 0.971 |
| ONS, UK real GDP | 127 | +0.265 | 0.835 | 0.812 | 0.388 |
| ECB, euro-area real GDP | 100 | +0.111 | 0.411 | 0.382 | 0.430 |
| Philadelphia Fed, US CPI | 326 | −0.001 | 0.044 | 0.021 | 0.011 |

The UK and Japanese GDP estimates in these samples tended to rise by the 12-month mark. The archive-based US export series had a larger average upward revision. These are descriptive means over the paired test samples. An archive's first observation can be later than the original domestic release, especially for the historical Dallas Fed issues. The table's p-values test differences in absolute forecast error and are exploratory across series.

## Forecast comparison and calibration

The benchmark contains 6,971 rows from 20 countries and the euro-area aggregate, across 18 indicators. Evaluation starts in 1980 and uses vintages available through December 29, 2026. The LightGBM models refit at month boundaries and predict using each release's available features. The four statistical baselines use only revisions that had matured before the release date. Zero and model MAE use the same observations in each comparison.

The pooled and US-only models trade gains across indicators. The pooled fit did better on the common sample for US exports and durable consumption. The US-only fit had lower MAE for US imports, payrolls and GDP. Coverage for the pooled forecast was 84.4% at the nominal 80% level and 96.2% at the nominal 95% level, weighted across the 28 groups shown by the coverage screen. These empirical coverage rates depend on vintage quality, time dependence, and the available calibration sample.

The main model forecasts the 12-month revision, with negligible defined by an absolute revision under 0.1 percentage points. The complete results include RMSE, balanced accuracy, CRPS, interval sample counts, and the paired absolute-loss test against zero. [Results table](results.csv) · [Backtest notebook](backtest.ipynb) · [Dataset card](datasheet.md)

## How often the original growth story changes

Among the 29 groups with at least 20 matured 12-month targets, 373 of 6,575 first estimates crossed from positive to negative growth or vice versa. UK GDP crossed zero three times in 127 unflagged releases. Two estimates changed from growth to contraction and one changed from contraction to growth. A reading of exactly zero is excluded from the flip count.

No series passed the 5% false-discovery threshold for average 12-month bias. These tests use all ordinary matured estimates, including releases before the rolling backtest's start. Confidence intervals account for serial dependence on the reference-period calendar, leaving gaps where data are unavailable. The reported q-values use the Benjamini–Yekutieli correction within each horizon. [Revision profile](revision-profile.csv) · [Multiplicity method](https://doi.org/10.1214/aos/1013699998) · [HAC method](https://doi.org/10.2307/1913610)
