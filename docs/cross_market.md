# Cross-market prices

This package describes realised day-ahead prices in DK1, DK2, DE, NO2, SE3 and SE4, and it builds the neighbouring-price features a later model can join to the existing DK1 price-history features. It does not fit LEAR, ridge, elastic net or gradient boosting. Those estimators stay in the forecasting work.

The two uses are separate.

| Track | What it answers | What it must not be called |
| --- | --- | --- |
| Ex post | How the realised hourly EUR prices moved together | A forecast, a causal effect, or a measure of interconnector capacity |
| Point in time | Which earlier auction prices were eligible at 11:00 Europe/Copenhagen on D−1 | The target day's auction |

## Auction clock

The clock is the forecasting package's rule `reconstructed_day_ahead_auction_18:00_europe_copenhagen_d_minus_1`. A price for local delivery date D is treated as known at 18:00 Europe/Copenhagen on D−1. That instant is not a verified publication timestamp. The original publication time is unknown, and the retrieval time is not used in its place.

DK1 and the five stored neighbour zones clear in the same SDAC auction. At the 11:00 origin on D−1, delivery date D is not yet treated as known for any of them. A feature must also come from a strictly earlier Danish delivery date. On a 25-hour day the last hourly UTC instant, lagged by 24 hours, falls on local midnight of that same delivery date. The lag is dropped. The stored price is kept for description. Spring days have 23 hours and ordinary days have 24. Repeated local hours stay distinct because the key is UTC.

## What is connected to DK1

The price areas are auction zones. The DK1 settlement identity does not resolve them all to cables.

| Zone | What the warehouse supports |
| --- | --- |
| DK2 | `ExchangeGreatBelt_MWh` is named as the DK1–DK2 link. It is an internal Danish connection. |
| DE | `ExchangeGE_MWh` is exchange with Germany. The price area is DE. The column is not a verified meter for that bidding zone alone. |
| NO2 | `ExchangeNO_MWh` is exchange with Norway. The stored price area is NO2. The column is not labelled NO2. |
| SE3 | `ExchangeSE_MWh` is exchange with Sweden and is not split by bidding zone. A SE3 price does not establish a direct DK1–SE3 cable. |
| SE4 | The same Sweden column. A SE4 price does not establish a direct DK1–SE4 cable. |

A small DK1 spread is a description of two auction results. It is not evidence of unconstrained capacity. Realised flows are not in the neighbour-price store and are not used as predictors.

## Ex-post tables

`python -m cross_market empirical` reads the local databases and writes tables and figures. Correlations are Pearson correlations on pairwise-complete hours. A correlation from fewer than 24 hours is withheld. Missing prices stay missing. Hours are aligned on UTC. A gap stays null when a lead–lag is shifted, so the next observed hour is not borrowed.

The lead–lag is `corr(DK1(t), zone(t+lag))` for lags from −24 to +24 hours. A positive lag means the zone price is later in clock time. The lag with the largest absolute correlation is an association peak, not a causal lead.

Spreads are neighbour minus DK1, in EUR/MWh. A positive spread means the neighbour auction was more expensive. Shares within 1 EUR/MWh and within 5 EUR/MWh are reporting bands. The 5 EUR band was fixed as a round reporting width. It was not estimated from this sample. The 150 EUR/MWh extreme is the existing Phase 2A reporting threshold.

Calendar years, meteorological seasons and local hours are descriptive slices. Two further windows are pre-specified contrasts, not estimated breaks:

| Window | Local dates |
| --- | --- |
| `calendar_2022` | 1 January 2022 through 31 December 2022. This is the pre-specified crisis calendar year. |
| `before_quarter_hour_auction` | 3 July 2025 through 30 September 2025 |
| `after_quarter_hour_auction` | 1 October 2025 through 29 December 2025 |

The transition windows overlap calendar 2025. They compare the last 90 local days of the hourly auction with the first 90 local days of the quarter-hour auction, using the hourly EUR mean after 1 October 2025. They do not re-partition the whole sample.

The user's acquisition audit reports 459,855 native neighbour observations and 303,960 harmonised hourly observations, with no missing or null prices, from 1 January 2020 through 7 December 2026. This package does not recompute that audit. If the databases are not on the machine, the command exits 2 and writes no substitute finding.

## Point-in-time features

The feature set id is `cross_market_v1`. Each row is one DK1 delivery hour. The join key to the forecasting frame is `origin_at_utc` and `delivery_time_utc`, both timezone-aware UTC.

Neighbour price levels, in EUR/MWh:

- `nb_{zone}_lag24h`, `nb_{zone}_lag48h`, `nb_{zone}_lag168h`
- `nb_{zone}_prev_day`, `nb_{zone}_prev_week` for the same local clock and the same local-hour occurrence

Zones are DK2, DE, NO2, SE3 and SE4. These levels are the lagged regional prices.

Historical spreads use the same lags. `spread_{zone}_minus_dk1_lag24h` is the neighbour lag minus the DK1 lag. If either price is missing, the spread is missing.

At the 24-hour lag, and only when DK1 and all five neighbours are finite:

- `xs_mean_lag24h`, `xs_std_lag24h`, `xs_range_lag24h` in EUR/MWh
- `neg_DK1_lag24h` and `neg_{zone}_lag24h`, equal to 1 when that price is negative and 0 otherwise
- `neg_count_lag24h`, the count of those six negatives
- `regional_pc1_lag24h`, a dimensionless score

The factor standardises the six lag-24 prices with the mean and population standard deviation of delivery dates from 1 January 2020 through 31 December 2023, then takes the first principal component. The DK1 loading is kept non-negative so the score rises when the common price level rises. The same mean, scale and loadings are applied after 2023. They are not refit on 2024, 2025 or 2026. A call that asks for a training end after 1 January 2024 is rejected.

Every feature has a reason column. `target_day_lag` means the lag fell on the target delivery date. `future_vintage` means the reconstructed clock was still after the origin. A null feature is not a zero.

`target_price_eur` is the ex-post DK1 label. It is not a feature. `label_available_at_utc` is the reconstructed clock of that label, which is after the 11:00 origin. `model_frame` drops the label.

## Information sets

The controlled comparison adds columns. It does not change the estimator. Block A is `dk1_power.forecasting.prices.MODEL_FEATURE_COLUMNS`. This package does not copy those columns.

| Set | Columns added by this package |
| --- | --- |
| `dk1_prices_calendar` | None |
| `dk1_plus_neighbour_prices` | Neighbour price levels |
| `dk1_plus_neighbour_prices_and_spreads` | Levels and historical spreads |
| `dk1_plus_regional_factors` | Levels, spreads, cross-section, factor and negative-price indicators |

Score every specification on the hours where the largest set and the DK1 target are both finite. That is `common_evaluation_mask`. A smaller set is not given the extra hours it could have used alone. Do not choose a penalty, a lag, or a factor on 2025 or 2026.

## Windows

From the repository root, with the local databases already built. This patch does not download them.

```powershell
certutil -hashfile .\neighbouring-cross-market.patch SHA256
git checkout b106a37330741b86d0c099563fde01dc38667fe8
git apply --check --whitespace=nowarn .\neighbouring-cross-market.patch
git apply --whitespace=nowarn .\neighbouring-cross-market.patch
uv sync --locked --group dev
uv sync --locked --group research
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
```

Ex-post tables and figures, written under `research\outputs\cross_market`, which is gitignored:

```powershell
uv run --locked python -m cross_market empirical --dk1 data\warehouse\dk1.duckdb --neighbours E:\dk1-power-market-engine\data\market_data\neighbour_prices.duckdb --output research\outputs\cross_market
```

Point-in-time features for the acquired history. The end date is exclusive.

```powershell
uv run --locked python -m cross_market features --dk1 data\warehouse\dk1.duckdb --neighbours E:\dk1-power-market-engine\data\market_data\neighbour_prices.duckdb --start 2020-01-01 --end 2026-12-08 --output research\outputs\cross_market\features.parquet
```

The factor loadings are written beside that parquet as `features.factor.json`. The coverage table is `features.coverage.csv`. If either database is missing, both commands exit 2 and do not write a result.
