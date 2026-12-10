# DK1 Power Market Engine

Local data foundation for the Western Danish electricity market (DK1).

Phase 1B loads four Energinet datasets into immutable Parquet snapshots and a local DuckDB warehouse. It harmonises hourly EUR prices across the September 2025 market-time-unit change and checks the published gross-consumption balance.

Phase 2B fits chronological price-history benchmarks from the local hourly EUR warehouse. Regional NOAA GFS forecasts are acquired separately by `python -m dk1_power.weather_data`, into `data/weather/` rather than the Energinet warehouse. The rules and the Windows commands are in `docs/weather_acquisition.md`. Physical generation forecasts, reconciliation, scenario simulation, FastAPI, and the React dashboard are not implemented. The price-forecast origin and the Windows benchmark command are in `docs/forecasting.md`.

Phase 2C-M describes neighbouring day-ahead prices and builds point-in-time cross-market features. The commands and the nested information sets are in `docs/cross_market.md`. That package does not fit LEAR, ridge, elastic net or gradient boosting.

Phase 2A is the ex-post research package in `docs/research/`. Seven chapters cover measurement, generation, zone residual demand, renewable capture prices, exchanges, prices, and forecastability. Descriptive tables include 2025 and 2026. `sample_role` is kept for a later chronological experiment. The scripts read the local warehouse after `dk1 transform` and do not fit a model. `research/outputs/` is gitignored.

## Current status

Implemented:

- Energinet HTTP client, with timeouts, JSON checks, HTTP 429 handling, and bounded retries.
- Ingestion for `ProductionConsumptionSettlement`, `Elspotprices`, `DayAheadPrices`, and `Forecasts_Hour`.
- Dataset contracts checked against live metadata before a batch is promoted.
- Raw Parquet snapshots that are not overwritten by a later retrieval.
- DuckDB tables for the current analytical view, ingestion runs, and data-quality issues.
- Danish-local calendar windows, UTC keys, and daylight-saving transitions.
- Derived hourly EUR prices and settlement accounting diagnostics.
- A command-line interface that can rebuild the warehouse without a network connection.

The default Energinet ingestion area is DK1. Neighbouring day-ahead prices for DK2, DE, NO2, SE3 and SE4 are stored separately by `market_data`.

## Installation

Python 3.12. The only package workflow is [uv](https://docs.astral.sh/uv/). It reads `pyproject.toml` and installs the locked versions in `uv.lock`.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
cd dk1-power-market-engine
uv sync --all-groups
```

`uv sync` creates `.venv` in the project directory. Do not combine this with pip, Poetry, or a second lockfile.

Check the install:

```bash
uv run dk1 --help
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

The same commands work through `.venv/bin/dk1`, `.venv/bin/pytest`, and `.venv/bin/ruff` after `uv sync`.

## CLI

Dates are Danish local calendar days in Europe/Copenhagen. `--start` is inclusive and `--end` is exclusive. The API is called with those local midnights. Rows are then kept only when their UTC delivery timestamp falls in the same half-open interval.

```bash
uv run dk1 inspect --dataset Elspotprices
uv run dk1 ingest --dataset Elspotprices --start 2025-09-29 --end 2025-10-01
uv run dk1 ingest --dataset DayAheadPrices --start 2025-10-01 --end 2025-10-03
uv run dk1 transform
uv run dk1 validate
uv run dk1 status
```

Further commands:

```bash
uv run dk1 ingest --dataset ProductionConsumptionSettlement --incremental
uv run dk1 ingest --dataset DayAheadPrices --refresh-days 14
uv run dk1 ingest --dataset ProductionConsumptionSettlement --revision-months 6
uv run dk1 ingest --dataset Elspotprices --start 2025-09-29 --end 2025-10-01 --force
uv run dk1 rebuild
uv run dk1 --data-dir /path/to/data status
```

`--incremental` is the short routine update. For settlement it looks back 21 local days and stops before the current local date. For day-ahead prices and hourly forecasts it looks back 3 local days and includes the next delivery day. `--revision-months` is only for settlement. It is the longer re-pull, defaulting to six calendar months, and it is not the same operation as `--incremental`.

`Elspotprices` is discontinued. A repeat request is skipped only when every required UTC hour in the Danish-local window is already in the analytical table, or when the window has no required hour because it is outside the verified DK1 lifetime. One stored hour does not make a day complete. `--force` downloads the window again. `--incremental` on Elspotprices makes no request.

A finished download that is missing a required historical interval is status `partial` and exit code 5. The valid rows are still promoted, with their batch id and retrieval time. It is not marked complete. A window inside the settlement publication delay, a future unpublished delivery period, and a window outside the verified dataset lifetime exit 0. `dk1 validate` still returns exit code 1 when a blocking error is present. Warnings do not fail validation.

`transform`, `validate`, `status`, and `rebuild` read the local warehouse. They do not call the API. `inspect` and `ingest` do. `status` reports derived prices and settlement diagnostics as `missing`, `current`, or `stale`. `transform` is what makes them current again after a source revision. A failed ingest that does not change the analytical tables does not make them stale.

Failures return a non-zero exit code. A rate limit, a retry budget that cannot honour `Retry-After`, or a broken page is an incomplete ingestion, not an empty dataset and not a successful load. Records already retrieved on earlier pages of that call are kept in an incomplete raw snapshot and are not promoted. Exit code 4 is a permanent HTTP error, invalid JSON, or a schema rejection. Exit code 3 is an incomplete request. Exit code 1 is a transient failure or a promotion that did not commit. Exit code 2 is a usage error. `validate` and `rebuild` use exit code 1 when a blocking data-quality error is present.

Useful environment variables:

| Variable | Meaning |
| --- | --- |
| `DK1_DATA_DIR` | Root for `raw`, `processed`, and `warehouse` |
| `DK1_BASE_URL` | API origin. Default `https://api.energidataservice.dk` |
| `DK1_ACCOUNTING_TOLERANCE_MWH` | Source-accounting tolerance. Default `0.001` |
| `DK1_PAGE_LIMIT` | Positive page size. `0` is rejected |
| `DK1_CHUNK_DAYS` | Local days per historical request. Default `7`. Maximum `366` |
| `DK1_MIN_INTERVAL_SECONDS` | Pause between requests. Default `2` |

## Storage

```text
data/raw/{dataset}/{batch_id}/observations.parquet
data/raw/{dataset}/{batch_id}/manifest.json
data/processed/price_hour_eur.parquet
data/processed/settlement_accounting.parquet
data/warehouse/dk1.duckdb
```

Raw snapshots keep the source column names, original values, nulls, and original timestamp strings. The manifest records the retrieval time in UTC, the request, the batch id, a hash of the metadata document, and whether promotion succeeded. The metadata response itself is `metadata.json` when it was retrieved. A batch id is not reused to replace `observations.parquet`. A later download is a new batch. `retrieved_at` is when this program stored the response. It is not when Energinet first published the hour. The parquet write and the DuckDB commit are separate: a crash between them leaves a `pending` snapshot, and `dk1 rebuild` can apply it. A snapshot whose promotion failed is left on disk and is not applied.

DuckDB holds the latest promoted retrieval for each analytical key, plus derived prices and quality issues. For day-ahead prices that key is the UTC instant and the price area. `2024-06-15T00:00:00` and `2024-06-15T00:00:00Z` are the same instant. The published `TimeDK` stays in the raw snapshot and in the row, and a contradictory local timestamp does not create a second analytical row. `dk1 rebuild` refills the analytical tables from `complete` and `partial` snapshots that are pending or promoted, and it records each snapshot's requested Danish-local window so validation can still see an entirely missing boundary day. Incomplete snapshots and failed promotions stay on disk and are not promoted. Raw snapshots are not deleted.

A `dk1.duckdb` file created before `coverage_status` was stored cannot be altered in place. Move `data/warehouse/dk1.duckdb` aside, leave `data/raw/` untouched, and run `dk1 rebuild`. That creates a new warehouse from the snapshots. The command refuses the old file and does not delete raw data.

Downloaded files, the database, caches, and `.venv` are gitignored. The `.gitkeep` files in `data/` are the only data paths that belong in Git.

## Tests

Ordinary tests use synthetic fixtures and mocked HTTP. They do not need a network connection. The synthetic fixtures are labelled and are not Energinet observations.

```bash
uv sync --locked --all-groups
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
```

GitHub Actions runs those four `uv` commands on Python 3.12. The workflow does not call the Energinet API. Branch protection is unchanged.

## Source limitations

The economic limits from the Phase 1A audit still apply. In particular:

- `GrossConsumptionMWh` is a published balance, not an independent demand meter. Null addends are omitted and are not treated as zero.
- The default 0.001 MWh accounting tolerance is for that published balance. Forecast reconciliation, which is not implemented, keeps a separate 1e-6 tolerance.
- Hourly prices after 30 September 2025 are time averages of quarter-hour prices. Missing quarters are not interpolated.
- `ForecastDayAhead` has a documented 18:00 Europe/Copenhagen D-1 schedule and no verified issue timestamp. It is not a valid feature at 11:00 Europe/Copenhagen on D-1. `TimestampUTC` dates `ForecastCurrent` only.
- Forecast technology names are not settlement categories.
- Loss values from local 18 November 2026 stay flagged. An afternoon retrieval on 7 December 2026 did not reproduce the morning audit's roughly 50,000 MWh transmission-loss hours. The stored values were not rescaled. See DEC-023.
- The 1 January 2020 solar and commercial classification change is an observed adjacent-day sample, not a proven start for every historical hour.
- Settlement has no vintage id. A revised-settlement extract cannot be described as the information available on a historical morning.

## Reproducibility

A new machine needs Python 3.12, uv, and this repository. `uv sync --locked --all-groups` installs the locked dependencies. The warehouse can be rebuilt from the raw snapshots already on disk with `uv run dk1 rebuild`. Creating those snapshots requires the Energinet API and an explicit `dk1 ingest` command. Nothing is downloaded at import or at process start.

Details of the pipeline are in `docs/architecture.md`. Field definitions are in `docs/data_dictionary.md`. The audit is `docs/data_source_audit.md`. Implementation choices made after that audit are appended in `docs/decision_log.md`.
