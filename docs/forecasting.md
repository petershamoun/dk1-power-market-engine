# Point-in-time price-history forecasts

Phase 2B reads the local hourly EUR warehouse. It does not download data, and it does not change the Phase 2A accounting formulas.

## Origin and gate

The research origin is 11:00 Europe/Copenhagen on the civil day before delivery. Ordinary day-ahead gate closure is noon Europe/Copenhagen on that same day, including daylight saving. Both instants are stored in UTC.

| Season | Origin (UTC) | Gate (UTC) |
| --- | --- | --- |
| Standard time | 10:00 on D-1 | 11:00 on D-1 |
| Daylight time | 09:00 on D-1 | 10:00 on D-1 |

A Danish delivery day has 23, 24 or 25 hourly intervals and 92, 96 or 100 quarter-hour intervals. Delivery timestamps stay in UTC. The two autumn occurrences of local 02:00 stay distinct. The first hourly horizon is 13 hours. The last is 35, 36 or 37 hours on a spring, normal or autumn day.

## Information tracks

Each vintage carries the forecast origin, delivery timestamp, series, unit, initialisation time, publication time, retrieval time, vintage id, earliest eligible time, availability evidence, definition id and horizon.

| Track | What it means |
| --- | --- |
| Verified | A stored publication timestamp and an eligibility timestamp. |
| Reconstructed | A documented conservative clock. `published_at_utc` stays empty. |
| Ex post | Realised information. It is not eligible for an operational forecast. |

A reconstructed clock is never rewritten as a verified publication time. Retrieval time is not used as a publication time, and a later archive download does not by itself make a reconstructed vintage ineligible. Where both clocks are known, eligibility may not precede publication or model initialisation, and publication may not precede initialisation. As-of selection keeps the latest eligible vintage. It rejects a future vintage, a known initialisation or publication time after the origin, a non-finite value, a conflicting duplicate, unknown availability, and a mismatched unit or definition. Subsecond publication times are not rounded down onto the origin. A derived feature takes the latest eligibility time of its inputs and the weakest track, and it re-checks each input against the requested origin. A missing input stays missing.

Reason codes live in `dk1_power.forecasting.reasons.ReasonCode`.

## Auction prices

The modelling target is `price_hour_eur` for DK1, in EUR/MWh.

Through the hour starting 2025-09-30 21:00 UTC the series is the native Elspot price (`native_hourly`). From 2025-09-30 22:00 UTC it is the arithmetic mean of four quarter-hour prices (`quarter_hour_arithmetic_mean`). That mean is not a volume-weighted transaction price. An hour without four valid quarters stays missing. `market_resolution` records the boundary.

Historical auction prices use this reconstructed rule, and only this rule:

`reconstructed_day_ahead_auction_18:00_europe_copenhagen_d_minus_1`

A price for local delivery date D is treated as known at 18:00 Europe/Copenhagen on D-1. That instant is after noon local gate closure in both seasons. It is not a verified publication timestamp and it is not the delivery timestamp. The target day's auction is therefore excluded at the 11:00 origin.

A fixed UTC lag of 24 hours on the last hour of a 25-hour delivery day lands on that same delivery date. The feature is rejected with `target_day_lag`. The previous delivery day's same local clock remains a different instant and is eligible when that hour exists.

Features are exact UTC lags of 24, 48 and 168 hours, the previous delivery day's same local clock, the previous week's same local clock, trailing 24-hour and 168-hour means, a 168-hour standard deviation, and calendar terms. Calendar terms are local-hour and weekday harmonics, day-of-year harmonics, Danish public holidays, Constitution Day on 5 June, daylight time, a clock-change day, the local-hour occurrence, and the quarter-hour regime flag. Great Prayer Day is a public holiday through 2023 only. A gap inside a trailing window leaves that statistic missing.

## Research periods

| Delivery dates | Role |
| --- | --- |
| 2020–2023 | Specification and estimation. |
| 2024 | Hyperparameter selection. |
| 2025 | Retrospective pseudo-out-of-sample evaluation. Already described. |
| 2026 | Retrospective stress evaluation. Already described. |
| From 2027 | Prospective log. Empty in this baseline. |

2025 and 2026 are not untouched outcomes. The ridge penalty is chosen on 2024 only and then frozen. The estimation window expands by default. A rolling window is optional and does not require three years of history. Refitting starts on the first origin of each ISO week. Training labels must already have become available at that origin.

## Benchmarks

| Model | Forecast |
| --- | --- |
| P0 | Empirical P10, P50 and P90 by local hour, weekday and hour occurrence. A cell with fewer than 28 prices falls back to hour and occurrence, then to the unconditional sample. |
| P1 | Previous-delivery-day price. P10, P50 and P90 add the quantiles of earlier persistence errors whose targets were available at the refit. Fewer than 28 such errors leaves the point forecast without a distribution. |
| P2 | Ridge point forecast on the eligible price lags and calendar features. NumPy only. The intercept is not penalised. No quantiles are issued. |

The penalty grid is 0.1, 1, 10 and 100. Ties keep the smaller penalty. A point forecast is not reported as a distribution, and no model reports a negative-price probability. Negative prices are retained.

`PriceHistoryModel.fit` and `PriceHistoryModel.predict` are the interface used by the LEAR and elastic-net benchmarks below, and by a later quantile or gradient-boosting model. Prediction frames do not contain the target.

Scores are MAE, RMSE, mean error (actual minus forecast), relative MAE and skill against P1, pinball loss where quantiles exist, P10–P90 coverage and width, quantile crossing, forecast coverage, and the number of eligible origins. Comparisons use the hours on which every compared model has a finite point and a finite target. Slices are year, season, horizon, market resolution and research period.

## Stronger price-history benchmarks

Phase 2C-P adds two point forecasts. P0, P1 and P2 stay on the weekly expanding-window definitions above, including P2's own 2024 ridge grid. The origin remains 11:00 Europe/Copenhagen on D-1. Auction prices remain on the reconstructed 18:00 Europe/Copenhagen D-1 clock.

The canonical LEAR, following Uniejewski, Nowotarski and Weron (2016, Energies) and the Lago, Marcjasz, De Schutter and Weron (2021, Applied Energy) benchmark, assumes that every day has 24 hours. It estimates one LASSO for each hour. The regressors are the 24 hourly prices on days d−1, d−2, d−3 and d−7, together with day-ahead exogenous forecasts when those forecasts exist. The penalty is chosen by AIC along the least-angle regression path. The reference estimator is `LassoLarsIC`.

`dk1_dst_lear` uses that same estimator: scikit-learn `LassoLarsIC` with AIC. It uses the same four lag days and the 24 occurrence-1 local hours. It does not assume a 24-hour day. A spring day has no local hour 2, so `lear_d1_h02` stays missing and any row that needs the missing hour is left out of the fit. Missing prices are not replaced by zero. The second autumn occurrence of local 02:00 is a separate target. Its forecast is the occurrence-1 hour-2 forecast plus the mean difference between the two occurrences on training days only. When a training sample is no larger than its design, the ordinary-least-squares noise variance is not identified, and the variance of the training target is supplied instead. That rule is fixed before 2025.

The restricted price-history design adds Monday–Saturday indicators for the delivery day. Sunday is the intercept baseline, so the weekday effect is identified. Those indicators are part of the published LEAR specification. They are not a Danish daylight-saving adaptation. The published model also uses day-ahead forecasts of load and renewable generation. This benchmark leaves that exogenous block empty.

The elastic net uses the same adapted design. Its L1 weight is one of 0.25, 0.5 and 0.75. The weight is chosen by common-sample MAE on 2024 after the LEAR transform and window have been frozen. A weight of 1 is the LEAR, so this model is reported as `EN` and is a separate comparison. Inside each training sample the penalty is chosen by AIC on the grid 0.0001, 0.01, 1 and 100, with coordinate descent. The grid is not searched on 2025 or 2026.

Two transforms are compared on 2024. The identity leaves EUR/MWh unchanged. The alternative is `asinh((price - median) / MAD)`, the variance-stabilising transform of Uniejewski, Weron and Ziel (2018, IEEE Transactions on Power Systems). The median and the median absolute deviation are computed from the training prices available at that origin. A constant training sample falls back to the identity. The transform is applied to the target and to the 96 price columns, then inverted for the issued forecast. A logarithm is not used, because DK1 prices are negative. Exogenous columns are not transformed.

Two windows are compared on 2024: an expanding window, and a rolling window of 728 days. The length is two 364-day blocks and was set before looking at 2025 or 2026. Ties keep the lower common-sample MAE, then the expanding window, then the identity. LEAR, the elastic net, and both restricted ridge models then use that frozen choice. P0, P1 and P2 remain expanding and weekly. P2 keeps its own 2024 penalty rule, so the previously reported P2 scores stay on the same specification.

## Ridge architecture comparison

`RIDGE-P` estimates one set of predictor slopes and a separate intercept for each occurrence-1 local hour. `RIDGE-H` estimates both the slopes and the intercept separately for each of those hours. Both use the restricted price-history columns, the same training rows, the frozen LEAR transform and window, a daily refit, and the same autumn-hour spread. Column centres and scales are computed once on the pooled training rows, so the slope penalty has the same meaning in every equation. Intercepts are left unpenalised in both architectures, which is the same treatment as the original P2 intercept. The original P2 ridge remains the weekly baseline on the shorter price-and-calendar feature set.

The 96 lag prices and the weekday indicators are constant across the hours of one delivery day. Hour-specific intercepts let the pooled forecast vary through the day. The comparison then isolates the predictive value of hour-specific slopes.

## Common-sample selection

LEAR, elastic-net, and restricted-ridge candidates are scored on 2024 hours that have a finite target and a complete restricted design. An hour that no candidate forecasts is a shared gap and is reported separately. A candidate that misses any remaining hour is ineligible. Its own-sample MAE is reported and is not the selection criterion. Coverage is reported for every candidate. 2025 and 2026 do not enter this choice.

Rows blocked only because a lag day has no such local hour are counted in `coverage.json` under `dst_profile`. They are excluded from the selection population.

## Retrospective tests

Diebold-Mariano tests are written for 2025, for 2026, and for 2025–2026 combined. Development years 2020–2023 and the 2024 selection year are outside those tests. LEAR and the elastic net are compared with persistence (`P1`), hour-specific ridge (`RIDGE-H`), and pooled ridge (`RIDGE-P`). The primary variance uses a Bartlett kernel with a lag of seven calendar days (Diebold and Mariano, 1995; Newey and West, 1987). A missing delivery day widens the calendar gap. The primary p-value compares the Harvey, Leybourne and Newbold (1997) statistic with a Student-t distribution on n−1 degrees of freedom. The unadjusted Diebold-Mariano statistic is also reported against a standard normal reference. Lags 0, 14 and 28 are sensitivity columns. None of these tests is used to choose a model. Daily aggregation removes the test's view of dependence inside the delivery day. Heavy tails and the number of pairwise comparisons are not adjusted for.

LEAR, the elastic net, and both restricted ridge models are refit at each origin. An hour equation is estimated once 56 complete occurrence-1 rows are available. Standardisation uses only the training rows passed into that fit. These models do not issue quantiles. The day after a spring transition can lack a forecast when the previous day has no local hour 2. That hour stays missing.

`ForecastFeatureSet.register_exogenous` accepts a later neighbouring price, weather forecast or physical forecast. `mask_unavailable_exogenous` keeps a value only when its availability timestamp is at or before the row origin. This benchmark registers no exogenous series. The weather archive and the neighbouring-price store are separate acquisitions and are not read here.

Evaluation reports MAE, RMSE, skill against P1, and forecast coverage on the hours where every compared model has a finite point and a finite target. It also writes the daily mean absolute error.

### Run the stronger benchmark on Windows

From the repository root, with the historical warehouse already built on that machine. Run the bounded smoke check first. It uses delivery dates from 1 October 2023 through 14 January 2024, one transform, one window, and one elastic-net weight. It does not select the full-run specification and it does not write a DK1 finding.

```bat
uv sync --locked --all-groups
uv run --locked python -m dk1_power.forecasting.strong_benchmark --warehouse data\warehouse\dk1.duckdb --output research\outputs\forecasting-strong-smoke --smoke
uv run --locked python -m dk1_power.forecasting.strong_benchmark --warehouse data\warehouse\dk1.duckdb --output research\outputs\forecasting-strong
```

Progress lines are flushed to the console during feature construction, hyperparameter selection, and walk-forward estimation. Estimation is sequential so that a 16 GB machine holds one fit at a time. The chosen LEAR, elastic-net, and ridge specifications keep their 2024 forecasts and estimate only the later origins. Elastic-net weights that share a training design are fit from that design once. Ridge penalties and the two architectures share one standardised design per origin; the pooled slopes are the normal equations of the within-hour ridge, accumulated one hour at a time. The LASSO estimator remains `LassoLarsIC`. Each delivery day refits its own 24 hour equations. A later day does not warm-start those paths, because the eligible sample has changed and a warm start would be a different computation. The command reads DuckDB and does not download prices. If `dk1.duckdb` is absent the command exits 2.

The expensive step is one least-angle path per local hour per origin per distinct specification. During 2024 the search fits the identity and asinh transforms on both the expanding and the 728-day windows, then the three elastic-net weights, then the ridge penalty grid. After the freeze, LEAR, the elastic net, `RIDGE-P` and `RIDGE-H` are refit once per later delivery day. P0, P1 and P2 stay on their weekly schedule.

### Synthetic daily-refit profile

One origin was timed on this Linux machine with synthetic normal draws, 24 hours, and the 102 restricted columns. It is not a run on the historical warehouse and it is not a forecast score. The path length of `LassoLarsIC` depends on the sample, so these times are not a formula for another machine or for the warehouse.

With 1,460 complete rows per hour, the LEAR fit took 5.46 seconds, the elastic net 0.93 seconds, the pooled ridge 0.39 seconds, and the hour-specific ridge 0.38 seconds. The same LEAR fit took 1.39 seconds at 730 rows per hour and 3.64 seconds at 2,555 rows per hour. The longer sample was faster, which is the path-length effect. The 1,460-row frame was 31.7 MB. The process high-water mark across that sequence was about 360 MB. A fit is released before the next one starts. The 16 GB machine is sized for that sequential pattern. These measurements do not estimate how long the warehouse command will take.

A parquet fixture is marked as not a DK1 finding:

```bat
uv run --locked python -m dk1_power.forecasting.strong_benchmark --prices-parquet path\to\hourly.parquet --output research\outputs\forecasting-strong-fixture --synthetic
```

Additional outputs are `daily_mae.csv` and `dm_tests.csv`. `configuration.json` records the canonical estimator, the `dk1_dst_lear` adaptation, the frozen 2024 choices, and that the Diebold-Mariano tests were not used for selection.

## Physical forecast record

`issue_base_forecast` can describe one series of the eleven-node renewable hierarchy: seven bottom series, offshore, onshore, solar, and the renewable total. The record can carry a base point, quantile uncertainty, a training cutoff, a label count and horizon-specific covariance metadata. The reconciled value stays empty. A verified record needs a publication timestamp. A reconstructed record must say that it is not verified.

Reconstructed settlement labels, if a later model uses them, are eligible at 08:30 Europe/Copenhagen on local date D+16. That embargo is the long end of the stated 9–15 day publication delay. It is not verified availability. Settlement can still be revised, and this warehouse has no settlement vintage. The verified track stays empty until a real availability time is stored. A short verified history is accepted.

## Run the benchmark on Windows

From the repository root, with the historical warehouse already built on that machine:

```bat
uv sync --locked --all-groups
uv run --locked python -m dk1_power.forecasting.benchmark --warehouse data\warehouse\dk1.duckdb --output research\outputs\forecasting
```

The command reads DuckDB and writes under `research/outputs/`, which is gitignored. It does not download prices. If `dk1.duckdb` is absent the command exits 2.

A parquet fixture is marked as not a DK1 finding:

```bat
uv run --locked python -m dk1_power.forecasting.benchmark --prices-parquet path\to\hourly.parquet --output research\outputs\forecasting-fixture
```

The parquet needs `delivery_time_utc` and `price_eur`. `completeness` and `original_resolution` are used when present.

Outputs:

- `configuration.json` — origin rule, publication rule, window, frozen penalty, and whether the scores are DK1 findings.
- `selection.json` — the 2024 penalty grid.
- `predictions.parquet` — one row per model, origin and delivery hour.
- `evaluation.csv` — own-sample and common-sample scores.
- `coverage.json` — eligible origins and forecast coverage.
- `prospective_log.parquet` — empty until a delivery date is in 2027 or later.

## Tests

Ordinary tests use synthetic prices. Their scores are not empirical DK1 results. Live warehouse access is not required.

The offline command does not collect `tests/live`. The live weather smoke test also skips unless it is run on Linux, because it reads `/proc/net/dev`.

```bat
uv run --locked pytest -q --ignore=tests/live
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
```

## Not in this milestone

Regional GFS acquisition is documented in `docs/weather_acquisition.md`. Neighbouring day-ahead prices are documented in `docs/neighbouring_prices.md`. This price-history benchmark does not read either store. Physical generation forecasts, hierarchical reconciliation, quantile regression, LightGBM, scenarios, FastAPI and the dashboard are not implemented. No original auction publication timestamp has been verified. No settlement vintage has been verified. A run on the local warehouse is an ex-post chronological experiment under the reconstructed auction clock, not a verified point-in-time backtest. The weather archive uses its own reconstructed clock and does not supply a verified publication time. Fixture scores are not DK1 findings.
