# Day-ahead physical forecasting

This note describes the weather-driven volume forecasts in `src/dk1_power/physical_forecasting/`. It reads a regional GFS archive that has already been stored and the local settlement warehouse. It does not download either dataset. It does not reconcile the hierarchy, and it does not report a fixture score as a DK1 result.

The information rule is unchanged. A feature may enter the forecast for delivery day D only when it was eligible at 11:00 Europe/Copenhagen on D-1. Settlement may enter training only after the reconstructed embargo of 08:30 Europe/Copenhagen on the local date sixteen days after delivery. Both clocks are reconstructed. Neither is a verified publication time, and the warehouse stores no settlement vintage. Every issued renewable forecast says so.

## Targets

The renewable targets are the eleven nodes already defined for the settlement hierarchy:

- Seven bottoms: offshore wind below 100 MW and at or above 100 MW; onshore wind below 50 kW and at or above 50 kW; solar below 10 kW, from 10 kW to below 40 kW, and at or above 40 kW.
- Four aggregates: offshore, onshore, solar, and renewable.

An hour enters that hierarchy only when all seven bottoms are finite. Each aggregate is then the strict sum of its own bottoms. A null bottom is not replaced with zero, and the other nodes for that hour are left missing as well. Hydro, self-consumption, exchanges, and central, local, commercial and unknown production stay outside the tree.

Each of the eleven nodes is forecast on its own. The aggregate forecast is not overwritten by the sum of the bottom forecasts. That replacement would be reconciliation. Reconciliation is not implemented. Out-of-sample residuals are stored so a later step can estimate a covariance.

Consumption is not a node of that tree. Three series are estimated separately, and they are not spliced:

- `grid_consumption_mwh` is published gross consumption minus both self-consumption columns. If gross consumption or either self-consumption column is null, grid consumption is null.
- `gross_consumption_pre_break_mwh` is published gross consumption before 1 September 2026 00:00 UTC.
- `gross_consumption_post_break_mwh` is published gross consumption from that instant.

From 1 September 2026 the commercial self-consumption column is null in the settlement definition used here, so grid consumption is undefined. The post-break gross series is not copied into the pre-break series or into grid consumption. A finite commercial self-consumption value after the break would still be subtracted if it appeared; the date split is there because the content of published gross consumption changes, not because the code blanks a finite self-consumption column.

A point is not a valid forecast outside its definition window. Grid consumption and pre-break gross consumption stop at 1 September 2026 00:00 UTC. Post-break gross consumption starts then. Outside that window the point and the residual are left missing and `definition_applicable` is false.

The post-break gross series has no finite label in 2024. S2 and S3 are withheld for it. Their specification is not chosen from 2025 or 2026 errors, and it is not copied from the pre-break series. S0 and S1 remain, because they were fixed before any score. The same withholding applies to any series whose applicable 2024 labels are all missing.

The unit of every target and every point forecast is MWh over the settlement hour. Prices do not enter these models.

## Weather that may be used

The weather source is the stored NOAA GFS operational archive, dataset `noaa-gfs-forecast`, one snapshot per initialisation. The grid is 54.50–58.00°N and 7.50–11.75°E at 0.25°, 15 by 18 cells. The delivery window of that archive is 2 May 2021 through 7 December 2026 inclusive. There is no eligible vintage in this archive before 2 May 2021, so that date is the start of the physical specification. It is earlier than the price-history sample only in the documents that describe prices; it is not extended backwards here.

The primary cycle is 00:00 UTC on D-1. Its reconstructed eligibility is 08:00 UTC the same day. The only fallback is 12:00 UTC on D-2, eligible at 20:00 UTC. Retrieval time and archive `flushed_at` are not publication times. If the stored track is ex post, or if the reconstructed eligibility is after the origin, the weather features for that delivery day are left missing. They are not filled from another cycle.

1 December 2022 is the delivery day of the incomplete 30 November 2022 00:00 UTC cycle. The snapshot stays readable. Hours and cells that are missing stay missing. They are not interpolated and they are not replaced with a later cycle.

The loader reads the weather index once and then one regional snapshot at a time. It reduces that snapshot to the delivery hours and drops the cell table before the next day. The modelling frame is one row per delivery hour. It does not hold the 270-cell history.

Reduced hours are cached under `--output\feature_cache`, or under `--feature-cache` when that path is set. A cached day is reused only when the feature-code version, initialisation time, archive snapshot id, checksum, byte count and incompleteness flag still match the index, and the snapshot file still has that checksum. A mismatch is reduced again. The cache stores hourly features and diagnostic counts, not the cell cube.

Settlement labels are read only for the delivery hours in the requested window. A run that starts after 2 May 2021 therefore does not see the earlier labels. The full command below is the one that matches the estimation design.

## Completeness before fitting

Each cell of each modelled field is counted in one of five classes. The value is not rewritten.

- Unavailable: missing or not finite.
- Suspicious: outside a pre-specified physical bound. A suspicious cell is left out of the spatial mean and is not replaced with zero.
- Negative rounding residue: a small negative radiation or cloud value inside the residue floor. It stays in the raw mean.
- Genuine zero: an exact zero that is inside the physical range.
- Finite: any other in-range value.

The bounds are not estimated from forecast errors. Wind components are suspicious beyond 80 m/s in absolute value. Temperature is kept from −45°C to 45°C. Surface pressure is kept from 90,000 Pa to 105,000 Pa, so a zero pressure is suspicious rather than a calm. Hourly shortwave residue is kept down to −5 W/m² and is suspicious above 1,400 W/m². Hourly cloud residue is kept down to −1 percent and is suspicious above 100 percent.

A spatial mean is computed only when at least 80 percent of the cells in the mask are usable. Usable means finite, genuine zero, or residue. Below that fraction the mean is missing. It is not filled from the cells that remain.

Lead 0 of the hourly shortwave series has no averaging window. It is counted separately and is not joined to a settlement hour.

## Features

Two representations are defined before any score is computed. `regional` is the unweighted mean of all 270 cells. `technology` uses a geographic partition that is also fixed in advance:

- North Sea: longitudes at or west of 8.00°E. That is the last 0.25° column west of the approximate Jutland North Sea coast.
- Land: longitudes at or east of 8.25°E.

The two masks do not overlap and together they cover the grid. Every cell has weight 1. These are not capacity weights. This warehouse does not contain a historical installed-capacity series, so no feature is described as capacity-weighted. The masks were not chosen by 2025 or 2026 forecast performance.

Offshore bottoms and the offshore node compare regional 100 m wind with North Sea 100 m wind. Onshore bottoms and the onshore node compare regional 100 m wind with land 80 m wind. Solar bottoms and the solar node compare regional and land solar blocks. The renewable total compares regional 100 m wind plus regional solar with North Sea 100 m wind, land 80 m wind, and land solar. Consumption compares a regional temperature, wind and radiation block with the same block on land plus North Sea 100 m wind speed. Calendar terms are in both representations. The quarter-hour price flag is not.

A wind block is the mean speed, the standard deviation of speed, the mean of cubed speed, and the mean sine and cosine of wind direction. Direction is the meteorological direction the wind blows from: `atan2(−u, −v)`. It is undefined below 0.5 m/s. If fewer than 80 percent of the mask cells have a defined direction, the direction features are missing.

Solar uses the stored hourly shortwave, a separate positive-part mean `max(value, 0)` on usable cells, hourly cloud, and temperature. The settlement hour that starts at T uses the hourly radiation whose interval starts at T. That value sits on the lead whose valid time is T plus one hour. The native running average is not joined on its valid time. Residue remains in the raw shortwave mean. The positive part is a named feature, not a silent replacement of the raw series. Hourly cloud is recovered from the stored running-average cloud by the same duration-weighted difference used for shortwave.

Heating and cooling degrees are the means of the cell-level transforms, with bases 17°C and 22°C. They are not the degree-day of the mean temperature.

The physical regression adds three transforms of each mask-mean speed it already uses: `max(speed − 3, 0)`, `min(max(speed, 0), 12)`, and an indicator that the mean speed exceeds 25 m/s. It also adds the square of each temperature it already uses. The cut-in, rated and cut-out speeds are fixed conventions. They are not a plant power curve and they were not estimated from DK1 generation. They are applied to the spatial-mean speed. The cubed-speed feature is the mean of the cell cubes, which keeps the spread that a transform of the mean would remove.

Calendar features are the local hour and its second harmonic, the day of year, the weekday, Danish public holidays, Constitution Day, daylight time, clock-change days, and the repeated-hour occurrence. Local time is Europe/Copenhagen. The stored key is UTC. A spring day has 23 hours and an autumn day has 25. Repeated local hours stay distinct.

## Models

The ladder is:

- S0, a seasonal mean by month, local hour and hour occurrence. A cell with fewer than 28 labels falls back to local hour and occurrence, then to the unconditional mean. S0 does not read weather. The cell size is not tuned.
- S1, eligible persistence. The forecast is the latest earlier observation of the same local hour and occurrence whose settlement embargo had already passed at this origin. It is not yesterday. Under the D+16 rule, the label for local day L is eligible at the origin for delivery day D only when L is at or before D−17.
- S2, ridge regression on one pre-specified representation. The intercept is not penalised. Columns are standardised. The penalty is chosen from 0.1, 1, 10 and 100.
- S3, the same ridge with the power-curve and temperature-square columns added.
- S4, gradient boosting. A tree can represent direction interactions that a linear ridge cannot. LightGBM is the appropriate library and it is not a locked dependency. This change does not edit `pyproject.toml` or `uv.lock`. S4 raises rather than fitting an unlocked booster. Deep learning is not introduced.

S2 and S3 are estimated both pooled across hours and separately by local hour and occurrence. A fit is refused when the eligible complete rows do not exceed the number of columns. A prediction row that still contains the target is refused. Negative point forecasts are kept.

Weather rows enter S2 and S3 only when `feature_available_at` is at or before that row's own origin and the feature columns are complete. S0 and S1 do not require weather.

## Evaluation

Refits fall on the first origin of each ISO week. The window is expanding. A rolling window is implemented and is not the default. Splits are chronological. There is no random cross-validation.

The periods follow the price-history calendar, with the physical sample starting on 2 May 2021:

- 2021–2023: specification and estimation.
- 2024: selection of representation, pooled or hour-specific structure, and ridge penalty, separately for S2 and S3.
- 2025: retrospective evaluation.
- 2026: retrospective stress evaluation.

Selection walks only delivery dates before 1 January 2025. For S2, and separately for S3, every candidate that produces at least one finite 2024 point is scored on the hours where every such candidate has a finite point and the applicable label is finite. A candidate that misses an hour does not keep that hour in its own MAE. Candidate coverage is stored on the selection row and is not part of the ranking. The tie-break on that common MAE is smaller penalty, then pooled before hour-specific, then the representation name. It does not look at 2025 or 2026. After the choice is frozen, the same specification is walked on the full sample, and coefficients may use labels that have passed the embargo at each later origin. The 2025 and 2026 targets are not inside the training set of their own origins.

The selected specification becomes knowable only when the last applicable finite 2024 label has passed the embargo. `specification_known_at_utc` is that clock. `specification_known_at_origin` is false for every S2 and S3 origin before it, including origins in 2025 that fall before the December 2024 labels are eligible. Those earlier rows are reproduced so the residual file is complete. They are not forecasts that could have been issued under the final specification. S0 and S1 are pre-specified, so their specification was known at every origin in the sample.

`training_available_through_utc` is the latest reconstructed label-availability time among the rows offered to that refit. `training_label_latest_delivery_utc` is the latest delivery time among those same rows. The delivery time is earlier. It is not used as the availability clock.

Each issued row has `label_available_at_utc`, the embargo of its own delivery, and `residual_available_at_utc`, the same clock when the residual is finite. `residual_role` is `development` before 2024, `selection` in 2024, and `retrospective_evaluation` in 2025 and 2026. A later covariance should use the retrospective rows, and for S2 and S3 only the rows with `specification_known_at_origin` true. Refit time, model version, forecast origin and delivery timestamp are kept on the forecast and on the residual.

The unique forecast key is `series_id`, `model_id`, `origin_at_utc`, `delivery_time_utc`. `forecast_id` repeats across hours and is not unique. The writer rejects a duplicate key.

Models are compared on the hours where every compared model has a finite point and the target is finite. Reported scores are MAE, RMSE, bias (actual minus forecast), and MAE and RMSE divided by the mean absolute target. The ratio is omitted when that scale is below 1 MWh, so a near-zero solar night does not produce an unbounded number. The same scores are reported by meteorological season and by local delivery hour. These rungs do not issue prediction intervals, so interval coverage is not reported. Forecast coverage is the share of issued rows with a finite point.

Forecast identifiers for the hierarchy have the form `model:definition:series`. They do not change from hour to hour. The model version carries the penalty, the representation and the structure. Residuals are `target − point` and are written for hierarchy rows where that residual is finite. Because of the embargo, the target hour is not in the training set of its own origin.

Consumption predictions are written apart from the hierarchy. They are not passed through the hierarchy forecast contract.

A run is marked `empirical_dk1_results` only when `--empirical-dk1` is set and neither `--max-days` nor `--estimation-smoke` is set. That mark means the scores were computed from the local archives over the requested window. It does not make the clocks verified. A bounded run cannot receive the mark. Scores in the offline tests are synthetic and are not DK1 findings.

## Outputs

The command writes one series, and one model within that series, before retaining the next. Paths under `--output`:

- `weather_variable_diagnostics.parquet` — class counts by field.
- `weather_cell_diagnostics.parquet` — the same counts by grid cell.
- `predictions/<series_id>/<model_id>.parquet` — hierarchy base forecasts. `reconciled_point` is null.
- `consumption_predictions/<series_id>/<model_id>.parquet` — the consumption series that were requested.
- `residuals/<series_id>.parquet` — finite hierarchy residuals, with availability clocks, residual role and both training timestamps.
- `evaluation.csv` — own-sample and common-sample scores.
- `selection.json` — the common-sample 2024 grid, candidate coverage, and the frozen choice or the withheld-regression policy.
- `coverage.json` — forecast coverage by series, model and period.
- `configuration.json` — the family, the forecast key, the empirical-result flag, and the limits.
- `feature_cache/<delivery_date>/` — hourly features, diagnostic counts and provenance. This is a cache, not a result.

Progress is printed to stderr and flushed after each delivery day, again when each selection candidate starts, and again when each issued model is written.

## Windows execution

Do not download the archives again. Point the command at the copies already on disk. Install the locked environment first. This package does not add a dependency.

```bat
uv sync --locked --all-groups
uv run --locked python -m dk1_power.physical_forecasting --weather E:\dk1-weather --warehouse E:\dk1-power-market-engine\data\warehouse\dk1.duckdb --output E:\dk1-physical-forecasts --start 2021-05-02 --end 2026-12-07 --empirical-dk1
```

`--start` and `--end` are inclusive Europe/Copenhagen delivery dates. The full window is required so that 2021–2023 labels are in the estimation sample. The machine assumption is 16 GB of RAM. The loader does not hold the regional cell history. It holds one snapshot at a time, then the hourly feature frame. Forecast files are written by series and model so the run does not accumulate every prediction record before the first write.

A two-day ingestion smoke reads the first two delivery days and must not be described as a DK1 result. Omit `--empirical-dk1`.

```bat
uv run --locked python -m dk1_power.physical_forecasting --weather E:\dk1-weather --warehouse E:\dk1-power-market-engine\data\warehouse\dk1.duckdb --output E:\dk1-physical-forecasts-smoke --start 2021-05-02 --end 2026-12-07 --max-days 2
```

An estimation smoke keeps a pre-specified subset: 1 November through 31 December 2023 for training, 1–29 February 2024 for selection, and 20–22 January 2025 as a retrospective check. Those dates were not chosen by forecast error. The run is still not a DK1 result. `--series` fits one series before the eleven-node experiment. `--max-days` and `--estimation-smoke` cannot be combined.

```bat
uv run --locked python -m dk1_power.physical_forecasting --weather E:\dk1-weather --warehouse E:\dk1-power-market-engine\data\warehouse\dk1.duckdb --output E:\dk1-physical-forecasts-estimation-smoke --start 2021-05-02 --end 2026-12-07 --estimation-smoke --series offshore
```

`--series` may be repeated. A missing weather root or warehouse exits with status 2. The same status is used for a refused date or a refused series.

Ordinary tests do not open those paths:

```bat
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
```

## Not in this step

Reconciliation and the summing-matrix coherence test are not run. The residuals are the input a later covariance can use. S4 is not fitted. No deep-learning model is fitted. No capacity weights are used. No geographical mask was selected from 2025 or 2026 errors. No settlement vintage is available, so a walk on the latest settled labels is not a verified point-in-time backtest. The GFS eligibility clock remains the reconstructed clock from the weather acquisition. Scenarios, price quantiles, FastAPI and the dashboard are unchanged and are not part of this command.
