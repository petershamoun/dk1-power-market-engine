# DK1 Power Market Engine

Local data foundation for the Western Danish electricity market (DK1).

Phase 1B loads four Energinet datasets into immutable Parquet snapshots and a local DuckDB warehouse. It harmonises hourly EUR prices across the September 2025 market-time-unit change and checks the published gross-consumption balance.

Forecasting, reconciliation, price models, scenario simulation, FastAPI, and the React dashboard are not implemented.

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

The default price area is DK1. Other areas are out of scope.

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

`Elspotprices` is discontinued. After a window has been promoted, a repeat request does not download it again unless `--force` is set. `--incremental` on Elspotprices makes no request.

`transform`, `validate`, `status`, and `rebuild` read the local warehouse. They do not call the API. `inspect` and `ingest` do.

Failures return a non-zero exit code. A rate limit, a retry budget that cannot honour `Retry-After`, or a broken page is an incomplete ingestion, not an empty dataset and not a successful load.

Useful environment variables:

| Variable | Meaning |
| --- | --- |
| `DK1_DATA_DIR` | Root for `raw`, `processed`, and `warehouse` |
| `DK1_BASE_URL` | API origin. Default `https://api.energidataservice.dk` |
| `DK1_ACCOUNTING_TOLERANCE_MWH` | Source-accounting tolerance. Default `0.001` |
| `DK1_PAGE_LIMIT` | Positive page size. `0` is rejected |
| `DK1_MIN_INTERVAL_SECONDS` | Pause between requests. Default `2` |

## Storage

```text
data/raw/{dataset}/{batch_id}/observations.parquet
data/raw/{dataset}/{batch_id}/manifest.json
data/processed/price_hour_eur.parquet
data/processed/settlement_accounting.parquet
data/warehouse/dk1.duckdb
```

Raw snapshots keep the source column names, original values, nulls, and original timestamp strings. The manifest records the retrieval time in UTC, the request, the batch id, and a hash of the metadata document. A later download is a new batch. `retrieved_at` is when this program stored the response. It is not when Energinet first published the hour.

DuckDB holds the latest successful retrieval for each source key, plus derived prices and quality issues. `dk1 rebuild` deletes and refills those analytical tables from complete raw snapshots, then reruns the local transform and validation. Incomplete snapshots stay on disk and are not promoted.

Downloaded files, the database, caches, and `.venv` are gitignored. The `.gitkeep` files in `data/` are the only data paths that belong in Git.

## Tests

Ordinary tests use synthetic fixtures and mocked HTTP. They do not need a network connection. The synthetic fixtures are labelled and are not Energinet observations.

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
git diff --check
```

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

A new machine needs Python 3.12, uv, and this repository. `uv sync --all-groups` installs the locked dependencies. The warehouse can be rebuilt from the raw snapshots already on disk with `uv run dk1 rebuild`. Creating those snapshots requires the Energinet API and an explicit `dk1 ingest` command. Nothing is downloaded at import or at process start.

Details of the pipeline are in `docs/architecture.md`. Field definitions are in `docs/data_dictionary.md`. The audit is `docs/data_source_audit.md`. Implementation choices made after that audit are appended in `docs/decision_log.md`.
