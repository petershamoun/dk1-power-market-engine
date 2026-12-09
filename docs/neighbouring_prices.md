# Neighbouring electricity prices

This package downloads historical day-ahead prices for DK2, DE, NO2, SE3 and SE4 into its own store. It does not open `data/warehouse/dk1.duckdb` and it does not write `elspot_hour`, `dayahead_quarter`, `settlement_hour`, `forecast_hour` or `price_hour_eur`.

Entry point, from the repository root:

```text
python -m market_data plan
python -m market_data probe --shape hourly
python -m market_data ingest
```

`plan` makes no network request. `probe` downloads exactly one batch and stops. `ingest` walks the full plan and skips a batch only when that batch is complete. This implementation was not used to download the full history.

## What is stored

| Item | Choice |
| --- | --- |
| Zones | DK2, DE, NO2, SE3, SE4 |
| Excluded | DK1, already in the DK1 warehouse. NL, which returned no rows. |
| Period | Danish local 1 January 2020 through 7 December 2026, end exclusive 8 December 2026 |
| Hourly source | `Elspotprices`, local days before 1 October 2025 |
| Quarter-hour source | `DayAheadPrices`, local days from 1 October 2025 |
| Analytical key | UTC delivery instant and bidding zone |
| Hourly EUR series | Native hourly `SpotPriceEUR`, or the arithmetic mean of four complete UTC quarters |
| Raw files | One immutable parquet snapshot per retrieval attempt, under the logical batch id, plus a manifest |

Null prices stay null. Negative prices stay negative. No observation is interpolated. A missing hour is an explicit null on the hourly grid, with `quality_flag = missing_observation`. An incomplete quarter-hour has a null hourly price and a flag such as `missing_quarters` or `null_quarter_price`. DKK values are kept on the native row for source checks. The hourly series is EUR/MWh only.

The two datasets meet on the local date 1 October 2025 and do not overlap. Elspot stops at the exclusive end of 30 September 2025. DayAhead starts at local 1 October 2025. That matches the abutment measured for all six zones, including DK1, in the December 2026 probes.

## Batch shape and API limits

Page limit is 10,000 rows, the limit already accepted by the DK1 historical checks. Requests are sequential. The shared client still paces requests and retries short transient failures inside its 90-second budget.

A Retry-After longer than that budget is not treated as an empty dataset. This package waits the full Retry-After and retries the same batch, up to six times in one process. If the API is still limiting, the batch is marked `failed` and the process stops. A failed request writes no prices. Run the same command again later. Complete batches are not requested again. An empty HTTP 200 is `partial`, not `complete`, and is requested again.

| Shape | Window | Five-zone bound |
| --- | --- | --- |
| Hourly | Two calendar months | 7,440 rows for July–August. An autumn pair is about 7,325 because October has 25 hours and November has 30 days. |
| Quarter-hour | Fourteen calendar days | 6,720 rows on ordinary days. One 25-hour day raises that to 6,740. |

Both bounds are under 10,000, so each planned window is one page when the API honours the limit. A full page is still followed by the next offset. `limit=0` is not used. The filter is `{"PriceArea":["DK2","DE","NO2","SE3","SE4"]}`. `start` and `end` are Danish local midnights, half-open.

One live request checked the hourly shape. At 01:29 Europe/Copenhagen on 9 December 2026, `Elspotprices` for local 1 January 2020 through 1 March 2020 returned HTTP 200 in a single page: `limit` 10000, `offset` 0, 7,200 rows. That is 1,440 rows in each of DK2, DE, NO2, SE3 and SE4, from `HourUTC` 2019-12-31 23:00 through 2020-02-29 22:00. EUR/MWh had no nulls. The minimum was −32.139999 and the maximum was 70.760002. DK1 and NL were absent. The fourteen-day quarter-hour shape was not requested; its row bound is 6,740 and the same filter and page limit apply.

Planned volume, not downloaded here: 35 hourly windows from January 2020 through September 2025, then quarter-hour windows of 14 days from 1 October 2025 through 7 December 2026. At one request per window that is on the order of 70 requests, plus a second page only if a response comes back full, plus any Retry-After waits.

## Availability assumptions

Energinet does not publish a per-row timestamp for when a day-ahead price became public. The original publication timestamp is unknown. Retrieval time is not used as a publication time.

The availability clock is the Phase 2B reconstructed auction rule, `reconstructed_day_ahead_auction_18:00_europe_copenhagen_d_minus_1`. A price for local delivery date D is treated as known at 18:00 Europe/Copenhagen on D−1. That instant is not a verified publication timestamp. Before 18:00, the latest treated-as-known delivery date is the origin's own calendar date. At 11:00, 13:05 and 17:59 on 8 December the latest date is still 8 December. At 18:00 it becomes 9 December. The 11:00 Europe/Copenhagen origin on D−1 is before that threshold, so delivery day D is not yet treated as known for DK1 or for any of these neighbours. They clear in the same auction.

A stored price may be used for target delivery date T only when its own Danish delivery date is strictly earlier than T. The store itself keeps every delivery interval. The exclusion is applied by `market_data.availability.usable_utc_lag` when a lag is read.

## Autumn DST lag

A fixed lag of 24 UTC hours is safe on a 23-hour or 24-hour Danish day: the lagged instant falls on an earlier local delivery date. On a 25-hour day the last hourly interval, and the last four quarter-hours, lag onto local midnight of the same delivery date. That midnight is the same auction, not the previous one. `usable_utc_lag` returns None for those instants and leaves the stored prices in place. Repeated local hours stay distinct because the key is UTC.

## Resume and idempotency

The logical batch id is the SHA-256 of dataset, local window and zones. It does not change between attempts. Each attempt is a separate snapshot, `a0001`, `a0002`, and so on, under `data/market_data/raw/{logical_batch_id}/`. An existing snapshot is never overwritten.

A batch is `complete`, and skipped on later runs, only when every expected UTC interval for all five requested zones has a finite EUR price. A partial batch, including an empty HTTP 200, is stored with its coverage and nulls and is requested again. The next attempt writes a new snapshot. A finite price already stored is not deleted or replaced by a later incomplete response. The first finite value remains the analytical price. The later payload stays in its own snapshot. A later finite price for an interval that was missing or null is inserted.

`request_started_at` is the clock reading before the request. `retrieved_at` is the clock reading after the response is in hand. Neither is a publication time.

Before a snapshot is reused, its parquet bytes are hashed and compared with `snapshot_sha256` in the manifest. A mismatch raises `SnapshotIntegrityError`. The file is left where it is.

Recovery: leave the original snapshot in place. Do not delete or edit it. Run the batch again. The next attempt writes a new `aNNNN` snapshot beside it and does not overwrite the damaged file. To restore the damaged file, replace it with a copy whose SHA-256 equals `snapshot_sha256` in that snapshot's manifest.

A file named `*.parquet.partial`, or a parquet file without its manifest, is an interrupted write. It is not a completed retrieval. The next attempt uses a new number and leaves those files in place.

After each batch the command prints one line and flushes it, so PowerShell shows progress during a long run:

```text
batch 1/66 Elspotprices 2020-01-01 2020-03-01 observed=7200 expected=7200 missing=0 nulls=0 status=complete
```

Coverage is stored per local day and zone: expected intervals (23, 24 or 25 hours, or 92, 96 or 100 quarters), observed intervals, null prices, and the missing UTC instants.

## Windows

Verify the patch checksum, then apply it on the base commit. From PowerShell, in the repository root:

```powershell
certutil -hashfile .\neighbouring-prices-final.patch SHA256
git checkout 880403ff045ef36834f3fb117f99a14c38a15e36
git apply --check --whitespace=nowarn .\neighbouring-prices-final.patch
git apply --whitespace=nowarn .\neighbouring-prices-final.patch
uv sync --locked --group dev
uv sync --locked --group research
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
uv run --locked python -m market_data plan
```

`plan` must print `oversized=0`. One bounded check of the hourly batch shape:

```powershell
uv run --locked python -m market_data probe --shape hourly --root data\market_data
```

That requests Elspot prices for DK2, DE, NO2, SE3 and SE4 from local 1 January 2020 through 1 March 2020 and then stops. The full history is a separate decision:

```powershell
uv run --locked python -m market_data ingest --root data\market_data
```

Run it again to resume after a rate limit. Do not point `--root` at `data\warehouse`. The neighbour database is `neighbour_prices.duckdb` inside the chosen root.
