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

`PriceHistoryModel.fit` and `PriceHistoryModel.predict` are the interface for a later LEAR, quantile regression or gradient-boosting model. Prediction frames do not contain the target.

Scores are MAE, RMSE, mean error (actual minus forecast), relative MAE and skill against P1, pinball loss where quantiles exist, P10–P90 coverage and width, quantile crossing, forecast coverage, and the number of eligible origins. Comparisons use the hours on which every compared model has a finite point and a finite target. Slices are year, season, horizon, market resolution and research period.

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

```bat
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
```

## Not in this milestone

Regional GFS acquisition is documented in `docs/weather_acquisition.md`. Day-ahead renewable and consumption forecasts that use that archive are documented in `docs/physical_forecasting.md`. Hierarchical reconciliation, LEAR, quantile regression, LightGBM, scenarios, FastAPI and the dashboard are not implemented. No original auction publication timestamp has been verified. No settlement vintage has been verified. A run on the local warehouse is an ex-post chronological experiment under the reconstructed auction clock, not a verified point-in-time backtest. The weather archive uses its own reconstructed clock and does not supply a verified publication time.
