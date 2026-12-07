# Architecture

Phase 1B data path for the DK1 Power Market Engine. This document describes the code that exists. It does not describe a forecaster, an HTTP service, or a dashboard.

## Data flow

```text
Energinet API
    GET /meta/dataset/{name}
    GET /dataset/{name}
        |
        v
HTTPX client  -- sequential, paced, bounded retries
        |
        v
metadata check and record check
        |
        v
raw Parquet snapshot + manifest     (immutable)
        |
        v
DuckDB analytical tables            (latest successful retrieval)
        |
        +-- price_hour_eur           derived hourly EUR time average
        +-- settlement diagnostics   published gross-consumption check
        +-- data_quality_issues      latest local validation report
```

`dk1 inspect` and `dk1 ingest` are the only commands that open a network connection. `dk1 transform`, `dk1 validate`, `dk1 status`, and `dk1 rebuild` use local files. Importing the package does not download data and does not open the database.

The client rejects `limit=0`. Historical ranges are split into Danish-local chunks of seven days. Pages use a positive `limit` and `offset`, sorted by the dataset's UTC column. A page ends the download when it is empty or shorter than `limit`. The JSON field `total` is logged and is not the stop condition: the audit saw it equal the page size, and bounded calls on 7 December 2026 also saw it equal the match count when the page was short.

HTTP 429 waits for `Retry-After` when that wait still fits in the retry budget. If it does not, the request stops and is reported as incomplete. A 429 body is never read as an empty dataset. Permanent HTTP 4xx responses are not retried. Transient HTTP 5xx responses and transport errors use exponential backoff with jitter, a maximum attempt count, and a maximum elapsed retry time.

## Time

Internal delivery timestamps are timezone-aware UTC. Europe/Copenhagen is the display zone and the zone of API `start` and `end`.

CLI dates are Danish local calendar days. `--start` is inclusive and `--end` is exclusive. The request uses local midnight, which is unambiguous in Denmark because the daylight-saving transitions are at 02:00. After the response returns, each row is kept only when its UTC key lies in the half-open UTC interval of that local window.

JSON timestamps have no numeric offset. A column named `HourUTC` or `TimeUTC` is interpreted as UTC. `HourDK` and `TimeDK` are preserved as the original strings. They are checked by converting the UTC instant to Europe/Copenhagen and comparing the wall clock. That check accepts both occurrences of a repeated autumn hour, because both share the same wall time and have different UTC keys. Rows are not deduplicated on the Danish string.

Expected interval counts for one local day:

| Local day | Hours | Quarters |
| --- | --- | --- |
| Normal | 24 | 96 |
| Spring transition | 23 | 92 |
| Autumn transition | 25 | 100 |

## Raw and analytical storage

Raw observations are written once per retrieval:

```text
data/raw/{dataset}/{batch_id}/observations.parquet
data/raw/{dataset}/{batch_id}/excluded.parquet    # only if rows fell outside the UTC window
data/raw/{dataset}/{batch_id}/manifest.json
```

Parquet columns use the source names. Timestamp fields stay strings. Numbers stay floating-point values, and JSON null stays null. A stored zero is not rewritten as null. Extra columns that are not in the verified contract are kept and reported. They are not used as if they had a defined economic meaning.

The manifest stores the dataset name, batch id, `retrieved_at` in UTC, request parameters, page sizes, metadata hash, the source `lastMetadataUpdate` string, local start and exclusive end, record counts, and status `complete` or `incomplete`. The hash is SHA-256 of the canonical metadata JSON. `lastMetadataUpdate` is stored as Energinet sent it. Its timezone is still unresolved.

Writes go to a temporary file and are renamed into place.

Analytical tables use normalised names. The full source-to-analytical map is `FieldMap` in `src/dk1_power/data/schemas.py`. Examples: `HourUTC` becomes `hour_utc`, `SpotPriceEUR` becomes `spot_price_eur`, `LocalPowerSelfConMWh` becomes `local_power_self_con_mwh`. Local timestamp strings keep their original text in `hour_dk`, `time_dk`, and `timestamp_dk`.

Derived files under `data/processed/` are rebuildable extracts of `price_hour_eur` and the settlement diagnostic columns. They are not raw history.

## Warehouse tables and keys

DuckDB file: `data/warehouse/dk1.duckdb`. There is no PostgreSQL, Redis, or other database server.

| Table | Primary key | Contents |
| --- | --- | --- |
| `settlement_hour` | `hour_utc`, `price_area` | Settlement volumes, exchanges, gross consumption, losses, and derived accounting columns |
| `elspot_hour` | `hour_utc`, `price_area` | Native hourly `SpotPriceEUR` and `SpotPriceDKK` |
| `dayahead_quarter` | `time_utc`, `time_dk`, `price_area` | Native quarter-hour day-ahead prices. `time_dk` is part of the source key |
| `forecast_hour` | `hour_utc`, `price_area`, `forecast_type` | The five forecast horizons, with availability columns that do not invent an issue time |
| `price_hour_eur` | `hour_utc`, `price_area` | Derived hourly EUR series |
| `ingestion_runs` | `run_id` | Mode, Danish-local window, status, counts, and whether the batch was promoted |
| `data_quality_issues` | `issue_id` | Latest validation report. Replaced on each `dk1 validate` |

Every source table also stores `source_dataset`, `retrieval_batch_id`, `retrieved_at`, `metadata_hash`, and `metadata_last_update`.

Upserts run in a transaction. The rows for the incoming source keys are deleted and inserted. A failure rolls the transaction back. An incomplete download does not reach that step.

`dk1 rebuild` selects, for each source key, the complete snapshot with the latest `retrieved_at`. Ties break on batch id. It then refills the analytical table. Derived prices and quality issues are recomputed locally afterwards.

## Incremental ingestion

| Mode | What it requests |
| --- | --- |
| `--start` / `--end` | The explicit Danish-local half-open window, in chunks of seven days |
| `--incremental` | Settlement: 21 local days ending at today, exclusive. Prices and forecasts: 3 local days back through the next delivery day |
| `--refresh-days N` | A recent re-download. The exclusive end matches the routine end for that dataset |
| `--revision-months N` | Settlement only. N calendar months back, ending at today, exclusive. Default 6 |

The 21-day settlement pull follows the publication delay. The six-month pull is the separate revision refresh described by Energinet. Elspotprices is not part of either routine. Once the requested historical window has been promoted, further ingests of that window are skipped unless `--force` is set.

## Price harmonisation

Canonical unit: EUR/MWh.

`elspot_hour` keeps the native hourly price. `dayahead_quarter` keeps the native 15-minute price. `price_hour_eur` is derived.

For a DK1 hour at or before 2025-09-30 21:00 UTC, the series uses `SpotPriceEUR`. For a later hour it uses the arithmetic mean of `DayAheadPriceEUR` at minute 00, 15, 30, and 45 of that UTC hour. Four records are not enough when a timestamp is repeated or is not on those minutes. A null, missing, duplicate, or misaligned quarter leaves `price_eur` null, sets completeness to `incomplete`, and records the reason. Nothing is interpolated. Zero and negative prices are kept.

The live window on 7 December 2026 reproduced the edge. The last Elspot hour is 2025-09-30 21:00 UTC at 92.540001 EUR/MWh. The first DayAhead quarter is 2025-09-30 22:00 UTC. The four opening prices average 91.5649985 EUR/MWh. That average equals none of the quarters. The derived table records `source_dataset`, `original_resolution` (`PT1H` or `PT15M`), `hour_utc`, `quarter_count`, and `completeness`. Native hourly rows have a null quarter count because they are not an aggregation.

DKK prices stay in the source tables. They are not a second modelling price. From 1 February 2025 in Elspot, and for all of DayAhead, the source describes DKK as a Nationalbank conversion of EUR. Earlier Elspot DKK remains stored and is not given that description.

## Physical accounting

For each settlement hour the diagnostic sums the production and signed-exchange columns listed in section D.2 of `docs/data_source_audit.md`. Negative exchange is export and reduces the sum. Positive exchange is import and increases it.

These columns are not addends:

- `PowerToHeatMWh`, which Energinet says is already inside gross consumption.
- `GridLossTransmissionMWh`, `GridLossDistributionMWh`, and `GridLossInterconnectorsMWh`.

A null addend is omitted. The missing source names are stored. The status `closed_with_omissions` is not a statement that the missing flow was zero. If every addend is null, no reconstructed sum is invented. If published gross consumption is null, no discrepancy is invented.

The stored discrepancy is published gross consumption minus the reconstructed sum. The default tolerance is 0.001 MWh. A gap of 0.000229 MWh is inside that tolerance and is still stored as 0.000229 MWh rather than replaced with zero. The 1e-6 figure belongs to a future forecast-coherence test and is not used here.

The diagnostic does not build a domestic generation total. Solar before the observed 2020 sample, commercial power, hydro inside local power, unknown production, and the two self-consumption columns are not collapsed into one generation stack.

On the live local 26–27 November 2026 window, all 48 hours omitted only `LocalPowerSelfConMWh` and closed within about 1e-12 MWh. That matches the termination of commercial self-consumption at 2026-09-01 00:00 UTC. It is one window, not a proof for every hour since 2005.

## Data quality

`dk1 validate` rebuilds `data_quality_issues` from the local tables and from complete manifests. It does not call the API.

Checked conditions include duplicate keys, missing delivery intervals inside the observed local-date span, unreadable timestamps, UTC/local mismatches, interval alignment, schema columns outside the contract, nulls, accounting gaps, incomplete quarter-hour hours, suspicious physical values, and the known source regimes.

Nulls are classified before they are treated as faults:

- Commercial power, distribution loss, and interconnector loss null before local 1 January 2020 are expected in the audited samples. The date is labelled as a sample boundary.
- `LocalPowerSelfConMWh` null at or after 2026-09-01 00:00 UTC is the observed termination.
- `ExchangeGB_MWh` null through 2 January 2021 is expected from the samples. Nulls from then until 15 December 2023, and nulls after the first observed non-null day, stay unknown. The first non-null hour was not located.

Loss flags are field-scoped. `blocks_other_fields` is false. A loss issue does not remove or alter generation, consumption, or prices. From local 18 November 2026 both loss columns are flagged. Transmission loss above gross consumption is flagged on its own as well. A zero transmission loss before local 1 October 2008 is flagged because metadata says that zero means null, and the zero is left as zero.

The afternoon retrieval on 7 December 2026 of local 26–27 November stored transmission loss of about 320 to 725 MWh, not the roughly 55,000 to 71,000 MWh in the morning audit of 26 November. The flag stays. The numbers stay. DEC-023 records the difference.

Night-time `SolarPowerSelfConMWh` above 5 MWh in local hours 0–3 is flagged. The 8.339997 MWh value at 2026-11-26 23:00 UTC matches the audit. The threshold is an engineering screen, not a source rule.

Forecast rows store:

- `day_ahead_scheduled_publication` = `18:00 Europe/Copenhagen on D-1`
- `day_ahead_verified_available_at` = null
- `day_ahead_eligible_11h_d1` = false
- `forecast_current_issued_at` parsed from `TimestampUTC` only

`ForecastDayAhead` cannot be selected as an 11:00 D-1 feature. Unknown availability is not filled in. Forecast types are not joined to settlement categories.

## What this phase does not do

No forecast model is trained. No summing matrix is built. No price quantile model runs. No scenario is simulated. No web API or interface is served. No external database is required.
